"""وضع المدرّس — شرح مبسّط + اختبار مع تصحيح بنسبة.

الاختبار بيمشي كده: اختيار مقطع من الملف → النموذج يكتب سؤال وإجابة مرجعية **من المقطع** →
الطالب يجاوب (صوت أو كتابة) → النموذج يقارن إجابة الطالب بالمرجع والنص ويرجّع نسبة + اللي ناقص.
كل سؤال مرتبط بالمقطع اللي طلع منه، فالمرجع دايمًا من الملف مش من دماغ النموذج، وأي رقم في
السؤال بيتتحقق منه إنه في النص.

الجلسات في الذاكرة (dict + قفل) بمفتاح من المستخدم: «voice:<اسم>» للروبوت و«web:<doc_id>» للواجهة.
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from . import chunk as CH
from . import config as C
from . import llm, service, verify
from .service import DocError

QUESTION_SYSTEM = (
    "أنت معلّم بيكتب سؤال امتحان قصير من نص معيّن. قواعد صارمة:\n"
    "1. جواب السؤال لازم يكون مكتوب صراحةً في النص — مفيش أي معلومة من عندك.\n"
    "2. السؤال جملة واحدة واضحة بالمصري أو الفصحى البسيطة، من غير الإجابة جواه.\n"
    "3. اكتب الإجابة المرجعية من النص (سطرين كحد أقصى) و3 نقاط أساسية لازم تذكرها الإجابة الكاملة.\n"
    "4. الرد JSON فقط بالشكل: {\"question\":\"...\",\"reference\":\"...\",\"points\":[\"...\",\"...\",\"...\"]}"
)
GRADE_SYSTEM = (
    "أنت مصحّح امتحانات عادل. بتقارن إجابة الطالب بإجابة مرجعية مستخرجة من نص الملف. قواعد:\n"
    "1. مصدر الحقيقة هو النص والمرجع بس — ماتحاسبش الطالب على حاجة مش فيهم.\n"
    "2. قدّر نسبة الصحة من 0 لـ100: 90-100 كل النقاط الأساسية صح؛ 60-89 جزء كبير صح مع نقص؛ "
    "30-59 فكرة عامة بس أو فيها أخطاء؛ 0-29 غلط أو خارج الموضوع أو «مش عارف».\n"
    "3. اذكر باختصار النقاط اللي جاوبها صح والنقاط اللي ناقصة (من النقاط الأساسية).\n"
    "4. الرد JSON فقط بالشكل: {\"score\":85,\"verdict\":\"صح\",\"correct\":[\"...\"],\"missing\":[\"...\"]}"
    " — verdict واحد من: صح / جزئي / غلط."
)

_LOCK = threading.Lock()
_SESSIONS: dict[str, "TutorState"] = {}

_GIVEUP = re.compile(r"^\s*(?:مش| مب|مش عارف|معلشي|اعرفش|عارفش|مش فاكر|نسيت|اد ايه|آه|اوه|امم|اه|ايه|يعني)\s*$"
                     r"|(مش عارف|اعرفش|عارفش|مش فاكر|نسيت)", re.I)


@dataclass
class QuizItem:
    ordinal: int
    label: str
    text: str
    question: str
    reference: str
    points: list[str]
    topic: str | None = None

    def public(self) -> dict:
        return {"ordinal": self.ordinal, "label": self.label, "question": self.question}


@dataclass
class TutorState:
    session_id: str
    doc_id: str = ""
    topic: str | None = None
    asked: list[int] = field(default_factory=list)
    current: QuizItem | None = None
    results: list[dict] = field(default_factory=list)
    updated: float = field(default_factory=time.time)

    @property
    def average(self) -> int | None:
        scores = [r["score"] for r in self.results if r.get("score") is not None]
        return int(round(sum(scores) / len(scores))) if scores else None


# ---- تخزين الجلسات ----
def _prune() -> None:
    cutoff = time.time() - C.TUTOR_TTL
    for k in [k for k, s in _SESSIONS.items() if s.updated < cutoff]:
        _SESSIONS.pop(k, None)


def get(session_id: str) -> TutorState | None:
    with _LOCK:
        _prune()
        st = _SESSIONS.get(session_id)
        if st:
            st.updated = time.time()
        return st


def state(session_id: str) -> dict | None:
    st = get(session_id)
    return _public(st) if st else None


def _public(st: TutorState) -> dict:
    doc = service.get_document(st.doc_id) or {}
    return {
        "session_id": st.session_id, "doc_id": st.doc_id,
        "doc_title": doc.get("title") or doc.get("filename", ""),
        "topic": st.topic, "max_questions": C.QUIZ_MAX,
        "index": len(st.results) + 1, "asked": len(st.asked), "count": len(st.results),
        "current": st.current.public() if st.current else None,
        "average": st.average, "results": st.results[-C.QUIZ_MAX * 2:],
        "finished": not st.current and bool(st.results),
    }


def stop(session_id: str) -> dict:
    """ينهي الاختبار ويرجّع الملخص."""
    with _LOCK:
        st = _SESSIONS.pop(session_id, None)
    if not st:
        return {"session_id": session_id, "count": 0, "average": None, "results": [], "stopped": False}
    out = _public(st)
    out["stopped"] = True
    out["count"] = len(st.results)
    return out


# ---- اختيار المقطع وتوليد السؤال ----
def _pick_chunk(st: TutorState, n_asked: int) -> dict | None:
    chunks = service.load_chunks(st.doc_id)
    if not chunks:
        return None
    ex = set(st.asked)
    cands = [c for c in chunks if c["ordinal"] not in ex and len(c["text"].strip()) >= C.QUIZ_MIN_CHARS]
    if not cands:
        cands = [c for c in chunks if c["ordinal"] not in ex] or chunks
    if st.topic:
        hit = CH.retrieve(cands, st.topic, top_k=1, max_chars=10 ** 9)
        if hit:
            return hit[0]
    # بدون موضوع: مقاطع متباعدة بالترتيب عشان الأسئلة تغطي الملف مش أول صفحة بس
    step = max(1, len(cands) // max(1, C.QUIZ_MAX))
    return cands[(n_asked * step) % len(cands)]


def _clean_list(v: Any, limit: int = 4) -> list[str]:
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list):
        return []
    out = []
    for x in v:
        s = " ".join(str(x).split()).strip(" -••")
        if s:
            out.append(s[:240])
    return out[:limit]


def _fallback_question(chunk: dict) -> dict:
    """النموذج فشل أو ظلّ → سؤال من أول جملة فعلية في المقطع، والمرجع من المقطع نفسه."""
    body = verify._LIST_NUM.sub("", chunk.get("text", "")).strip()
    sents = [s.strip() for s in verify.sentences(body) if len(s.strip()) > 20]
    first = sents[0] if sents else body[:200]
    return {"question": f"اشرح بأسلوبك: «{first}»",
            "reference": " ".join(sents[:2])[:400] or first,
            "points": [s[:120] for s in sents[1:3]]}


def make_question(chunk: dict, topic: str | None = None) -> QuizItem:
    text = chunk.get("text", "")
    user = (f"النص من الملف:\n{text[:2800]}\n\n"
            f"الموضوع المطلوب (لو فيه): {topic or 'أي فكرة أساسية في النص'}\n\nاكتب سؤالًا واحدًا.")
    data = None
    for attempt in range(2):
        data = llm.chat_json([{"role": "system", "content": QUESTION_SYSTEM}, {"role": "user", "content": user}],
                             max_tokens=360)
        q = str((data or {}).get("question") or "").strip()
        ref = str((data or {}).get("reference") or "").strip()
        ok = len(q) >= 10 and len(ref) >= 5 and verify.numbers(q) <= verify.numbers(text)
        if ok:
            break
        if attempt == 0:
            user += "\n\nتنبيه: المحاولة السابقة كان فيها رقم أو معلومة مش في النص — التزم بالنص حرفيًا."
        data = None
    if not data:
        data = _fallback_question(chunk)
    return QuizItem(ordinal=int(chunk.get("ordinal", 0)), label=chunk.get("label", ""), text=text,
                    question=str(data.get("question") or "").strip(),
                    reference=str(data.get("reference") or "").strip(),
                    points=_clean_list(data.get("points")), topic=topic)


def _next(st: TutorState, topic: str | None = None) -> dict:
    chunk = _pick_chunk(st, len(st.asked))
    if chunk is None:
        raise DocError("الملف اللي مختاره مش موجود.")
    st.topic = topic or st.topic
    item = make_question(chunk, st.topic)
    st.current = item
    st.asked.append(item.ordinal)
    st.updated = time.time()
    return _public(st)


# ---- العمليات العامة ----
def start(session_id: str, doc_id: str | None = None, topic: str | None = None) -> dict:
    """يبدأ اختبار من ملف (أو آخر ملف مرفوع) ويطرح أول سؤال."""
    doc = service.get_document(doc_id) if doc_id else None
    if doc is None:
        items = service.list_documents()
        if not items:
            raise DocError(service.NO_DOCS)
        doc = service.get_document(items[0]["id"]) or items[0]
    with _LOCK:
        _prune()
        st = TutorState(session_id=session_id, doc_id=doc["id"], topic=topic)
        _SESSIONS[session_id] = st
    return _next(st, topic)


def answer(session_id: str, user_answer: str) -> dict:
    """يصحّح إجابة السؤال الحالي. يرجّع النسبة + الصح/الناقص + المرجع + السؤال التالي (لو فيه)."""
    st = get(session_id)
    if st is None or st.current is None:
        raise DocError("مفيش سؤال مستني إجابة دلوقتي. قول «اختبرني» الأول.")
    item = st.current
    user_answer = (user_answer or "").strip()
    if not user_answer or _GIVEUP.search(user_answer):
        grade = {"score": 0, "verdict": "غلط", "correct": [], "missing": list(item.points)[:3]}
    else:
        grade = _grade(item, user_answer)
    st.current = None
    st.results.append({"question": item.question, "label": item.label, "answer": user_answer[:400],
                       "score": grade["score"], "verdict": grade["verdict"],
                       "correct": grade["correct"], "missing": grade["missing"],
                       "reference": item.reference, "ordinal": item.ordinal})
    st.updated = time.time()
    out = {"grade": grade, "reference": item.reference, "points": item.points, "label": item.label,
           "question": item.question, "count": len(st.results), "average": st.average,
           "index": len(st.results)}
    finished = len(st.results) >= C.QUIZ_MAX
    if not finished:
        try:
            nxt = _next(st)
            out["next"] = nxt["current"]
            out["next_index"] = nxt["index"]
        except DocError:
            finished = True
    if finished:
        out["finished"] = True
        out["summary"] = {"count": len(st.results), "average": st.average,
                          "results": [{"question": r["question"], "score": r["score"], "verdict": r["verdict"]}
                                      for r in st.results]}
        with _LOCK:
            _SESSIONS.pop(session_id, None)
    return out


def next_question(session_id: str, topic: str | None = None) -> dict:
    """يتخطى السؤال الحالي (من غير تصحيح) ويطرح اللي بعده."""
    st = get(session_id)
    if st is None:
        raise DocError("مفيش اختبار شغال. قول «اختبرني» الأول.")
    if st.current is not None:
        st.results.append({"question": st.current.question, "label": st.current.label, "answer": "",
                           "score": None, "verdict": "متخطّى", "correct": [], "missing": [],
                           "reference": st.current.reference, "ordinal": st.current.ordinal})
        st.current = None
    if len([r for r in st.results if r.get("score") is not None]) >= C.QUIZ_MAX:
        raise DocError("خلصت الأسئلة المحددة للاختبار ده.")
    return _next(st, topic)


def _overlap_score(user: str, ref: str, points: list[str]) -> int:
    """احتياط: نسبة تقريبية من تطابق الكلمات لو المزوّد فشل في التصحيح."""
    want = set(CH.tokenize(" ".join([ref, *points]))) - C.STOPWORDS
    got = set(CH.tokenize(user)) - C.STOPWORDS
    if not want or not got:
        return 0
    recall = len(want & got) / len(want)
    precision = len(want & got) / len(got)
    return int(max(0, min(100, round(100 * (0.75 * recall + 0.25 * precision)))))


def _grade(item: QuizItem, user: str) -> dict:
    user_msg = (f"النص من الملف:\n{item.text[:2500]}\n\nالسؤال: {item.question}\n"
                f"الإجابة المرجعية: {item.reference}\nالنقاط الأساسية: {'؛ '.join(item.points) or '—'}\n\n"
                f"إجابة الطالب: {user[:1200]}\n\nصحّح الإجابة.")
    data = llm.chat_json([{"role": "system", "content": GRADE_SYSTEM}, {"role": "user", "content": user_msg}],
                         max_tokens=260)
    d: dict = data if isinstance(data, dict) else {}
    raw = d.get("score")
    score: float | None = None
    if isinstance(raw, (int, float, str)) and str(raw).strip() != "":
        try:
            score = float(raw)
        except ValueError:
            score = None
    if score is None or not (0 <= score <= 100):
        s = _overlap_score(user, item.reference, item.points)
        return {"score": s, "verdict": _verdict(s), "correct": [], "missing": list(item.points)[:3],
                "graded_by": "heuristic"}
    s = int(round(score / 5.0) * 5)
    verdict = str(d.get("verdict") or "").strip()
    return {"score": s, "verdict": verdict if verdict in ("صح", "جزئي", "غلط") else _verdict(s),
            "correct": _clean_list(d.get("correct"), 3), "missing": _clean_list(d.get("missing"), 3),
            "graded_by": "model"}


def _verdict(score: int) -> str:
    return "صح" if score >= 85 else "جزئي" if score >= 50 else "غلط"


def explain(question: str, doc_id: str | None = None, section: tuple[str, int] | None = None,
            on_sentence=None, max_tokens: int | None = None) -> dict:
    """شرح مدرّس من الملف — نفس ضمانات service.ask(mode='explain')."""
    return service.ask(question, doc_id=doc_id, mode="explain", section=section,
                       on_sentence=on_sentence, max_tokens=max_tokens)
