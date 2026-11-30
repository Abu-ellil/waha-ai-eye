"""استخراج نص من PDF / Word / نص عادي / صورة.

الاستخراج من النصوص وPDF وWord بيتم محليًا من غير أي نموذج. الصفحات المصوّرة والصور
بتتقرأ عبر مزوّد الرؤية المضبوط في .env، والوصف الناتج بيتخزن كنص المفل ليتم السؤال
عليه بنفس قواعد الالتزام بالمصدر.
"""
from __future__ import annotations

import io
import re
import unicodedata
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree as ET

from . import config as C

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


@dataclass
class Extraction:
    kind: str
    sections: list[dict] = field(default_factory=list)   # [{label, text}]
    warnings: list[str] = field(default_factory=list)
    pages: int = 0

    @property
    def text(self) -> str:
        return "\n\n".join(s["text"] for s in self.sections if s.get("text", "").strip())


def clean_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    text = _CONTROL.sub("", text).replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _decode(data: bytes) -> str:
    best, best_bad = "", 10**9
    for enc in ("utf-8-sig", "utf-8", "cp1256", "cp1252"):
        try:
            raw = data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
        bad = raw.count("\ufffd")
        if bad < best_bad:
            best, best_bad = raw, bad
        if bad == 0:
            break
    return clean_text(best)


def _docx_paragraphs(data: bytes) -> tuple[list[str], list[str]]:
    """يرجّع (فقرات المستند، تحذيرات). يقرأ docx كـ ZIP/XML بالـ stdlib — من غير lxml."""
    paras: list[str] = []
    warnings: list[str] = []
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = z.namelist()
            if "word/document.xml" not in names:
                raise ValueError("ملف Word غير صالح (مفيش word/document.xml)")
            targets = [("word/document.xml", "")]
            targets += [(n, f"[{Path(n).stem}] ") for n in sorted(names)
                        if re.fullmatch(r"word/(header|footer)\d*\.xml", n)]
            for name, prefix in targets:
                root = ET.fromstring(z.read(name))
                for p in root.iter(W + "p"):
                    parts: list[str] = []
                    for node in p.iter():
                        if node.tag == W + "t" and node.text:
                            parts.append(node.text)
                        elif node.tag in (W + "tab",):
                            parts.append("\t")
                        elif node.tag in (W + "br", W + "cr"):
                            parts.append("\n")
                    line = clean_text("".join(parts))
                    if line:
                        paras.append(prefix + line)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"تعذّر قراءة ملف Word: {exc}") from exc
    return paras, warnings


def _pdf_text(data: bytes, vision_fn=None) -> tuple[list[dict], int, list[str]]:
    warnings: list[str] = []
    sections: list[dict] = []
    pages = 0
    try:
        import fitz  # PyMuPDF

        with fitz.open(stream=data, filetype="pdf") as doc:
            pages = len(doc)
            for i, page in enumerate(doc):
                txt = clean_text(page.get_text("text"))
                label = f"صفحة {i + 1}"
                if len(txt) < C.MIN_PAGE_CHARS and vision_fn is not None and i < C.MAX_OCR_PAGES:
                    try:
                        pix = page.get_pixmap(matrix=fitz.Matrix(1.5, 1.5), alpha=False)
                        img = pix.tobytes("png")
                        read = clean_text(vision_fn(
                            img,
                            "انقل كل النص المكتوب في هذه الصفحة حرفيًا وبترتيبه. "
                            "لا تضيف ولا تصلح ولا تخمّن أي كلمة. لو مفيش نص اكتب: لا يوجد نص.",
                        ))
                        if len(read) >= C.MIN_PAGE_CHARS:
                            txt = read
                            label += " (قراءة بصرية)"
                        else:
                            warnings.append(f"الصفحة {i + 1} مصوّرة ولم يُستخرج منها نص.")
                    except Exception as exc:  # noqa: BLE001
                        warnings.append(f"تعذّرت قراءة الصفحة {i + 1} بصريًا ({type(exc).__name__}).")
                elif len(txt) < C.MIN_PAGE_CHARS:
                    warnings.append(f"الصفحة {i + 1} بدون نص قابل للاستخراج.")
                if txt:
                    sections.append({"label": label, "text": txt})
            if pages > C.MAX_OCR_PAGES:
                warnings.append(f"تمت قراءة أول {C.MAX_OCR_PAGES} صفحة بصريًا فقط.")
    except ImportError:
        try:
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(data))
            pages = len(reader.pages)
            for i, page in enumerate(reader.pages):
                txt = clean_text(page.extract_text() or "")
                if txt:
                    sections.append({"label": f"صفحة {i + 1}", "text": txt})
                else:
                    warnings.append(f"الصفحة {i + 1} بدون نص قابل للاستخراج.")
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"تعذّر قراءة ملف PDF: {exc}") from exc
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"تعذّر قراءة ملف PDF: {exc}") from exc
    return sections, pages, warnings


