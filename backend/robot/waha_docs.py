"""جسر بين روبوت الكلام ووحدة فهم الملفات.

بيخلّي «وحش» يرد على «شفت الملف اللي اديتهولك؟» ويجاوب من الملف نفسه،
من غير ما يخرج عن قواعد الالتزام بالمصدر بتاعة backend/docqa.
"""
from __future__ import annotations

import re

from backend.docqa import service as docs

_DOC_WORDS = tuple(w for w in (
    "الملف", "ملف", "الملفات", "ملفات", "المستند", "الورقة", "ال pdf", "pdf",
    "ال word", "word", "اديتهولك", "اديتك", "بعتلك", "بعتلك", "رفعتلك", "رفعته",
    "وصلتك", "وصلني", "document", "file",
))
_CHECK_WORDS = tuple(w for w in (
    "شفت", "شفتى", "عرفت", "فهمت", "قرأت", "وصلك", "وصلني", "اديتك", "اديتهولك", "بعتلك", "رفعتلك",
))
_ASK_WORDS = tuple(w for w in (
    "إيه", "ايه", "كام", "مين", "فين", "متى", "ليه", "لخص", "اشرح", "قول", "صف",
))
_SOURCE_TAG = re.compile(r"\s*[（(][^()]*·[^()]*[)）]")


def _norm(text: str) -> str:
    return " " + re.sub(r"\s+", " ", (text or "").strip().casefold()) + " "


def wants_doc(text: str | None) -> bool:
    """الجملة عن ملف مرفوع؟ (وليس لقطة كاميرا عادية)"""
    if not text:
        return False
    t = _norm(text)
    return any(w in t for w in _DOC_WORDS)


def _is_presence_check(text: str) -> bool:
    t = _norm(text)
    if not any(w in t for w in _CHECK_WORDS):
        return False
    return not any(w in t for w in _ASK_WORDS)


def _for_speech(text: str) -> str:
    """يشيل وسوم المصادر من النطق بس — المعلومة نفسها ما تتغيرش."""
    text = _SOURCE_TAG.sub("", text or "")
    text = re.sub(r"\*\*|[_`#>|~]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def answer(question: str) -> str:
    """يرجّع رد روبوت بالعامية المصرية، ملتزم بمحتوى الملفات المرفوعة."""
    question = (question or "").strip()
    docs_now = docs.list_documents()
    if not docs_now:
        return "لسه مفيش ملفات مرفوعة. ارفع ملف من صفحة فهم الملفات وبعدين اسألني."

    if _is_presence_check(question):
        first = docs_now[0].get("title") or docs_now[0].get("filename", "ملف")
        if len(docs_now) == 1:
            return f"ايوه، لقيت ملف {first} وقرأته. اسألني عليه."
        return f"ايوه، عندي {len(docs_now)} ملفات، أولهم {first}. اسألني على أي واحد فيهم."

    try:
        result = docs.ask(question)
        reply = _for_speech(result.get("answer", ""))
        if not reply:
            return "الملف لا يحتوي على هذه المعلومة."
        return reply
    except Exception as exc:  # noqa: BLE001
        return f"الملف موجود، بس مقدرتش أقرأه دلوقتي ({type(exc).__name__}). حاول تاني بعد شوية."
