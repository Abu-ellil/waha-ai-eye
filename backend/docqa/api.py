"""مسارات فهم الملفات: /api/docs/* — مضافة جنب مسارات Core الموجودة."""
from __future__ import annotations

import os

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from . import config as C
from . import llm, service, tutor

router = APIRouter(prefix="/api/docs", tags=["documents"])


class AskPayload(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    doc_id: str | None = None
    history: list[dict] = Field(default_factory=list, max_length=20)
    mode: str = Field("chat", pattern="^(chat|explain|summary)$")
    # «page 3» / «part 2» / «chapter 4» — اختيار المقاطع من وسم القسم بدل البحث الكلمي
    section: str | None = Field(None, max_length=40)


class BriefPayload(BaseModel):
    doc_id: str | None = None


class QuizStartPayload(BaseModel):
    session_id: str = Field(min_length=1, max_length=80)
    doc_id: str | None = None
    topic: str | None = Field(None, max_length=400)


class QuizAnswerPayload(BaseModel):
    session_id: str = Field(min_length=1, max_length=80)
    answer: str = Field(min_length=1, max_length=2000)


class QuizSessionPayload(BaseModel):
    session_id: str = Field(min_length=1, max_length=80)


def _section(raw: str | None) -> tuple[str, int] | None:
    if not raw:
        return None
    kind, _, n = raw.strip().lower().partition(" ")
    try:
        return kind, int(n)
    except ValueError:
        return service.parse_section(raw)


@router.get("/status")
def docs_status():
    return {"supported": sorted(C.SUPPORTED_EXT), "max_file_mb": C.MAX_FILE_MB,
            "grounded_only": True, "modes": ["chat", "explain", "summary", "quiz"],
            "quiz_max": C.QUIZ_MAX, **llm.status()}


class ModelPayload(BaseModel):
    # فاضي = رجوع للوضع التلقائي (التطبيق يختار من الموديلات المتاحة)
    model: str = Field("", max_length=160)


@router.post("/model")
def set_text_model(payload: ModelPayload):
    """اختيار موديل النص بنفسك (DOCS_MODEL) — بيتكتب في .env وبيشتغل فورًا من غير إعادة تشغيل."""
    model = payload.model.strip()
    try:
        from backend.settings_api import ENV_PATH  # نفس ملف .env اللي بيقراه Core
        lines = ENV_PATH.read_text(encoding="utf-8").splitlines() if ENV_PATH.exists() else []
        out: list[str] = []
        hit = False
        for ln in lines:
            if ln.startswith("DOCS_MODEL="):
                out.append(f"DOCS_MODEL={model}")
                hit = True
            else:
                out.append(ln)
        if not hit:
            out.append(f"DOCS_MODEL={model}")
        ENV_PATH.write_text("\n".join(out) + "\n", encoding="utf-8")
    except OSError as exc:
        raise HTTPException(500, f"تعذّر كتابة .env: {exc}") from exc
    os.environ["DOCS_MODEL"] = model
    C.MODEL = model  # يشتغل فورًا — llm بيقرا C.MODEL وقت النداء
    return {"ok": True, "model": model, "models": llm.chat_models()}


@router.post("/upload", status_code=201)
async def upload_document(file: UploadFile = File(...), title: str | None = Form(None)):
    data = await file.read()
    try:
        doc = await run_in_threadpool(service.save_document, file.filename or "file", data, title)
    except service.DocError as exc:
        status = 503 if "رؤية" in str(exc) else 400
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    return {"ok": True, "document": doc}


@router.get("")
def list_documents():
    return {"items": service.list_documents()}


@router.post("/ask")
async def ask_document(payload: AskPayload):
    try:
        return await run_in_threadpool(service.ask, payload.question, payload.doc_id, payload.history,
                                       payload.mode, _section(payload.section))
    except service.DocError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"تعذّر توليد الرد: {type(exc).__name__}: {str(exc)[:180]}") from exc


@router.post("/brief")
async def brief_document(payload: BriefPayload):
    """"شفت الملف؟" → تقديم الملف من محتواه (نفس اللي بيقوله الروبوت بالصوت)."""
    try:
        return await run_in_threadpool(service.brief, payload.doc_id)
    except service.DocError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"تعذّر تقديم الملف: {type(exc).__name__}: {str(exc)[:180]}") from exc


# ---- وضع المدرّس: اختبار ----
@router.post("/tutor/quiz/start")
async def quiz_start(payload: QuizStartPayload):
    try:
        return await run_in_threadpool(tutor.start, payload.session_id, payload.doc_id, payload.topic)
    except service.DocError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"تعذّر توليد السؤال: {type(exc).__name__}: {str(exc)[:180]}") from exc


@router.post("/tutor/quiz/answer")
async def quiz_answer(payload: QuizAnswerPayload):
    try:
        return await run_in_threadpool(tutor.answer, payload.session_id, payload.answer)
    except service.DocError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"تعذّر التصحيح: {type(exc).__name__}: {str(exc)[:180]}") from exc


@router.post("/tutor/quiz/next")
async def quiz_next(payload: QuizStartPayload):
    try:
        return await run_in_threadpool(tutor.next_question, payload.session_id, payload.topic)
    except service.DocError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"تعذّر توليد السؤال: {type(exc).__name__}: {str(exc)[:180]}") from exc


@router.post("/tutor/quiz/stop")
def quiz_stop(payload: QuizSessionPayload):
    return tutor.stop(payload.session_id)


@router.get("/tutor/state/{session_id}")
def tutor_state(session_id: str):
    st = tutor.state(session_id)
    if st is None:
        raise HTTPException(404, "مفيش اختبار شغال بالجلسة دي.")
    return st


@router.get("/{doc_id}")
def get_document(doc_id: str):
    doc = service.get_document(doc_id)
    if doc is None:
        raise HTTPException(404, "الملف مش موجود.")
    return doc


@router.get("/{doc_id}/text")
def get_document_text(doc_id: str):
    text = service.document_text(doc_id)
    if text is None:
        raise HTTPException(404, "الملف مش موجود.")
    return {"doc_id": doc_id, "text": text}


@router.get("/{doc_id}/history")
def get_document_history(doc_id: str):
    doc = service.get_document(doc_id)
    if doc is None:
        raise HTTPException(404, "الملف مش موجود.")
    return {"items": doc["history"]}


@router.delete("/{doc_id}")
def delete_document(doc_id: str):
    if not service.delete_document(doc_id):
        raise HTTPException(404, "الملف مش موجود.")
    return {"ok": True}