def _image_to_jpeg(data: bytes) -> bytes:
    from PIL import Image

    with Image.open(io.BytesIO(data)) as im:
        im = im.convert("RGB")
        im.thumbnail((2000, 2000))
        out = io.BytesIO()
        im.save(out, format="JPEG", quality=85)
        return out.getvalue()


def kind_of(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    if ext in C.PDF_EXT:
        return "pdf"
    if ext in C.DOCX_EXT:
        return "docx"
    if ext in C.IMAGE_EXT:
        return "image"
    if ext in C.TEXT_EXT:
        return "text"
    raise ValueError(
        "الصيغة غير مدعومة. المدعوم: PDF و Word (.docx) وصور (png/jpg/webp/...) "
        "ونصوص (txt/md/csv/json/xml/log). لو عندك .doc قديمة حوّلها لـ .docx."
    )


def extract(data: bytes, filename: str, vision_fn=None) -> Extraction:
    kind = kind_of(filename)
    if len(data) > C.MAX_FILE_MB * 1024 * 1024:
        raise ValueError(f"حجم الملف أكبر من {C.MAX_FILE_MB:g}MB.")

    if kind == "text":
        text = _decode(data)
        if not text:
            raise ValueError("الملف النصي فاضي.")
        return Extraction(kind, [{"label": "النص", "text": text[:C.MAX_TEXT_CHARS]}])

    if kind == "docx":
        paras, warnings = _docx_paragraphs(data)
        text = "\n".join(paras).strip()
        if not text:
            raise ValueError("ملف Word لا يحتوي على نص قابل للقراءة.")
        return Extraction(kind, [{"label": "مستند Word", "text": text[:C.MAX_TEXT_CHARS]}], warnings)

    if kind == "pdf":
        sections, pages, warnings = _pdf_text(data, vision_fn)
        total = sum(len(s["text"]) for s in sections)
        if total > C.MAX_TEXT_CHARS:
            warnings.append("النص تجاوز الحد الأقصى واقتُطع.")
            sections = _trim_sections(sections, C.MAX_TEXT_CHARS)
        return Extraction(kind, sections, warnings, pages)

    # image
    jpeg = _image_to_jpeg(data)
    if vision_fn is None:
        raise ValueError("قراءة الصورة محتاجة مزوّد رؤية (VISION_BASE_URL / VISION_MODEL).")
    text = clean_text(vision_fn(
        jpeg,
        "هذه صورة من ملف المستخدم. انقل كل ما هو مكتوب فيها حرفيًا وبترتيبه، "
        "ثم اكتب وصفًا موجزًا لما يظهر فعليًا فقط. لا تخمّن ولا تضيف أي معلومة غير مرئية. "
        "افصل بين النقاط بأسطر جديدة.",
    ))
    if not text or "لا يوجد نص" in text and len(text) < 30:
        raise ValueError("مزوّد الرؤية لم يستخرج أي محتوى من الصورة. جرّب صورة أوضح أو نموذج رؤية آخر.")
    return Extraction(kind, [{"label": "الصورة (محتوى مستخرج)", "text": text[:C.MAX_TEXT_CHARS]}], [], 1)


def _trim_sections(sections: list[dict], limit: int) -> list[dict]:
    out: list[dict] = []
    left = limit
    for s in sections:
        if left <= 0:
            break
        chunk = s["text"][:left]
        out.append({"label": s["label"], "text": chunk})
        left -= len(chunk)
    return out
