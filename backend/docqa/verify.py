"""فلتر الالتزام بالمصدر — تحقق حتمي بعد (وأثناء) توليد الرد.

النموذج بيتطلب يلتزم بالمقتطفات، بس ده مش ضمان. الفلتر ده بيمرّ على الرد جملة جملة:
- أي رقم (إنجليزي 0-9 أو هندي ٠-٩، بنسب أو كسور) مش موجود في المقتطفات → الجملة تأليف → تتشال.
- أي إحالة لمصدر بين قوسين «(اسم الملف · القسم · جزء ن)» مش من المقتطفات المقدَّمة → إحالة مزوّرة → تتشال.
- ترقيم القوائم في أول السطر (1. / 2) / -) وأعداد بنيوية زي «3 نقاط» مش أرقام معلومات → بيتجاهلوا.
لو كل الجمل اتشالت → الرد يبقى الجملة الثابتة «الملف لا يحتوي على هذه المعلومة.»

التحقق رخيص بما يكفي إنه يشتغل على كل جملة وهي بتنبثّ من النموذج، فالكلام اللي بيتنطق
بيبقى مُتحقَّق منه قبل ما يوصل للصوت — مش بعده.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

NO_ANSWER = "الملف لا يحتوي على هذه المعلومة."

_SOURCE_TAG = re.compile(r"\s*[（(][^()]*·[^()]*[)）]")
_AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
_NUM = re.compile(r"\d+(?:[.,]\d+)*")
# جملة كاملة = بعد علامة نهاية أو سطر جديد؛ الإحالة «(...)» اللي بعد العلامة بتلتصق بالجملة اللي قبلها
_SENT_SPLIT = re.compile(r"(?<=[.!؟?؛:])[ \t]*\r?\n?[ \t]*(?![（(])|\r?\n+(?![（(])")
_LIST_NUM = re.compile(r"^\s*(?:\(?\d{1,2}[\.\)]|[-•–·▪])\s*")
_PART_NUM = re.compile(r"(?:جزء|صفحه|صفحة|قسم|درس)\s*\d+")
# «3 نقاط / 4 أسباب / 5 خطوات» = عدد بنيوي للكلام نفسه مش معلومة من الملف
_STRUCTURAL = re.compile(
    r"\d{1,2}\s*(?:نقط[هة]|نقاط|محاور|محور|أسباب|اسباب|سبب|خطوات|خطوه|خطوة|أمثل[ةه]|امثله|مثال|امثلة|عناصر|عنصر|أجزاء|اجزاء|جزء"
    r"|جمل|فقرات|أسئله|اسئله|سؤال|أسئلة|أفكار|افكار|فكر[ةه]|مراحل|مرحله|قواعد|قاعده|شروط|شرط|أنواع|انواع|نوع"
    r"|فصول|فصل|ابواب|باب|دروس|درس|صفحات|صفحه|تمارين|تمرين|جداول|جدول|حالات|حاله|طرق|طريقه|مكونات|مقومات|خصائص"
    r"|مميزات|فوائد|عيوب|قوانين|قانون|معادلات|معادله|تعريفات|تعريف|نظريات|نظريه|محاضرات|محاضره|ملفات|ملف|كتب|كتاب)")
_COMMON = {"الملف", "ملف", "الملفات", "المستند", "الوثيقه", "صفحه", "صفحة", "جزء", "اجزاء", "أجزاء", "قسم", "من", "في", "الي", "الى", "على"}


def _norm(text: str) -> str:
    text = (text or "").translate(_AR_DIGITS)
    text = re.sub(r"[\u064b-\u0652\u0670\u0640]", "", text)
    text = re.sub(r"[أإآ]", "ا", text).replace("ة", "ه").replace("ى", "ي")
    return re.sub(r"\s+", " ", text).strip().casefold()


def numbers(text: str) -> set[str]:
    """كل الأرقام في النص بصيغتين: زي ما هي ومن غير فواصل (1,200 و 1200 نفس الرقم)."""
    out: set[str] = set()
    for m in _NUM.finditer(text or ""):
        tok = m.group(0).rstrip(".,")
        if tok:
            out.add(tok)
            out.add(tok.replace(",", "").replace(".", ""))
    return out


def split_stream(text: str) -> tuple[list[str], str]:
    """تقسيم نص بيتنبثّ: (الجمل الكاملة، الباقي غير المكتمل)."""
    parts = _SENT_SPLIT.split(text or "")
    if len(parts) <= 1:
        return [], text or ""
    return [p.strip() for p in parts[:-1] if p.strip()], parts[-1]


def sentences(text: str) -> list[str]:
    done, rest = split_stream(text)
    return done + ([rest.strip()] if rest.strip() else [])


@dataclass
class Report:
    answer: str = ""
    dropped: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)

    @property
    def grounded(self) -> bool:
        return not self.dropped


class ContextChecker:
    """السياق (مقتطفات + وسومها) بيتحضّر مرة واحدة، والتحقق على كل جملة بعدها."""

    def __init__(self, chunks: list[dict]):
        self.labels = [_norm(c.get("label", "")) for c in chunks]
        corpus = "\n".join([*(c.get("label", "") for c in chunks), *(c.get("text", "") for c in chunks)])
        self.nums = numbers(corpus)

    # -- أدوات --
    def _in_labels(self, part: str) -> bool:
        p = _norm(part)
        if not p:
            return True
        if any(p in lab for lab in self.labels):
            return True
        toks = [t for t in re.findall(r"[\w\u0621-\u064a]{3,}", p) if t not in _COMMON]
        # اسم ملف مختصر/مكتوب غير كامل: كل كلماته المهمة لازم تظهر في وسم موجود
        return bool(toks) and all(any(t in lab for lab in self.labels) for t in toks)

    def _valid_citation(self, tag: str) -> bool:
        inner = tag.strip()[1:-1]
        parts = [p.strip(" .") for p in inner.split("·")]
        parts = [p for p in parts if p and not _PART_NUM.fullmatch(p)]
        if not parts:
            return True
        return all(self._in_labels(p) for p in parts)

    # -- الفحص --
    def sentence_ok(self, sentence: str) -> tuple[bool, str]:
        """(مقبولة؟، سبب الرفض)."""
        body = _LIST_NUM.sub("", sentence or "")
        if not body.strip():
            return True, ""
        for tag in _SOURCE_TAG.findall(body):
            if not self._valid_citation(tag):
                return False, "citation"
        plain = _SOURCE_TAG.sub("", body)
        plain = _STRUCTURAL.sub("", plain)
        for n in numbers(plain):
            if n not in self.nums:
                return False, f"number:{n}"
        return True, ""


def check(answer: str, chunks: list[dict]) -> Report:
    """فلتر كامل لنص جاهز (لواجهة الويب أو المزوّدات اللي مش بتبثّ)."""
    rep = Report()
    cx = ContextChecker(chunks)
    keep: list[str] = []
    for s in sentences(answer or ""):
        ok, why = cx.sentence_ok(s)
        if ok:
            keep.append(s)
        else:
            rep.dropped.append(s)
            rep.issues.append(why)
    text = " ".join(keep).strip()
    if (answer or "").strip() and not text:
        text = NO_ANSWER
    rep.answer = text
    return rep


class Sink:
    """نقطة النهاية لجمل النموذج أثناء البثّ: تتحقّق، تتشال المؤلَّفة، والباقي يتندى للنطق."""

    def __init__(self, chunks: list[dict], speak=None):
        self.cx = ContextChecker(chunks)
        self.speak = speak
        self.said: list[str] = []
        self.dropped: list[str] = []
        self.issues: list[str] = []

    def __call__(self, sentence: str):
        s = (sentence or "").strip()
        if len(s) < 2:          # بقايا تقسيم (حرف ربط لوحده مثلًا)
            return
        ok, why = self.cx.sentence_ok(s)
        if not ok:
            self.dropped.append(s)
            self.issues.append(why)
            return
        self.said.append(s)
        if self.speak:
            self.speak(s)

    @property
    def text(self) -> str:
        return " ".join(self.said).strip()

    def report(self) -> Report:
        return Report(answer=self.text, dropped=list(self.dropped), issues=list(self.issues))
