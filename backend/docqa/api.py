"""مسارات فهم الملفات: /api/docs/* — مضافة جنب مسارات Core الموجودة."""
from __future__ import annotations

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from . import config as C
from . import llm, service

router = APIRouter(prefix="/api/docs", tags=["documents"])


class AskPayload(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    doc_id: str | None = None
    history: list[dict] = Field(default_factory=list, max_length=20)


@router.get("/status")
def docs_status():
    return {"supported": sorted(C.SUPPORTED_EXT), "max_file_mb": C.MAX_FILE_MB,
            "grounded_only": True, **llm.status()}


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
        return await run_in_threadpool(service.ask, payload.question, payload.doc_id, payload.history)
    except service.DocError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"تعذّر توليد الرد: {type(exc).__name__}: {str(exc)[:180]}") from exc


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
