"""مسارات الروبوت داخل Core API — مضافة جنب المسارات الموجودة من غير تغييرها."""
from __future__ import annotations

import base64

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import config as C
from .service import RobotService

router = APIRouter(prefix="/api/robot", tags=["robot"])
_service: RobotService | None = None


def configure_robot(frame_provider, event_sink=None, log=print):
    """بيُستدعى من backend/app.py بعد تهيئة الكاميرا المشتركة."""
    global _service
    _service = RobotService(frame_provider, event_sink, log)
    return _service


def get_service() -> RobotService:
    if _service is None:
        raise HTTPException(503, "خدمة الروبوت مش مهيّأة بعد.")
    return _service


class StartPayload(BaseModel):
    ptz: bool = True
    ask_force: bool = False
    talk_force: bool = False


class SpeakPayload(BaseModel):
    text: str = Field(min_length=1, max_length=600)


class RegisterPayload(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    seconds: float = Field(default=5.0, ge=2, le=30)


class WakePayload(BaseModel):
    enabled: bool = True


class AnalyzePayload(BaseModel):
    question: str = Field(default="إيه اللي شايفه؟", max_length=300)


class DirectPayload(BaseModel):
    text: str = Field(min_length=1, max_length=200)


@router.get("/status")
def robot_status():
    return get_service().status()


@router.get("/config")
def robot_config():
    # مفيش أي قيمة سرية هنا (رمز التحقق/ال serial مش بيرجعوا للواجهة)
    return {"ptz": C.ROBOT_PTZ, "wake": C.ROBOT_WAKE, "sound_scan": C.ROBOT_SOUND_SCAN,
            "speaker": C.ROBOT_SPEAKER, "llm": C.ROBOT_LLM, "fps": C.ROBOT_FPS,
            "known_faces": [p.name for p in C.FACES_DIR.iterdir() if p.is_dir()]}


@router.post("/start")
def robot_start(payload: StartPayload = StartPayload()):
    return get_service().start(payload.model_dump())


@router.post("/stop")
def robot_stop():
    return get_service().stop()


@router.post("/speak")
def robot_speak(payload: SpeakPayload):
    engine = get_service().speak(payload.text)
    return {"ok": bool(engine), "engine": engine}


@router.post("/register")
def robot_register(payload: RegisterPayload):
    saved = get_service().register(payload.name, payload.seconds)
    return {"ok": saved > 0, "saved": saved, "name": payload.name}


@router.post("/wake")
def robot_wake(payload: WakePayload):
    svc = get_service()
    if payload.enabled:
        if svc.wake is None:
            if svc.talker is None:
                raise HTTPException(409, "الحوار مش جاهز — شغّل الروبوت أولًا.")
            from waha_wake import WakeWord
            svc.wake = WakeWord(on_trigger=lambda name: svc.talker.start(name, None, new=False, force_cooldown=True, ack=True),
                                name_fn=svc._visible_name,
                                busy_fn=lambda: (svc.asker is not None and svc.asker.busy)
                                                or (svc.talker is not None and svc.talker.busy),
                                log=svc.say)
            svc.wake.start()
    elif svc.wake is not None:
        svc.wake.stop()
        svc.wake = None
    return {"ok": True, "wake": bool(svc.wake and svc.wake.running)}


@router.get("/docs")
def robot_docs():
    path = C.ROOT / "docs" / "ROBOT.md"
    if not path.exists():
        raise HTTPException(404, "الملف مش موجود.")
    return {"markdown": path.read_text(encoding="utf-8")}


@router.get("/snapshot")
def robot_snapshot():
    jpg = get_service().frame_provider()
    if not jpg:
        raise HTTPException(409, "البث مش شغال — شغّل الكاميرا أولًا.")
    return {"image_base64": base64.b64encode(jpg).decode("ascii"), "mime_type": "image/jpeg"}


@router.get("/faces")
def robot_faces():
    return {"items": get_service().faces()}


@router.delete("/faces/{name}")
def robot_delete_face(name: str):
    ok = get_service().delete_face(name)
    if not ok:
        raise HTTPException(404, "الوجه مش موجود.")
    return {"ok": True}


@router.post("/analyze")
def robot_analyze(payload: AnalyzePayload = AnalyzePayload()):
    return {"ok": True, "reply": get_service().analyze(payload.question)}


@router.post("/calibrate")
def robot_calibrate():
    """يجرب يمين وشمال عشان يتعلّم حدود دوران الكاميرا ويحفظها."""
    return get_service().calibrate_ptz()


@router.post("/direct")
def robot_direct(payload: DirectPayload):
    """أمر توجيه نصي (زي اللي بيتقال بالصوت): بص يمين / دا وحيد / عايز محمود — للتجربة من الواجهة"""
    svc = get_service()
    if svc.director is None:
        raise HTTPException(409, "المخرّج الصوتي مش جاهز — شغّل الروبوت بالحوار أولًا.")
    r = svc.director.handle(payload.text)
    if not r.handled:
        try:
            from waha_docs import answer as doc_answer, wants_doc

            if wants_doc(payload.text):
                said = doc_answer(payload.text)
                return {"ok": True, "handled": True, "kind": "doc", "command": "سؤال عن ملف",
                        "said": said, "status": svc.status()}
        except Exception:  # noqa: BLE001
            pass
    return {"ok": True, "handled": r.handled, "kind": r.kind, "command": svc.director.last,
            "said": svc.director.last_said, "status": svc.status()}
