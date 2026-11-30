"""خدمة فهم الملفات: حفظ، استخراج، استرجاع، وسؤال ملتزم بالمصدر."""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from . import chunk as CH
from . import config as C
from . import extract as EX
from . import llm

NO_ANSWER = "الملف لا يحتوي على هذه المعلومة."
_REFUSAL = re.compile(r"لا يحتوي|غير موجود|مش موجود|لا يوجد|مفيش|مافيش|لم يذكر|لاذكر|ما ذكر", re.I)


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


def _load_chunks(doc_id: str | None) -> list[dict]:
    sql = ("SELECT c.*, d.filename FROM doc_chunks c JOIN documents d ON d.id=c.doc_id")
    args: tuple = ()
    if doc_id:
        sql += " WHERE c.doc_id=?"
        args = (doc_id,)
    sql += " ORDER BY c.doc_id, c.ordinal"
    with C.db() as con:
        rows = con.execute(sql, args).fetchall()
    return [dict(r) for r in rows]


def ask(question: str, doc_id: str | None = None, history: list[dict] | None = None) -> dict:
    question = (question or "").strip()
    if not question:
        raise DocError("اكتب سؤال أولًا.")
    chunks = _load_chunks(doc_id)
    if not chunks:
        return {"answer": "ما فيش ملفات مرفوعة لسه. ارفع ملف الأول وبعدين اسألني.",
                "sources": [], "found": False, "grounded": False, "provider": "", "question": question}

    picked = CH.retrieve(chunks, question)
    if not picked:
        answer = NO_ANSWER
        sources: list[dict] = []
        provider = ""
        found = False
    else:
        context = "\n\n".join(
            f"[{c['label']}]\n{c['text']}" for c in picked
        )
        messages = [{"role": "system", "content": C.GROUND_SYSTEM}]
        for turn in (history or [])[-6:]:
            role = "assistant" if turn.get("role") == "assistant" else "user"
            content = str(turn.get("content", ""))[:1200]
            if content:
                messages.append({"role": role, "content": content})
        messages.append({"role": "user", "content":
                         f"مقتطفات من الملف(ات) — مصدرك الوحيد:\n{context}\n\n"
                         f"السؤال: {question}\n"
                         "جاوب من المقتطفات بس، واذكر مصدركل معلومة بين قوسين."})
        answer, provider = llm.text_chat(messages)
        if not answer:
            answer = NO_ANSWER
        found = not bool(_REFUSAL.search(answer))
        sources = [{"doc_id": c.get("doc_id", ""), "label": c["label"],
                    "score": c.get("score", 0), "snippet": re.sub(r"\s+", " ", c["text"])[:220]}
                   for c in picked]

    if doc_id and len(doc_id) == 12:
        with C.db() as con:
            con.execute("INSERT INTO doc_qa(id, doc_id, question, answer, sources, created_at) "
                        "VALUES(?,?,?,?,?,?)",
                        (C.new_id(), doc_id, question, answer,
                         json.dumps(sources, ensure_ascii=False), C.now()))
    return {"answer": answer, "sources": sources, "found": found,
            "grounded": True, "provider": provider, "question": question}
