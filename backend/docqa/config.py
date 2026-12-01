"""إعدادات وتخزين وحدة فهم الملفات.

كل القيم قابلة للتعديل من .env بدون لمس الكود. قاعدة البيانات هي نفس قاعدة AI EYE
( data/waha.db ) والملفات الأصلية بتتخزن تحت data/documents/files/<id>/ .
"""
from __future__ import annotations

import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = Path(os.getenv("WAHA_DATA_DIR", str(ROOT / "data"))).expanduser()
DOCS_DIR = DATA_DIR / "documents"
FILES_DIR = DOCS_DIR / "files"
DB_PATH = DATA_DIR / "waha.db"
for _p in (DOCS_DIR, FILES_DIR):
    _p.mkdir(parents=True, exist_ok=True)


def _f(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def _i(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


MAX_FILE_MB = _f("DOCS_MAX_FILE_MB", 25)
MAX_TEXT_CHARS = _i("DOCS_MAX_TEXT_CHARS", 2_000_000)
CHUNK_CHARS = _i("DOCS_CHUNK_CHARS", 1400)
CHUNK_OVERLAP = _i("DOCS_CHUNK_OVERLAP", 200)
TOP_K = _i("DOCS_TOP_K", 6)
CONTEXT_CHARS = _i("DOCS_CONTEXT_CHARS", 12000)
MAX_OCR_PAGES = _i("DOCS_MAX_OCR_PAGES", 12)
MIN_PAGE_CHARS = _i("DOCS_MIN_PAGE_CHARS", 20)
LLM_TIMEOUT = _f("DOCS_LLM_TIMEOUT", 150)
VISION_TIMEOUT = _f("DOCS_VISION_TIMEOUT", 180)

# جلسة الملفات بالصوت: قد إيه السؤال اللي بعده يفضل «عن الملف» من غير ما يذكره
SESSION_TTL = _f("DOCS_SESSION_TTL", 150)
# وضع المدرّس: عمر جلسة الاختبار، عدد الأسئلة، أقل طول مقطع يصلح لسؤال
TUTOR_TTL = _i("DOCS_TUTOR_TTL", 1800)
QUIZ_MAX = _i("DOCS_QUIZ_MAX", 5)
QUIZ_MIN_CHARS = _i("DOCS_QUIZ_MIN_CHARS", 250)
# auto = النموذج يحسم الجمل الغامضة في جلسة ملف نشطة فقط · off = قواعد بس · on = دايمًا
INTENT_LLM = os.getenv("DOCS_INTENT_LLM", "auto").strip().lower()

# أقصى توكنز للرد حسب الوضع (الصوت بيقلّلها كمان عشان الرد يفضل قصير)
MAX_TOKENS = {"chat": 700, "summary": 500, "explain": 900}

# auto = محلي أولًا ثم السحابي لو فشل · local/cloud = إجبار واحد منهم
PROVIDER = os.getenv("DOCS_PROVIDER", "auto").strip().lower()
MODEL = os.getenv("DOCS_MODEL", "").strip()
VISION_MODEL = (os.getenv("DOCS_VISION_MODEL", "") or os.getenv("VISION_MODEL", "")).strip()

TEXT_EXT = {".txt", ".md", ".markdown", ".csv", ".json", ".xml", ".log", ".yaml", ".yml", ".py", ".js", ".ts"}
DOCX_EXT = {".docx"}
PDF_EXT = {".pdf"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"}
SUPPORTED_EXT = TEXT_EXT | DOCX_EXT | PDF_EXT | IMAGE_EXT

# قواعد الالتزام بالمصدر — زي ما طلب المستخدم: ميألفش حاجة من عنده.
GROUND_SYSTEM = (
    "أنت مساعد للقراءة من ملفات المستخدم فقط. قواعد صارمة وغير قابلة للكسر:\n"
    "1. تستخدم حصريًا المقتطفات المرفقة من الملف(ات). ماتستخدمش معرفتك العامة، وماتستنتجش، "
    "وماتضيفش أي رقم أو اسم أو تاريخ أو رأي مش مكتوب حرفيًا في المقتطفات.\n"
    "2. لو الإجابة مش موجودة صراحةً في المقتطفات، قول حرفيًا: «الملف لا يحتوي على هذه المعلومة.» "
    "وماتحاولش تكمّل ولا تخمّن ولا تترجم من عندك.\n"
    "3.لو السؤال بيطلب تلخيص أو شرح، اشرح بس اللي موجود في المقتطفات، واربط كل جملة بمصدرها "
    "بصيغة (اسم الملف · القسم) كما هو مكتوب في المقتطفات.\n"
    "4. ماتقولش «غالبًا» أو «على الأرجح» أو «يبدو أن» إلا لو النص نفسه بيقول كده.\n"
    "5. لو المقتطفات متضاربة، اذكر التعارض بين المصادر من غير ما تختار طرف من عندك.\n"
    "6. جاوب بالعربية بوضوح، بلا إيموجي، وبلا أي مقدمة برة الملف زي «بناءً على معرفتي»."
)

# شرح مدرّس: نفس قواعد الالتزام، بس بأسلوب تعليمي مبسّط وخطوات.
EXPLAIN_SYSTEM = (
    "أنت معلّم بتحشرح لطالب بالعامية المصرية البسيطة، من ملف المستخدم بس. قواعد صارمة وغير قابلة للكسر:\n"
    "1. مصدرك الوحيد المقتطفات المرفقة. ماتضيفش أي معلومة أو رقم أو اسم أو تاريخ مش مكتوب حرفيًا في المقتطفات.\n"
    "2. لو الجزء المطلوب شرحه مش موجود في المقتطفات قول حرفيًا: «الجزء ده مش موجود في الملف.» وماتكمّلش من عندك.\n"
    "3. رتّب الشرح: الفكرة الأساسية في جملة واحدة، ثم الخطوات أو الأسباب واحدة واحدة بجمل قصيرة، "
    "ثم مثال توضيحي قصير.\n"
    "4. المثال لو مش من الملف لازم يبدأ بجملة «مثال من عندي للتوضيح:» ويوضّح الفكرة بس من غير ما يضيف حقائق.\n"
    "5. اذكر مصدر كل فكرة بين قوسين بصيغة (اسم الملف · القسم · جزء ن) كما هو مكتوب في المقتطفات.\n"
    "6. بلا إيموجي ولا مقدمة عامة. لو المقتطفات متضاربة اذكر التعارض من غير ما تختار طرف من عندك."
)

SUMMARY_SYSTEM = GROUND_SYSTEM + (
    "\n\nالمطلوب دلوقتي: تقديم الملف للقارئ في 2 إلى 4 جمل — موضوعه وأهم النقاط الأساسية فيه — "
    "وكل نقطة بمصدرها بين قوسين. ماتضيفش تقييم من عندك."
)

STOPWORDS = set(
    "من في على عن مع إلى الي اللي الذي التي هذا هذه ذلك تلك كان كانت يكون تكون هو هي هم هن "
    "ما ماذا مالذي إيه ايه ليه لماذا كيف متى اين أين هل أو و ب ل ك ف قد بعد قبل بين بدون "
    "كل بعض هناك هنا ثم أيضا فقط غير داخل خارج عند قبل نفس نفسه كيفية معلومات "
    "الملف المستند المحتوى النص سؤال الجواب".split()
)


@contextmanager
def db():
    con = sqlite3.connect(DB_PATH, timeout=15)
    con.row_factory = sqlite3.Row
    try:
        yield con
        con.commit()
    finally:
        con.close()


def init_schema() -> None:
    with db() as con:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS documents(
              id TEXT PRIMARY KEY,
              filename TEXT NOT NULL,
              title TEXT NOT NULL,
              kind TEXT NOT NULL,
              mime TEXT NOT NULL,
              size INTEGER NOT NULL,
              pages INTEGER NOT NULL DEFAULT 0,
              chunks INTEGER NOT NULL DEFAULT 0,
              chars INTEGER NOT NULL DEFAULT 0,
              preview TEXT NOT NULL DEFAULT '',
              content TEXT NOT NULL DEFAULT '',
              warnings TEXT NOT NULL DEFAULT '',
              image_path TEXT NOT NULL DEFAULT '',
              created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS doc_chunks(
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              doc_id TEXT NOT NULL,
              ordinal INTEGER NOT NULL,
              label TEXT NOT NULL,
              text TEXT NOT NULL,
              tokens TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS doc_qa(
              id TEXT PRIMARY KEY,
              doc_id TEXT NOT NULL,
              question TEXT NOT NULL,
              answer TEXT NOT NULL,
              sources TEXT NOT NULL DEFAULT '[]',
              created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_doc_chunks_doc ON doc_chunks(doc_id, ordinal);
            CREATE INDEX IF NOT EXISTS idx_documents_created ON documents(created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_doc_qa_doc ON doc_qa(doc_id, created_at);
            """
        )


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id() -> str:
    return uuid.uuid4().hex[:12]


init_schema()
