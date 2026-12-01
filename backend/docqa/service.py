"""خدمة فهم الملفات: حفظ، استخراج، استرجاع، ورد ملتزم بالمصدر (سؤال / تلخيص / شرح مدرّس)."""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from . import chunk as CH
from . import config as C
from . import extract as EX
from . import llm
from . import verify

NO_ANSWER = "الملف لا يحتوي على هذه المعلومة."
NO_DOCS = "لسه مفيش ملفات مرفوعة. ارفع ملف من صفحة فهم الملفات وبعدين اسألني."
_REFUSAL = re.compile(r"لا يحتوي|غير موجود|مش موجود|لا يوجد|مفيش|مافيش|لم يذكر|لاذكر|ما ذكر|مش في الملف", re.I)
_MODES = ("chat", "summary", "explain")
_SYSTEM = {"chat": C.GROUND_SYSTEM, "summary": C.SUMMARY_SYSTEM, "explain": C.EXPLAIN_SYSTEM}


class DocError(Exception):
    """خطأ مفهوم من المستخدم (يترجم لـ HTTP 400/503 في طبقة API)."""


def _safe_name(filename: str) -> str:
    name = Path(filename or "file").name
    return re.sub(r'[<>:"|?*\x00-\x1f]', "_", name)[:180] or "file"


def _doc(row) -> dict:
    d = dict(row)
    d["size_mb"] = round((d.get("size") or 0) / (1024 * 1024), 2)
    d["warnings"] = json.loads(d.get("warnings") or "[]")
    d.pop("content", None)
    d.pop("image_path", None)
    return d


