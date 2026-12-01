"""جسر بين روبوت الكلام ووحدة فهم الملفات.

1. **رابط نوايا** (قواعد مصري/فصحى) بيفرّق: كلام عن الملف نفسه ↔ كلام تاني. ومعاه **جلسة ملف**
   (DocSession) عشان «اشرحلي الجزء التاني» بعد «شفت الملف؟» تتفهم إنها عن الملف من غير ما يذكره.
2. «شفت الملف اللي اديتهولك؟» → الروبوت بيقرأ الملف فعلاً ويقدّمه من محتواه (service.brief)، مش رد محفوظ.
3. **وضع المدرّس**: شرح مبسّط من الملف، أو اختبار (سؤال → إجابتك → نسبة صحّة) من docqa.tutor.
كل اللي بيتقال بيتولد من الملف وبيتمرّ على فلتر الأرقام/الإحالات (docqa.verify) جملة جملة
**قبل** ما يتنطق.

من المستخدم: قول «شفت الملف؟» / «لخصلي الملف» / «اشرحلي الجزء التاني» / «اختبرني في الملف» /
«اللي بعده» / «بطل» / «اطلع من الملف».
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass

from backend.docqa import service as docs
from backend.docqa import tutor

SESSION_TTL = float(os.getenv("DOCS_SESSION_TTL", "150"))
INTENT_LLM = (os.getenv("DOCS_INTENT_LLM", "auto").strip().lower())
VOICE_TOKENS = {"chat": 260, "summary": 260, "explain": 420}
SOURCE_TAG = re.compile(r"\s*[（(][^()]*·[^()]*[)）]")

# ---- المعجم (كله بعد التوحيد: أ إ آ→ا، ة→ه، ى→ي، وبعد شيل «ال» التعريف) ----
def _norm(text: str | None) -> str:
    """توحيد الحروف والتشكيل والمسافات — كل المعجم مكتوب بعد التوحيد."""
    t = re.sub(r"[\u064b-\u0652\u0670\u0640]", "", text or "")
    t = re.sub(r"[أإآ]", "ا", t).replace("ة", "ه").replace("ى", "ي").replace("ؤ", "و").replace("ئ", "ي")
    t = re.sub(r"[^\w\s\u0621-\u064a]", " ", t)
    return re.sub(r"\s+", " ", t).strip().casefold()


def _key(tok: str) -> str:
    """شيل «ال» التعريف عشان «الملف» و«ملف» يبقوا نفس المفتاح."""
    return tok[2:] if len(tok) > 3 and tok.startswith("ال") else tok


def _mk(words: str) -> set[str]:
    """مفاتيح معجم بعد التوحيد الكامل (ؤ→و، ة→ه، ...) وشيل «ال» — زي كلام المستخدم بالظبط."""
    return {_key(_norm(w)) for w in words.split()}


STRONG = _mk("ملف ملفات ملفي ملفك المستند المستندات وثيقه وثائق الورقه pdf بي اف دي word وورد document file دوكيمنت"
             "المرفوع المرفق مرفق").union({"pdf", "word", "document", "file"})
WEAK = _mk("منهج درس محاضره تقرير مذكره ملزمه كتاب فصل باب شابتر سكشن جزء صفحه نقطه ماده المحتوي محتوى ملخص فكره شرح").union({"pdf", "word"})
PRESENCE = _mk("شفت شفته شوفتها شوفته وصلك وصله وصلني وصلت وصل وصلتك وصلو وصلتلي اديتك اديتهولك اديتها بعتلك بعتها بعته "
               "رفعتلك رفعته رفعت قريته قراته قراته فتحته فتحه لقيت لقيته استلمت اتحفظ اتحفظت حصل معاك معاكي عندك "
               "عندكش شايفه شايفه قرأت أعطيتك أعطيت أرسلته أرسلتهالك موجود")
SUMMARY = _mk("لخص لخصلي تلخيص الخلاصه الخلاص مختصر مختصرا الهدف مضمون عنوان موضوع").union({"ملخص"})
EXPLAIN = _mk("اشرح اشرحلي شرح شرحلي فهمني فهمنيها وضح اوضح تبسيط ببساطه بسيط معنى معني ازاي ليه كيف تشرح تفسير اعيد عاده "
              "اشرحها فسر فسرلي افهمني افهمنيها زاي ازاى ازاي")
QUIZ = _mk("اسالني سألني سؤال اسئله أسئله اختبرني اختبر امتحان امتحن اختبار بلا غش نقيس شطور سمارت مستوايا فاهم كويز quiz "
           "سؤالين احسبلي درجتي صححلي ذاكر راجع").union({"quiz"})
NEXT = _mk("بعده التالي الجاي تابع يلا سؤال تاني بعدين next كمان").union({"next"})
STOP = _mk("بطل وقف كفايه كفاية سيبها سيب اطلع اترك اقفل مليت برا")
EXIT = _mk("اطلع اترك برا سيب اقفل خارج سايب سيبها خلص خلاص")
OTHER = _mk("ازيك عامل عامله صباح مساء السلام عليكم اهلا أهلا هلو hello hi الجو درجه الحراره الساعه الرئيس جعان "
            "نام الكاميرا المايك الصوت بطاريه شحن انترنت النت واي فاي usb فلاشه مجلد فولدر لابتوب تحميل داونلود دونلود "
            "لعبه يوتيوب فيديو اغنيه موسيقي").union({"hello", "hi", "usb"})
OPS = _mk("احفظ احفظه امسح امسحه انقل انسخ ابعت ابعته ارفعه ارفع رفع نزله نزل حمل").union({"upload", "delete"})
FILLER = _mk("لي يا باشا فندم لو سمحت ممكن عايز عوز انا ده دي دا اللي اللى من في على عن بقي شويه كمان برضه "
             "ارجع قوللي قول لي قوليلي طب طيب يعني هو هي احنا انت").union({"لي"})
CONT = _mk("و طيب يعني وبعد والباقي والجزء والصفحه هو هي ده دي دا ليه ازاي اذا ايمتى كمان برضه واشرح وقول وكم طب وبعدين "
           "وعنده وفي ولا")
QUESTION_W = _mk("ايه اي مين فين كام ليه ازاي هو هي هل قد ايمتى اذا وين").union({"اي"})
Q_WORDS = _mk("سؤال اسئله أسئله اسئلة سؤاله سؤالين")          # كلمة «سؤال» نفسها (مش نية)
REPEAT_CUES = _mk("اعد كرر قول اعادة اعاده رد")
ANSWER_WORDS = _mk("اجابه اجابته اجابات الاجابه الحل حل")
ORDINALS = ["الأول", "التاني", "التالت", "الرابع", "الخامس", "السادس", "السابع", "التامن", "التاسع", "العاشر"]
# عبارات تلخيص مركّبة (بعد التوحيد): «ايه اللي في الملف» / «الملف بيتكلم عن ايه» / «محتوى الملف ايه»
_SUMMARY_RE = re.compile(r"(?:^|\s)(?:ايه|اي|ايه\s+اللي|اي\s+اللي|اللي)\s+(?:اللي\s+)?(?:في|فيه|داخل|عن)\s+(?:الملف|ملف|ملفات|المستند|الورقه|الكتاب|المنهج|التقرير|ملزمه)"
                         r"|(?:ملف|ملفات|مستند|ورقه|كتاب|منهج|تقرير|ملزمه)\s+(?:فيه|في|داخل)\s+(?:ايه|اي|ماذا|ما)\b"
                         r"|(?:ملف|ملفات|مستند|ورقه|كتاب|منهج|تقرير|ملزمه)\s+(?:ده|دا|هذا)?\s*(?:بيتكلم|يتكلم|بيدور|يدور|بيتناول|يتناول|محتواه|مضمونه)\s+(?:عن|في)\b"
                         r"|(?:محتوي|محتوى|مضمون|فكره)\s+(?:الملف|ملف|الكتاب|التقرير|المنهج)\b")
SECTION_AR = {"page": "الصفحة", "part": "الجزء", "chapter": "الفصل", "lesson": "الدرس", "section": "القسم"}


def _tokens(norm_text: str, strip_article: bool = True) -> list[str]:
    toks = re.findall(r"[\u0621-\u064a]+|[a-z0-9]+", norm_text or "")
    return [_key(t) for t in toks] if strip_article else toks


def _for_speech(text: str) -> str:
    """يشيل وسوم المصادر والماركداون من النطق بس — المعلومة نفسها ما تتغيرش."""
    text = SOURCE_TAG.sub("", text or "")
    text = re.sub(r"\*\*|[_`#>|~]", "", text)
    text = re.sub(r"^\s*[-•–·▪]\s*", "", text, flags=re.M)
    return re.sub(r"\s+", " ", text).strip()


def _short(text: str, n: int) -> str:
    t = _for_speech(text)
    return t if len(t) <= n else t[:n].rstrip("،, ") + "…"


@dataclass
class Decision:
    kind: str                 # presence|summary|question|explain|quiz_start|quiz_answer|quiz_next|quiz_repeat|quiz_stop|exit|other
    topic: str | None = None
    doc_ref: str | None = None
    section: tuple[str, int] | None = None
    confidence: float = 1.0


class DocSession:
    """ذاكرة الحوار عن الملفات: آخر نية، الملف المركّز عليه، وضع الاختبار، وآخر وقت كلام فيه."""

    def __init__(self, key: str = "default"):
        self.key = key
        self.tutor_id = f"voice:{key}"
        self.active = False
        self.mode = "chat"          # chat | explain | quiz
        self.doc_id: str | None = None
        self.last_intent = ""
        self.last_ts = 0.0
        self.turns = 0
        self.history: list[dict] = []

    def fresh(self, ttl: float | None = None) -> bool:
        return self.active and (time.time() - self.last_ts) < (ttl or SESSION_TTL)

    def touch(self, intent: str, mode: str | None = None, doc_id: str | None = None) -> None:
        self.active = True
        self.last_intent = intent
        self.last_ts = time.time()
        self.turns += 1
        if mode:
            self.mode = mode
        if doc_id:
            self.doc_id = doc_id

    def remember(self, user: str, reply: str) -> None:
        self.history += [{"role": "user", "content": user[:400]}, {"role": "assistant", "content": reply[:600]}]
        self.history = self.history[-8:]

    def reset(self) -> None:
        tutor.stop(self.tutor_id)
        self.active, self.mode, self.doc_id, self.last_intent, self.turns, self.history = False, "chat", None, "", 0, []


_DEFAULT = DocSession("default")


def default_session() -> DocSession:
    return _DEFAULT


# ---- أدوات الرابط ----
def _find_doc_ref(tokens: set[str], docs_now: list[dict] | None = None) -> str | None:
    """«ملف التقرير» / «تقرير المبيعات» → id الملف اللي عنوانه فيه كلمة مميّزة من الجملة."""
    try:
        items = docs_now if docs_now is not None else docs.list_documents()
    except Exception:  # noqa: BLE001
        return None
    best, best_score = None, 0.0
    for d in items:
        name = _norm((d.get("title") or "") + " " + (d.get("filename") or ""))
        toks = [t for t in _tokens(name) if len(t) >= 3 and t not in WEAK and t not in STRONG and t not in FILLER]
        toks = [t for t in toks if not re.fullmatch(r"\d+", t)]
        if not toks:
            continue
        hit = sum(1 for t in toks if t in tokens)
        score = hit / len(toks)
        if hit and (score > best_score or best is None):
            best, best_score = d["id"], score
    return best if best_score >= 0.5 else None


def _section(text: str) -> tuple[str, int] | None:
    try:
        return docs.parse_section(text)
    except Exception:  # noqa: BLE001
        return None


def _topic(norm_text: str, *cue_sets: set[str]) -> str | None:
    """الموضوع = كلام المستخدم من غير كلمات الإشارة والحشو («اشرحلي **الجزء التاني** من الملف» → «الجزء التاني»)."""
    out = []
    for tok in _tokens(norm_text):
        if tok in FILLER or any(tok in cs for cs in cue_sets):
            continue
        out.append(tok)
    return " ".join(out) or None


def _continuation(raw: str, norm_text: str, tokens: set[str]) -> bool:
    """جملة من غير كلمات الملف: تكملة للكلام عن الملف (بدأت بـ«و/طيب/يعني»، فيها «؟»، أو سؤال قصير)؟"""
    first = _tokens(norm_text)[:1]
    if first and first[0] in CONT:
        return True
    if "؟" in raw or "?" in raw:
        return len(tokens) <= 15
    return bool(first and first[0] in QUESTION_W) and len(tokens) <= 12


def _llm_about_file(text: str, session: DocSession) -> bool | None:
    """الجملة غامضة → المزوّد يحسمها: عن الملف ولا لأ؟ (DOCS_INTENT_LLM=auto: بس في جلسة نشطة)."""
    if INTENT_LLM == "off":
        return None
    try:
        doc = docs.get_document(session.doc_id) if session.doc_id else None
        title = (doc or {}).get("title") or "الملف اللي اتكلموا فيه"
        return docs.llm.classify(
            f"المستخدم بيتكلم مع روبوت عن ملف مرفوع اسمه «{title}». هل الجملة دي سؤال أو تعليق عن الملف ده "
            f"أو محتواه أو شرحه أو اختبار فيه؟ الجملة: «{text[:200]}»")
    except Exception:  # noqa: BLE001
        return None


def route(text: str | None, session: DocSession | None = None) -> Decision:
    """بيصنّف الجملة لنية. نقي (مافيش آثار جانبية) — عشان ينفع يتستخدم في wants_doc."""
    session = session or _DEFAULT
    t = _norm(text)
    if not t:
        return Decision("other")
    w = set(_tokens(t))
    s = session.fresh()
    strong, weak = w & STRONG, w & WEAK
    pres, summ, expl, quiz = w & PRESENCE, w & SUMMARY, w & EXPLAIN, w & QUIZ
    stop, nxt = w & STOP, w & NEXT
    other, ops = w & OTHER, w & OPS
    summ_phrase = bool(_SUMMARY_RE.search(t))

    # في اختبار وسؤال مستني إجابة → أي كلام إجابة، إلا أوامر الاختبار أو قلب موضوع واضح
    if s and session.mode == "quiz" and _quiz_pending(session):
        if stop and len(w) <= 5:
            return Decision("quiz_stop")
        if Q_WORDS & w and (nxt or w & REPEAT_CUES):
            return Decision("quiz_repeat")
        if nxt and not (strong or summ or summ_phrase or expl or pres):
            return Decision("quiz_next")
        if (summ or summ_phrase or expl or pres) or (strong and not w & (Q_WORDS | ANSWER_WORDS)):
            pass    # غيّر الموضوع → كمّل التصنيف العادي
        else:
            return Decision("quiz_answer")

    doc_ref = _find_doc_ref(w)
    score = 2 * len(strong) + len(weak) + len(pres) + len(summ) + (1 if summ_phrase else 0) + len(expl) + len(quiz)
    anchored = bool(strong or weak or s or doc_ref or (expl and (pres or summ or _section(t))))

    # خروج صريح من الملف
    if w & EXIT and (strong or (s and w & {"ملف", "اختبار", "اسئله"})):
        return Decision("exit")
    # كلام تاني واضح (سلام/كاميرا/تحميل ملف...) من غير أي نية ملف
    if (other or ops) and not (summ or summ_phrase or expl or quiz or pres) and score <= (2 if other else 3):
        return Decision("other")
    if score == 0:
        if not s:
            return Decision("other")
        if session.mode == "quiz" and nxt:
            return Decision("quiz_next")
        if _continuation(text or "", t, w):
            return Decision("question", doc_ref=doc_ref, confidence=0.6)
        verdict = _llm_about_file(text or "", session)
        if verdict is True:
            return Decision("question", doc_ref=doc_ref, confidence=0.6)
        return Decision("other")

    if quiz and not pres:
        return Decision("quiz_start", topic=_topic(t, QUIZ, STRONG, WEAK), doc_ref=doc_ref)
    if pres and not (summ or summ_phrase or expl):
        return Decision("presence", doc_ref=doc_ref)
    if summ or summ_phrase:
        return Decision("summary", doc_ref=doc_ref, confidence=0.9 if anchored else 0.5)
    if expl and anchored:
        return Decision("explain", topic=_topic(t, EXPLAIN, STRONG), doc_ref=doc_ref, section=_section(t))
    return Decision("question", doc_ref=doc_ref, confidence=0.8 if s else 0.6)


def _quiz_pending(session: DocSession) -> bool:
    try:
        st = tutor.get(session.tutor_id)
    except Exception:  # noqa: BLE001
        return False
    return bool(st and st.current)


def wants_doc(text: str | None, session: DocSession | None = None) -> bool:
    """الجملة عن ملف مرفوع (أو تكملة كلام عنه)؟"""
    return route(text, session).kind != "other"


# ---- التنفيذ ----
def _grade_speech(r: dict) -> str:
    s = int(r.get("score") or 0)
    if not (r.get("answer") or "").strip():
        head = "مفيش إجابة."
    elif s >= 85:
        head = f"إجابتك صح، النسبة {s} بالمية."
    elif s >= 50:
        head = f"إجابتك صح جزئيًا، النسبة {s} بالمية."
    else:
        head = f"إجابتك غلط للأسف، النسبة {s} بالمية."
    parts = [head]
    if s < 100 and r.get("missing"):
        parts.append("اللي ناقص: " + "، ".join(_short(x, 90) for x in r["missing"][:2]) + ".")
    if s < 85 and r.get("reference"):
        parts.append("الإجابة الصح من الملف: " + _short(r["reference"], 240) + ".")
    elif s >= 50 and r.get("correct"):
        parts.append("اللي صح: " + "، ".join(_short(x, 80) for x in r["correct"][:2]) + ".")
    return " ".join(parts)


def _summary_speech(avg: int | None, count: int) -> str:
    if avg is None or count == 0:
        return "خلص الاختبار من غير إجابات."
    if avg >= 85:
        vibe = "ممتاز، فاهم المنهج"
    elif avg >= 50:
        vibe = "كويس، محتاج تراجع الأجزاء اللي ناقصت"
    else:
        vibe = "محتاج تراجع المنهج تاني"
    return f"خلص الاختبار: جبت متوسط {avg} بالمية في {count} أسئلة — {vibe}. تحب نشرح الجزء اللي غلطت فيه؟"


def handle(text: str, session: DocSession | None = None, speak=None) -> str:
    """بينفّذ نية الملف ويرجّع النص الكامل. لو مش عن الملف يرجّع '' (الدماغ يكمّل).

    speak(sentence) اختيارية: بتنادى بكل جملة هيتقالة بالترتيب — جمل النموذج بعد التحقق منها.
    """
    session = session or _DEFAULT
    d = route(text, session)
    if d.kind == "other":
        return ""
    said = {"n": 0}

    def say(s: str) -> None:
        s = _for_speech(s)
        if s and speak:
            said["n"] += 1
            speak(s)

    if d.kind == "exit":
        session.reset()
        out = "خلاص، سايب الملف. كلّمني عادي."
        say(out)
        return out

    docs_now = docs.list_documents()
    if not docs_now:
        out = docs.NO_DOCS
        say(out)
        return out
    target = d.doc_ref or session.doc_id or docs_now[0]["id"]
    title = next((x.get("title") or x.get("filename") for x in docs_now if x["id"] == target), "الملف")
    out = ""
    try:
        if d.kind == "presence":
            r = docs.brief(target, say=say, max_tokens=VOICE_TOKENS["summary"])
            out = r["text"]
            session.touch("presence", "chat", (r.get("doc") or {}).get("id") or target)
        elif d.kind == "summary":
            r = docs.ask(d.topic or "لخص الملف: موضوعه وأهم النقاط", doc_id=target, mode="summary",
                         on_sentence=say, max_tokens=VOICE_TOKENS["summary"])
            out = r["answer"]
            session.touch("summary", "chat", target)
        elif d.kind == "explain":
            q = d.topic or "الملف: الفكرة الأساسية وأهم النقاط"
            if d.section and SECTION_AR[d.section[0]] not in q:
                q = f"اشرح {SECTION_AR[d.section[0]]} {d.section[1] if d.section[1] != -1 else 'الأخير'}"
            r = docs.ask(q, doc_id=target, mode="explain", section=d.section,
                         on_sentence=say, max_tokens=VOICE_TOKENS["explain"])
            out = r["answer"]
            session.touch("explain", "explain", target)
        elif d.kind == "question":
            r = docs.ask((text or "").strip(), doc_id=target, history=session.history, mode="chat",
                         on_sentence=say, max_tokens=VOICE_TOKENS["chat"])
            out = r["answer"]
            session.touch("question", "chat", target)
        elif d.kind == "quiz_start":
            session.touch("quiz_start", "quiz", target)
            r = tutor.start(session.tutor_id, target, d.topic)
            q = (r.get("current") or {}).get("question") or ""
            out = f"تمام، هنبدأ اختبار من ملف «{title}». السؤال الأول: {q}"
            say(out)
        elif d.kind == "quiz_answer":
            r = tutor.answer(session.tutor_id, text or "")
            grade = r.get("grade") or {}
            r["answer"] = text or ""
            parts = [_grade_speech({**r, **grade})]
            if r.get("finished"):
                summ = r.get("summary") or {}
                parts.append(_summary_speech(summ.get("average"), summ.get("count") or r.get("count", 0)))
                session.mode = "chat"
            elif r.get("next"):
                idx = int(r.get("next_index") or (r.get("index") or 0) + 1)
                parts.append(f"السؤال {ORDINALS[idx - 1] if idx <= len(ORDINALS) else 'رقم ' + str(idx)}: {r['next']['question']}")
            out = " ".join(parts)
            session.touch("quiz_answer", "quiz", target)
            for p in parts:
                say(p)
        elif d.kind == "quiz_next":
            session.touch("quiz_next", "quiz", target)
            r = tutor.next_question(session.tutor_id)
            idx = int(r.get("index") or 1)
            out = f"السؤال {ORDINALS[idx - 1] if idx <= len(ORDINALS) else 'رقم ' + str(idx)}: {(r.get('current') or {}).get('question', '')}"
            say(out)
        elif d.kind == "quiz_repeat":
            session.touch("quiz_repeat", "quiz", target)
            st = tutor.get(session.tutor_id)
            q = (st.current.question if st and st.current else "") or ""
            out = f"السؤال: {q}" if q else "مفيش سؤال شغال. قول «اختبرني» الأول."
            say(out)
        elif d.kind == "quiz_stop":
            r = tutor.stop(session.tutor_id)
            out = _summary_speech(r.get("average"), r.get("count") or 0) if r.get("count") else "خلاص، وقفت الاختبار."
            session.mode = "chat"
            session.touch("quiz_stop", "chat", target)
            say(out)
    except docs.DocError as exc:
        out = _short(str(exc), 200)
        if said["n"] == 0:
            say(out)
    except Exception as exc:  # noqa: BLE001
        out = f"الملف موجود، بس مقدرتش أقرأه دلوقتي ({type(exc).__name__}). حاول تاني بعد شوية."
        if said["n"] == 0:
            say(out)
    if out:
        session.remember(f"(كلام عن ملف: {text})", out)
    return out


def answer(question: str, session: DocSession | None = None, speak=None) -> str:
    """واجهة قديمة (سؤال نصي) — نفس handle."""
    return handle(question, session, speak=speak)

