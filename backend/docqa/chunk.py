"""تقسيم النص إلى مقاطع واسترجاع المقطع الأقرب للسؤال (بحث كلاسيكي بدون تضمينات).

الاسترجاع هنا مقصود أنه بسيط ومحلي: مفيش نموذج تضمين ولا خدمة خارجية، والقرار
النهائي بيتاخد من النموذج بس جوه المقتطفات اللي هنا.
"""
from __future__ import annotations

import math
import re
from collections import Counter

from . import config as C

_ARABIC_DIACRITICS = re.compile(r"[\u064b-\u0652\u0670\u0640]")
_TOKENS = re.compile(r"[^\W_]+", re.UNICODE)
_SENTENCES = re.compile(r"(?<=[.!؟?؛:;])\s+|\n+")
_SUMMARY_WORDS = ("لخص", "ملخص", "اشرح", "إيه اللي", "اي اللي", "ماذا يحتوي", "عنوان", "موضوع", "محتوى", "ماذا في", "ايه في")


def normalize(text: str) -> str:
    text = _ARABIC_DIACRITICS.sub("", text or "")
    trans = str.maketrans({
        "أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي",
        "ء": "", "ـ": "",
    })
    return text.translate(trans).casefold()


def tokenize(text: str) -> list[str]:
    return [t for t in _TOKENS.findall(normalize(text)) if len(t) > 1 and t not in C.STOPWORDS]


def _split_long(text: str, size: int) -> list[str]:
    pieces: list[str] = []
    buf = ""
    for sent in _SENTENCES.split(text):
        if not sent:
            continue
        while len(sent) > size:
            if buf:
                pieces.append(buf.strip())
                buf = ""
            cut = sent.rfind(" ", 0, size)
            cut = cut if cut > size // 2 else size
            pieces.append(sent[:cut].strip())
            sent = sent[cut:].lstrip()
        if len(buf) + len(sent) + 1 <= size:
            buf = f"{buf} {sent}".strip()
        else:
            if buf:
                pieces.append(buf.strip())
            buf = sent
    if buf.strip():
        pieces.append(buf.strip())
    return pieces


def chunk_sections(sections: list[dict], size: int | None = None, overlap: int | None = None) -> list[dict]:
    size = size or C.CHUNK_CHARS
    overlap = overlap if overlap is not None else C.CHUNK_OVERLAP
    out: list[dict] = []
    for sec in sections:
        text = (sec.get("text") or "").strip()
        if not text:
            continue
        paragraphs = [p.strip() for p in text.split("\n") if p.strip()]
        buf = ""
        for para in paragraphs:
            for piece in _split_long(para, size):
                candidate = f"{buf}\n{piece}".strip() if buf else piece
                if len(candidate) <= size:
                    buf = candidate
                    continue
                if buf:
                    out.append(buf)
                    buf = (buf[-overlap:] + "\n" + piece).strip() if overlap else piece
                else:
                    out.append(piece[:size])
                    buf = piece[size - overlap:] if overlap else ""
        if buf:
            out.append(buf)
    chunks: list[dict] = []
    for i, text in enumerate(out):
        chunks.append({
            "ordinal": i,
            "section": sec.get("label", ""),
            "label": "",       # بيتملّى من اسم الملف + اسم القسم عند الحفظ
            "text": text,
            "tokens": " ".join(sorted(set(tokenize(text)))),
        })
    return chunks


def retrieve(chunks: list[dict], question: str, top_k: int | None = None,
             max_chars: int | None = None) -> list[dict]:
    top_k = top_k or C.TOP_K
    max_chars = max_chars or C.CONTEXT_CHARS
    if not chunks:
        return []
    q_norm = normalize(question)
    q_tokens = set(tokenize(question))
    summary = any(w in q_norm for w in _SUMMARY_WORDS)

    token_sets = [set((c.get("tokens") or "").split()) for c in chunks]
    df = Counter(t for toks in token_sets for t in (toks & q_tokens))
    n = len(chunks)
    idf = {t: math.log(1 + n / (1 + df.get(t, 0))) for t in q_tokens}

    scored: list[tuple[float, int]] = []
    for i, ch in enumerate(chunks):
        score = sum(idf.get(t, 0.0) for t in (token_sets[i] & q_tokens))
        if q_norm and len(q_norm) > 4 and q_norm in normalize(ch.get("text", "")):
            score += 3.0
        if summary:
            score += 1.0 - (i / max(1, n)) * 0.5   # التلخيص يبدأ من أول الملف
        if score > 0:
            scored.append((score, i))

    if not scored:
        # مفيش تطابق لفظي (مثال: سؤال عربي عن ملف إنجليزي) → نعرض أول مقاطع للنموذج
        # عشان يقدر يقرأ بنفسه، وهو اللي هيقرر إن الإجابة مش موجودة.
        result: list[dict] = []
        used = 0
        for i, ch in enumerate(chunks[:top_k]):
            text = ch.get("text", "")
            if used + len(text) > max_chars and result:
                break
            row = dict(ch)
            row["score"] = 0.0
            result.append(row)
            used += len(text)
        return result
    scored.sort(key=lambda x: (-x[0], x[1]))
    picked = sorted(i for _, i in scored[:top_k])

    # ضم المقطع اللي جنبه عشان الجملة المقطوعة ما تضيعش
    expanded = set(picked)
    for i in picked:
        for j in (i - 1, i + 1):
            if 0 <= j < n and j not in expanded and len(expanded) < top_k * 2:
                expanded.add(j)

    result: list[dict] = []
    used = 0
    for i in sorted(expanded):
        text = chunks[i].get("text", "")
        if used + len(text) > max_chars and result:
            break
        row = dict(chunks[i])
        row["score"] = round(next((s for s, k in scored if k == i), 0.0), 3)
        result.append(row)
        used += len(text)
        if used >= max_chars:
            break
    return result