def save_document(filename: str, data: bytes, title: str | None = None) -> dict:
    kind = EX.kind_of(filename)          # بيفحص الصيغة والحجم
    safe = _safe_name(filename)
    doc_id = C.new_id()
    folder = C.FILES_DIR / doc_id
    folder.mkdir(parents=True, exist_ok=False)
    path = folder / safe
    path.write_bytes(data)

    try:
        vision = None
        if kind in ("image", "pdf"):
            vision = llm.vision_read
        result = EX.extract(data, safe, vision)
        chunks = CH.chunk_sections(result.sections)
        if not chunks:
            raise DocError("مفيش نص قابل للقراءة في الملف.")

        full_text = result.text
        for i, ch in enumerate(chunks):
            sec = ch.get("section") or ("الملف" if kind == "text" else safe)
            ch["label"] = f"{safe} · {sec} · جزء {i + 1}"
        preview = re.sub(r"\s+", " ", full_text)[:280]
        now = C.now()
        with C.db() as con:
            con.execute(
                """INSERT INTO documents(id, filename, title, kind, mime, size, pages, chunks, chars,
                   preview, content, warnings, image_path, created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (doc_id, safe, (title or safe)[:200], kind, _mime(safe), len(data), result.pages,
                 len(chunks), len(full_text), preview, full_text[:C.MAX_TEXT_CHARS],
                 json.dumps(result.warnings, ensure_ascii=False), str(path) if kind == "image" else "", now),
            )
            con.executemany(
                "INSERT INTO doc_chunks(doc_id, ordinal, label, text, tokens) VALUES(?,?,?,?,?)",
                [(doc_id, c["ordinal"], c["label"], c["text"], c["tokens"]) for c in chunks],
            )
        return get_document(doc_id) or {}
    except DocError:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    except Exception as exc:  # noqa: BLE001
        shutil.rmtree(folder, ignore_errors=True)
        with C.db() as con:
            con.execute("DELETE FROM documents WHERE id=?", (doc_id,))
            con.execute("DELETE FROM doc_chunks WHERE doc_id=?", (doc_id,))
        msg = str(exc)
        if isinstance(exc, ValueError):
            raise DocError(msg) from exc
        raise DocError(f"تعذّر تحليل الملف: {type(exc).__name__}: {msg[:180]}") from exc


def _mime(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    return {
        ".pdf": "application/pdf",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp",
        ".tif": "image/tiff", ".tiff": "image/tiff",
    }.get(ext, "text/plain; charset=utf-8")


def list_documents() -> list[dict]:
    with C.db() as con:
        rows = con.execute("SELECT * FROM documents ORDER BY created_at DESC LIMIT 200").fetchall()
    return [_doc(r) for r in rows]


def get_document(doc_id: str) -> dict | None:
    with C.db() as con:
        row = con.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone()
        if row is None:
            return None
        qa = con.execute("SELECT id, question, answer, created_at FROM doc_qa WHERE doc_id=? "
                         "ORDER BY created_at DESC LIMIT 20", (doc_id,)).fetchall()
    doc = _doc(row)
    doc["history"] = [dict(r) for r in qa]
    return doc


def document_text(doc_id: str) -> str | None:
    with C.db() as con:
        row = con.execute("SELECT content FROM documents WHERE id=?", (doc_id,)).fetchone()
    return row["content"] if row else None


def delete_document(doc_id: str) -> bool:
    with C.db() as con:
        cur = con.execute("DELETE FROM documents WHERE id=?", (doc_id,))
        if not cur.rowcount:
            return False
        con.execute("DELETE FROM doc_chunks WHERE doc_id=?", (doc_id,))
        con.execute("DELETE FROM doc_qa WHERE doc_id=?", (doc_id,))
    shutil.rmtree(C.FILES_DIR / doc_id, ignore_errors=True)
    return True


def load_chunks(doc_id: str | None) -> list[dict]:
    """مقاطع ملف واحد أو كل الملفات، بترتيبها."""
    sql = ("SELECT c.*, d.filename FROM doc_chunks c JOIN documents d ON d.id=c.doc_id")
    args: tuple = ()
    if doc_id:
        sql += " WHERE c.doc_id=?"
        args = (doc_id,)
    sql += " ORDER BY c.doc_id, c.ordinal"
    with C.db() as con:
        rows = con.execute(sql, args).fetchall()
    return [dict(r) for r in rows]


_load_chunks = load_chunks   # الاسم القديم


# ---- اختيار المقاطع ----
_SECTION_WORDS = {"صفحه": "page", "صفحة": "page", "جزء": "part", "اجزاء": "part", "أجزاء": "part",
                  "فصل": "chapter", "باب": "chapter", "درس": "lesson", "نقطه": "section", "سكشن": "section",
                  "شابتر": "chapter", "راس": "section", "قسم": "section"}
_ORDINALS = {"الاول": 1, "اول": 1, "التاني": 2, "تاني": 2, "الثاني": 2, "ثاني": 2, "التالت": 3, "تالت": 3,
             "الثالث": 3, "ثالث": 3, "الرابع": 4, "رابع": 4, "الخامس": 5, "خامس": 5, "السادس": 6, "سادس": 6,
             "السابع": 7, "سابع": 7, "التامن": 8, "التامين": 8, "الثامن": 8, "ثامن": 8, "التاسع": 9, "تاسع": 9,
             "العاشر": 10, "عاشر": 10, "الاخير": -1, "اخير": -1, "الاخر": -1, "اخر": -1}
_SECTION_RE: tuple | None = None


def _section_re():
    global _SECTION_RE
    if _SECTION_RE is None:
        nums = "|".join(sorted(_ORDINALS, key=len, reverse=True))
        words = "|".join(sorted(_SECTION_WORDS, key=len, reverse=True))
        _SECTION_RE = (re.compile(rf"({words})\s*(\d{{1,3}}|{nums})\b"),
                       re.compile(rf"\b(\d{{1,3}}|{nums})\s+({words})\b"))
    return _SECTION_RE


def _to_num(tok: str) -> int:
    return int(tok) if tok.isdigit() else _ORDINALS[tok]


def parse_section(text: str) -> tuple[str, int] | None:
    """«الصفحة 3» / «جزء التاني» / «الفصل الرابع» / «آخر جزء» → ("page", 3)."""
    t = verify._norm(text or "")
    rx1, rx2 = _section_re()
    m = rx1.search(t)
    if m:
        return _SECTION_WORDS[m.group(1)], _to_num(m.group(2))
    m = rx2.search(t)
    if m:
        return _SECTION_WORDS[m.group(2)], _to_num(m.group(1))
    return None


def chunks_by_section(doc_id: str, kind: str, n: int, limit: int = 4) -> list[dict]:
    """مقاطع جزء/صفحة/فصل محدّد من ملف — من الوسوم أولًا وبعدين بالبحث الكلمي."""
    chunks = load_chunks(doc_id)
    if not chunks:
        return []
    if kind == "part":
        idx = len(chunks) - 1 if n == -1 else n - 1
        return [chunks[idx]] if 0 <= idx < len(chunks) else []
    labels = [verify._norm(c.get("label", "")) for c in chunks]
    word = next((w for w, k in _SECTION_WORDS.items() if k == kind), kind)
    rx = re.compile(rf"{word}\s*(\d+)")
    numbered = [(i, int(m.group(1))) for i, lab in enumerate(labels) for m in [rx.search(lab)] if m]
    hits = [i for i, no in numbered if (no == n if n != -1 else no == max((x for _, x in numbered), default=-1))]
    if not hits:
        picked = CH.retrieve(chunks, f"{word} {abs(n)}", top_k=limit, max_chars=C.CONTEXT_CHARS)
        return picked[:limit]
    out: list[dict] = []
    for i in hits[:limit]:
        for j in (i, i + 1):
            if 0 <= j < len(chunks) and chunks[j] not in out:
                out.append(chunks[j])
            if len(out) >= limit:
                break
        if len(out) >= limit:
            break
    return out


def _pick(chunks: list[dict], question: str, mode: str, section: tuple[str, int] | None,
          doc_id: str | None, override: list[dict] | None, top_k: int | None) -> list[dict]:
    if override:
        return override
    if section and doc_id:
        got = chunks_by_section(doc_id, *section)
        if got:
            return got
    if mode in ("summary", "explain"):
        q = f"لخص {question}" if mode == "summary" else f"لخص واشرح {question}"
        return CH.retrieve(chunks, q, top_k=top_k or 8, max_chars=C.CONTEXT_CHARS)
    return CH.retrieve(chunks, question, top_k=top_k) if top_k else CH.retrieve(chunks, question)


def _messages(mode: str, question: str, history: list[dict] | None, context: str) -> list[dict]:
    messages = [{"role": "system", "content": _SYSTEM[mode]}]
    for turn in (history or [])[-6:]:
        role = "assistant" if turn.get("role") == "assistant" else "user"
        content = str(turn.get("content", ""))[:1200]
        if content:
            messages.append({"role": role, "content": content})
    tail = {
        "chat": f"مقتطفات من الملف(ات) — مصدرك الوحيد:\n{context}\n\nالسؤال: {question}\n"
                "جاوب من المقتطفات بس، واذكر مصدر كل معلومة بين قوسين.",
        "summary": f"مقتطفات من الملف — مصدرك الوحيد:\n{context}\n\nالمطلوب: {question}\n"
                   "قدّم الملف في 2 إلى 4 جمل، كل نقطة بمصدرها بين قوسين.",
        "explain": f"مقتطفات من الملف — مصدرك الوحيد:\n{context}\n\nالمطلوب شرحه: {question}\n"
                   "اشرح للمتعلم بالمصري البسيط خطوة بخطوة من المقتطفات بس، واذكر مصدر كل فكرة بين قوسين. "
                   "لو الجزء ده مش في المقتطفات قول «الجزء ده مش موجود في الملف.»",
    }[mode]
    messages.append({"role": "user", "content": tail.format(context=context, question=question)})
    return messages


def _sources(picked: list[dict]) -> list[dict]:
    return [{"doc_id": c.get("doc_id", ""), "label": c["label"], "score": c.get("score", 0),
             "snippet": re.sub(r"\s+", " ", c["text"])[:220]} for c in picked]


def _result(answer: str, picked: list[dict], provider: str, question: str, mode: str,
            rep: verify.Report | None) -> dict:
    found = bool(answer) and not bool(_REFUSAL.search(answer))
    return {"answer": answer, "sources": _sources(picked), "found": found,
            "grounded": bool(rep is None or rep.grounded), "dropped": list(rep.dropped) if rep else [],
            "provider": provider, "question": question, "mode": mode}


def _save_qa(doc_id: str | None, question: str, answer: str, picked: list[dict]) -> None:
    if not (doc_id and len(doc_id) == 12):
        return
    try:
        with C.db() as con:
            con.execute("INSERT INTO doc_qa(id, doc_id, question, answer, sources, created_at) VALUES(?,?,?,?,?,?)",
                        (C.new_id(), doc_id, question, answer, json.dumps(_sources(picked), ensure_ascii=False), C.now()))
    except Exception:  # noqa: BLE001
        pass   # السجل رفاهية — الرد أهم


def ask(question: str, doc_id: str | None = None, history: list[dict] | None = None, mode: str = "chat",
        section: tuple[str, int] | None = None, picked: list[dict] | None = None,
        on_sentence=None, max_tokens: int | None = None, top_k: int | None = None) -> dict:
    """سؤال ملتزم بالمحتوى. mode: chat | summary | explain.

    on_sentence(sentence) اختيارية: بتنادى بكل جملة **بعد** ما تتحقّق من المقتطفات —
    فالكلام اللي بيتنطق مبيمرّش من غير فلتر الأرقام والإحالات (verify.py).
    """
    question = (question or "").strip()
    if not question:
        raise DocError("اكتب سؤال أولًا.")
    mode = mode if mode in _MODES else "chat"
    chunks = load_chunks(doc_id)
    if not chunks:
        return {"answer": NO_DOCS, "sources": [], "found": False, "grounded": False, "dropped": [],
                "provider": "", "question": question, "mode": mode}

    sel = _pick(chunks, question, mode, section, doc_id, picked, top_k)
    if not sel:
        return _result(NO_ANSWER, [], "", question, mode, None)

    context = "\n\n".join(f"[{c['label']}]\n{c['text']}" for c in sel)
    messages = _messages(mode, question, history, context)
    sink = verify.Sink(sel, on_sentence)
    answer, provider = llm.text_chat(messages, max_tokens=max_tokens or C.MAX_TOKENS[mode], on_sentence=sink)

    rep = sink.report()
    text = rep.answer
    if not text:
        # كل جمل الرد اتشالت (أرقام/إحالات ملفّقة) أو الرد فاضي → الجملة الثابتة
        text = NO_ANSWER if (answer or "").strip() else ""
        if text and on_sentence:
            on_sentence(text)
    _save_qa(doc_id, question, text, sel)
    return _result(text, sel, provider, question, mode, rep)


def brief(doc_id: str | None = None, say=None, max_tokens: int = 220) -> dict:
    """"شفت الملف اللي اديتهولك؟" → تقديم حقيقي للملف من محتواه (مش رد محفوظ).

    say(sentence) اختيارية للنطق جملة جملة؛ بتنادى بكل جزء هيتقال بالترتيب.
    """
    def _emit(s: str) -> str:
        if say and s.strip():
            say(s.strip())
        return s

    items = list_documents()
    if not items:
        return {"text": _emit(NO_DOCS), "found": False, "grounded": False, "doc": None, "others": 0, "overview": ""}
    doc = get_document(doc_id) if doc_id else None
    doc = doc or get_document(items[0]["id"]) or {}
    others = len(items) - 1
    head = f"ايوه، معايا ملف «{doc.get('title') or doc.get('filename')}»"
    if doc.get("pages"):
        head += f"، {doc['pages']} صفحة"
    head += f"، {doc.get('chunks') or 0} جزء، وقريته كله."
    _emit(head)
    overview = ""
    try:
        r = ask("موضوع الملف وأهم النقاط الأساسية فيه", doc_id=doc["id"], mode="summary",
                on_sentence=say, max_tokens=max_tokens)
        if r.get("found"):
            overview = r["answer"]
    except Exception:  # noqa: BLE001
        pass
    tail = (" وعندي كمان " + (f"{others} ملفات تانية." if others > 1 else "ملف تاني.")) if others else ""
    tail += " تحب أشرحلك جزء معين، تسألني، ولا أختبرك في اللي فيه؟"
    _emit(tail)
    text = head + (f" باختصار: {overview}" if overview else "") + tail
    return {"text": text, "found": True, "grounded": bool(overview), "overview": overview,
            "doc": {k: doc.get(k) for k in ("id", "title", "filename", "pages", "chunks")},
            "others": others}
