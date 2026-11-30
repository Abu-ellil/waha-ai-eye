"""واجهة الإعدادات الموحّدة لـ WAHA AI EYE.

كل حاجة في صفحة الإعدادات بتمر من هنا:
- قراءة/كتابة ``.env`` (الأسرار ما بترجعش أبدًا — بس طوله وآخر 4 حروف).
- اختبار الاتصال بالمزوّدين (LM Studio، Ollama، Cloud، Hermes، ElevenLabs، الكاميرا، المايك...).
- إدارة النماذج: عرض/تحميل/تفريغ نماذج LM Studio و Ollama، أصوات ElevenLabs.
- البيانات: ملخص، مسح، تصدير JSON، نسخ احتياطي/استرجاع، فتح المجلدات.
- النظام: معلومات الجهاز والاعتماديات، اللوج، إعادة تشغيل Core أو التطبيق كله.
"""
from __future__ import annotations

import importlib
import importlib.metadata as _md
import json
import os
import platform
import re
import shlex
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import zipfile
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = Path(os.getenv("WAHA_CONFIG_DIR", str(ROOT))).expanduser()
ENV_PATH = CONFIG_DIR / ".env"
DATA_DIR = Path(os.getenv("WAHA_DATA_DIR", str(ROOT / "data"))).expanduser()
DB_PATH = DATA_DIR / "waha.db"
ROBOT_DIR = DATA_DIR / "robot"
FACES_DIR = ROBOT_DIR / "known_faces"
GREET_DIR = ROBOT_DIR / "greetings"
SNAP_DIR = ROBOT_DIR / "snapshots"
BACKUPS_DIR = DATA_DIR / "backups"
LOG_PATH = DATA_DIR / "launcher.log"
MEMORY_PATH = ROOT / "backend" / "robot" / "chat_memory.json"
LAUNCHER = ROOT / "scripts" / "launch.py"
RESTART_HELPER = ROOT / "scripts" / "restart_core.py"
STARTED_AT = time.time()

router = APIRouter(prefix="/api", tags=["settings"])

DEFAULT_SYSTEM_PROMPT = ("أنت WAHA AI EYE، مساعد عربي دقيق. لا تدّع أنك شاهدت الكاميرا إلا إذا أرسلت لك صورة "
                         "أو نتيجة تحليل فعلية. وضّح درجة عدم اليقين.")
RESTART_LEVEL = {"none": 0, "robot": 1, "core": 2, "app": 3}
RESTART_LABEL = {"none": "", "robot": "إعادة تشغيل الروبوت", "core": "إعادة تشغيل Core", "app": "إعادة تشغيل كاملة"}
_pending_restart: set[str] = set()   # المفاتيح اللي اتغيرت في الجلسة دي ومحتاجة إعادة تشغيل

# مزوّدو السحابة المتوافقون مع OpenAI Chat Completions — اختيار مزوّد بيملّي العنوان والموديل
CLOUD_PRESETS: dict[str, dict[str, str]] = {
    "custom":     {"base": "", "model": "", "label": "مخصص (رابط يدوي)"},
    "openai":     {"base": "https://api.openai.com/v1", "model": "gpt-4o-mini", "label": "OpenAI"},
    "gemini":     {"base": "https://generativelanguage.googleapis.com/v1beta/openai", "model": "gemini-2.5-flash", "label": "Google Gemini"},
    "groq":       {"base": "https://api.groq.com/openai/v1", "model": "llama-3.3-70b-versatile", "label": "Groq"},
    "openrouter": {"base": "https://openrouter.ai/api/v1", "model": "google/gemini-2.0-flash-001", "label": "OpenRouter"},
    "deepseek":   {"base": "https://api.deepseek.com/v1", "model": "deepseek-chat", "label": "DeepSeek"},
    "mistral":    {"base": "https://api.mistral.ai/v1", "model": "mistral-small-latest", "label": "Mistral"},
}


def cloud_config() -> dict[str, str]:
    """العنوان/الموديل/المفتاح الفعليين للسحابة. المفتاح ما بيتعرضش في أي رد API."""
    preset = (os.getenv("CLOUD_PROVIDER", "custom") or "custom").strip().lower()
    conf = CLOUD_PRESETS.get(preset, CLOUD_PRESETS["custom"])
    base = (os.getenv("CLOUD_BASE_URL", "") or conf["base"]).rstrip("/")
    model = (os.getenv("CLOUD_MODEL", "") or conf["model"]).strip()
    key = (os.getenv("CLOUD_API_KEY", "") or "").strip()
    if preset == "gemini" and not key:
        key = (os.getenv("GEMINI_API_KEY", "") or "").strip()
    return {"provider": preset, "base": base, "model": model, "key": key, "label": conf["label"]}


# ============================================================================ مخطط الإعدادات
def _f(key: str, label: str, type: str = "str", default: str = "", help: str = "", options: list[str] | None = None,
       labels: dict[str, str] | None = None, restart: str = "none", group: str = "", min=None, max=None,
       secret: bool = False, placeholder: str = "", unit: str = "", step: str | None = None) -> dict:
    return dict(key=key, label=label, type=type, default=str(default), help=help, options=options or [],
                labels=labels or {}, restart=restart, group=group, min=min, max=max, secret=secret,
                placeholder=placeholder, unit=unit, step=step)


SECTIONS: list[dict] = [
    dict(id="general", title="عام", icon="settings", fields=[
        _f("AI_PROVIDER", "محرك المحادثة", "select", "hybrid", "hybrid: المحلي الأول ولو فشل → السحابي · local: المزوّد المحلي بس (LM Studio/Ollama/llama.cpp) · cloud: السحابي بس",
           ["hybrid", "local", "cloud"], {"hybrid": "Hybrid (محلي ← سحابي)", "local": "محلي فقط", "cloud": "سحابي فقط"}, group="المحادثة"),
        _f("CLOUD_PROVIDER", "مزوّد السحابة", "select", "custom", "بيملّي CLOUD_BASE_URL و CLOUD_MODEL تلقائيًا — تقدر تعدّلهم بعدين في «المزوّدون والمفاتيح»",
           list(CLOUD_PRESETS), {k: v["label"] for k, v in CLOUD_PRESETS.items()}, group="المحادثة"),
        _f("WAHA_SYSTEM_PROMPT", "شخصية المساعد (System Prompt)", "text", DEFAULT_SYSTEM_PROMPT,
           "التعليمات الأساسية اللي بيتشاور عليها النموذج في كل رد", group="المحادثة"),
        _f("HERMES_ENABLED", "تفعيل جسر Hermes Agent", "bool", "true", "المحادثة عبر Hermes API (محرك «Hermes Agent» في تبويب المحادثة)", group="المحادثة"),
        _f("ROBOT_OWNER", "اسم صاحب المعمل", "str", "محمود", "اللي بيرجعله الروبوت لو الضيف طلبه، وبالاسم ده بيتسجّل لما تقول «دا انا»", restart="core", group="الروبوت"),
        _f("WAHA_ACK", "الرد الفوري بعد «بر»", "str", "أمرك، اتكلم", "بيتقال فورًا بدل السكوت لحد ما الدماغ يفكر", restart="core", group="الروبوت"),
        _f("WAHA_BYE", "جملة إنهاء الحوار", "str", "أنا هنا لو احتجتني", "لما الروبوت ينهي الكلام مع حد", restart="core", group="الروبوت"),
        _f("WAHA_OFFLINE", "وضع أوفلاين", "bool", "false", "من غير إنترنت: Piper بس للنطق (مفيش Edge/ElevenLabs)", restart="core", group="التشغيل"),
        _f("WAHA_DATA_DIR", "مجلد البيانات", "path", "", "قاعدة البيانات + الوجوه + التحيات. فاضي = data/ جوه المشروع. انقل البيانات القديمة بإيدك لو غيّرته", restart="app", group="التشغيل", placeholder="data/"),
    ]),
    dict(id="models", title="النماذج", icon="cpu", fields=[
        _f("LOCAL_PROVIDER", "مزوّد المحادثة المحلي", "select", "lmstudio", "LM Studio أو Ollama أو llama.cpp مباشر (llama-server)",
           ["lmstudio", "ollama", "llamacpp"], {"lmstudio": "LM Studio", "ollama": "Ollama", "llamacpp": "llama.cpp (مباشر)"}, group="المحادثة"),
        _f("LOCAL_MODEL", "نموذج المحادثة المحلي", "str", "", "اسم الموديل زي ما بيظهر في LM Studio/Ollama — فاضي = الموديل النشط حالًا", group="المحادثة", placeholder="qwen2.5-0.5b-instruct"),
        _f("CLOUD_MODEL", "نموذج السحابي (Fallback)", "str", "gpt-4o-mini", "أي نموذج متوافق مع OpenAI API على CLOUD_BASE_URL", group="المحادثة", placeholder="gpt-4o-mini"),
        _f("HERMES_MODEL", "نموذج Hermes Agent", "str", "hermes-agent", "اسم الموديل في Hermes API Server", group="المحادثة", placeholder="hermes-agent"),
        _f("VISION_PROVIDER", "مزوّد الرؤية", "select", "lmstudio", "بيتحقق بس للتوضيح — الرؤية بتستخدم VISION_BASE_URL", ["lmstudio", "ollama", "cloud"],
           {"lmstudio": "LM Studio", "ollama": "Ollama", "cloud": "OpenAI-compatible"}, group="الرؤية"),
        _f("VISION_MODEL", "نموذج الرؤية (VL)", "str", "", "لازم يكون نموذج Vision. فاضي = نفس LOCAL_MODEL", group="الرؤية", placeholder="qwen2-vl-7b-instruct"),
        _f("ROBOT_LLM", "دماغ الروبوت (حوار LLM)", "bool", "true", "لو طفيته الروبوت يبص ويسجّل وينادي بس من غير ما يتكلم بالدماغ", restart="core", group="الروبوت"),
        _f("WAHA_LLM", "نموذج دماغ الروبوت", "str", "auto", "auto = يختار أصغر موديل متحمّل، أو اكتب اسم موديل بعينه", restart="core", group="الروبوت", placeholder="auto"),
        _f("WAHA_WHISPER", "نموذج الاستماع (Whisper)", "combo", "small", "small سريع (~1-2 ث) · turbo أدق (~8-15 ث) — أول استخدام بينزّل من HuggingFace", ["tiny", "base", "small", "medium", "large-v3", "turbo", "distil-large-v3"], restart="core", group="الاستماع"),
        _f("WAHA_WHISPER_CACHE", "مجلد نماذج Whisper المحمولة", "path", "", "لو فاضي هيستخدم كاش HuggingFace المعتاد", restart="core", group="الاستماع"),
        _f("LLAMACPP_MODEL", "llama.cpp — نموذج GGUF", "str", "", "مسار ملف .gguf الكامل (أو اختار «استخدم» من جدول llama.cpp تحت). بيتشغّل بس لما تدير السيرفر أو تفعّل التشغيل التلقائي", group="llama.cpp", placeholder="D:\\AI-Models\\Models\\...\\model.gguf"),
        _f("LLAMACPP_CTX", "llama.cpp — طول السياق", "int", "8192", "", min=256, max=200000, step="256", unit="tokens", group="llama.cpp"),
        _f("LLAMACPP_NGL", "llama.cpp — طبقات GPU (n-gpu-layers)", "int", "-1", "-1 = الكل (Vulkan على كارت الشاشة) · 0 = CPU بس", min=-1, max=999, group="llama.cpp"),
        _f("LLAMACPP_THREADS", "llama.cpp — خيوط CPU", "int", "0", "0 = تلقائي (عدد أنوية الأداء)", min=0, max=64, group="llama.cpp"),
        _f("LLAMACPP_EXTRA", "llama.cpp — أوامر إضافية", "str", "--jinja", "بتتضاف لسطر تشغيل llama-server — مثال: --flash-attn on --mlock", group="llama.cpp", placeholder="--jinja"),
        _f("WAHA_ELEVEN_MODEL", "نموذج ElevenLabs", "combo", "eleven_v3", "eleven_flash_v2_5 أسرع، eleven_v3 أدق وأكثر تعبيريًا", ["eleven_v3", "eleven_flash_v2_5", "eleven_turbo_v2_5", "eleven_multilingual_v2"], restart="core", group="النطق"),
        _f("WAHA_ELEVEN_VOICE", "صوت ElevenLabs (Voice ID)", "str", "pNInz6obpgDQGcFmaJgB", "اختر من قائمة الأصوات تحت (محتاج مفتاح)", restart="core", group="النطق", placeholder="pNInz6obpgDQGcFmaJgB"),
        _f("GREET_VOICE", "صوت Edge-TTS", "combo", "ar-EG-ShakirNeural", "صوت التحية والكلام عبر edge-tts (مجاني)", ["ar-EG-ShakirNeural", "ar-EG-HodaNeural", "ar-SA-HamedNeural", "ar-SA-ZariyahNeural", "en-US-RyanNeural", "en-US-AvaNeural"], restart="core", group="النطق"),
    ]),
    dict(id="providers", title="المزوّدون والمفاتيح", icon="key", fields=[
        _f("LMSTUDIO_BASE_URL", "LM Studio — عنوان الخادم", "url", "http://127.0.0.1:1234/v1", "OpenAI-compatible endpoint بتاع LM Studio", group="LM Studio", placeholder="http://127.0.0.1:1234/v1"),
        _f("LOCAL_API_KEY", "LM Studio — مفتاح", "password", "", "اختياري (لو السيرفر طالب مفتاح)", secret=True, group="LM Studio"),
        _f("WAHA_LLM_URL", "LM Studio — عنوان دماغ الروبوت", "url", "http://127.0.0.1:1234/v1", "نفس الخادم عادة — منفصل عشان تقدر توجّه الروبوت لسيرفر تاني", restart="core", group="LM Studio", placeholder="http://127.0.0.1:1234/v1"),
        _f("WAHA_LMS_CLI", "LM Studio — مسار lms.exe", "path", "", "الـ CLI بتاع تحميل/تفريغ الموديلات. فاضي = ~/.lmstudio/bin/lms.exe", restart="core", group="LM Studio", placeholder="%USERPROFILE%\\.lmstudio\\bin\\lms.exe"),
        _f("OLLAMA_BASE_URL", "Ollama — عنوان الخادم", "url", "http://127.0.0.1:11434", "", group="Ollama", placeholder="http://127.0.0.1:11434"),
        _f("LLAMACPP_BASE_URL", "llama.cpp — عنوان الخادم", "url", "http://127.0.0.1:8080/v1", "OpenAI-compatible endpoint بتاع llama-server (بورت LLAMACPP_PORT)", group="llama.cpp", placeholder="http://127.0.0.1:8080/v1"),
        _f("LLAMACPP_API_KEY", "llama.cpp — مفتاح (--api-key)", "password", "", "اختياري — لو السيرفر شغال بـ --api-key اكتبه هنا عشان المحادثة تشتغل", secret=True, group="llama.cpp"),
        _f("LLAMACPP_BIN", "llama.cpp — مسار llama-server.exe", "path", "", "فاضي = ندوّر تلقائي (D:\\llama-prism-b12232-vulkan ← D:\\llama.cpp ← أداة Hermes ← PATH). نزّله بـ winget install ggml.llamacpp", group="llama.cpp", placeholder="D:\\llama-prism-b12232-vulkan\\llama-server.exe"),
        _f("LLAMACPP_PORT", "llama.cpp — بورت السيرفر", "int", "8080", "", min=1024, max=65535, unit="port", group="llama.cpp"),
        _f("LLAMACPP_MODELS_DIR", "llama.cpp — مجلد موديلات GGUF", "path", "D:\\AI-Models\\Models", "بيتمسح recursively عشان جدول الموديلات. لو مش موجود بنجرب مجلد LM Studio", group="llama.cpp"),
        _f("LLAMACPP_AUTOSTART", "llama.cpp — تشغيل تلقائي مع المشغّل", "bool", "false", "يشغّل llama-server بـ LLAMACPP_MODEL في نافذة «WAHA llama.cpp» مع كل تشغيل للمشغّل", restart="app", group="llama.cpp"),
        _f("CLOUD_BASE_URL", "السحابي — عنوان الخادم", "url", "https://api.openai.com/v1", "أي خدمة متوافقة مع OpenAI API (OpenAI، Groq، OpenRouter، Z.AI ...)", group="السحابي", placeholder="https://api.openai.com/v1"),
        _f("CLOUD_API_KEY", "السحابي — مفتاح API", "password", "", "مفتاح عام لأي مزوّد متوافق مع OpenAI", secret=True, group="السحابي", placeholder="sk-..."),
        _f("GEMINI_API_KEY", "Gemini — مفتاح API", "password", "", "لو اخترت Google Gemini كمزوّد سحابي — يُستخدم بدل CLOUD_API_KEY", secret=True, group="السحابي", placeholder="AIza..."),
        _f("VISION_BASE_URL", "الرؤية — عنوان الخادم", "url", "", "فاضي = نفس LM Studio", group="الرؤية", placeholder="http://127.0.0.1:1234/v1"),
        _f("VISION_API_KEY", "الرؤية — مفتاح", "password", "", "", secret=True, group="الرؤية"),
        _f("HERMES_BASE_URL", "Hermes — عنوان API Server", "url", "http://127.0.0.1:8642", "", group="Hermes Agent", placeholder="http://127.0.0.1:8642"),
        _f("HERMES_API_KEY", "Hermes — مفتاح", "password", "", "", secret=True, group="Hermes Agent"),
        _f("ELEVENLABS_KEY", "ElevenLabs — مفتاح API", "password", "", "لو فارغ هيقرأ ELEVENLABS_API_KEY من هنا أو من بروفايل Hermes (el-waha)", restart="core", secret=True, group="ElevenLabs", placeholder="sk_..."),
        _f("ELEVENLABS_API_KEY", "ElevenLabs — مفتاح (اسم بديل)", "password", "", "نفس المفتاح — مفيد لو .env بتاعك بيستخدم الاسم ده", restart="core", secret=True, group="ElevenLabs", placeholder="sk_..."),
    ]),
    dict(id="servers", title="الخوادم والشبكة", icon="server", fields=[
        _f("WAHA_PORT", "بورت الـ Core", "int", "8765", "بيتقرا من المشغّل عند التشغيل. الواجهة بتتظبط لوحدها", restart="app", min=1024, max=65535, group="WAHA Core", unit="port"),
        _f("WAHA_BIND_IP", "عنوان ربط الـ Core", "str", "127.0.0.1", "0.0.0.0 = يقبل اتصالات من الشبكة (موبايل/لابتوب). خد بالك: مفيش مصادقة", restart="app", group="WAHA Core", placeholder="127.0.0.1"),
        _f("EZVIZ_IP", "عنوان كاميرا EZVIZ", "str", "192.168.1.7", "IP محلي للكاميرا على نفس الشبكة", restart="core", group="كاميرا EZVIZ", placeholder="192.168.1.7"),
        _f("EZVIZ_RTSP_PORT", "بورت RTSP", "int", "554", "", restart="core", min=1, max=65535, group="كاميرا EZVIZ", unit="port"),
        _f("EZVIZ_CMD_PORT", "بورت أوامر PTZ (HCNetSDK)", "int", "8000", "", restart="core", min=1, max=65535, group="كاميرا EZVIZ", unit="port"),
        _f("CAMERA_OPEN_TIMEOUT_MS", "مهلة فتح البث", "int", "8000", "أقصى انتظار لفتح RTSP قبل ما نعتبره فاشل", restart="core", min=500, max=60000, group="بث الكاميرا", unit="ms"),
        _f("CAMERA_READ_TIMEOUT_MS", "مهلة قراءة إطار", "int", "5000", "", restart="core", min=500, max=60000, group="بث الكاميرا", unit="ms"),
        _f("CAMERA_JPEG_QUALITY", "جودة JPEG للبث", "int", "82", "جودة الصورة اللي بتوصل للواجهة والرؤية", restart="core", min=30, max=100, group="بث الكاميرا", unit="%"),
        _f("CAMERA_BUFFER_SIZE", "مخزن إطارات RTSP", "int", "1", "1 = أقل تأخير؛ أعلى قيمة = صورة أثبت بس تأخير أكبر في التتبع", restart="core", min=1, max=64, group="بث الكاميرا"),
    ]),
    dict(id="camera", title="الكاميرا", icon="camera", fields=[
        _f("EZVIZ_USER", "اسم مستخدم الكاميرا", "str", "admin", "", restart="core", group="بيانات الدخول"),
        _f("EZVIZ_CODE", "Verification Code", "password", "", "الكود المطبوع على ملصق الكاميرا (6 حروف)", restart="core", secret=True, group="بيانات الدخول"),
        _f("EZVIZ_SERIAL", "السريال (PTZ)", "str", "", "رقم سريال الكاميرا — بيستخدم في تحريك الكاميرا. فاضي = من .env أو الكود", restart="core", group="بيانات الدخول"),
        _f("EZVIZ_STREAM", "جودة البث", "select", "main", "main: أعلى جودة وأبطأ · sub: أخف وأسرع (أنسب للاختبار)", ["main", "sub"], {"main": "Main (عالية)", "sub": "Sub (خفيفة)"}, restart="core", group="البث"),
        _f("WAHA_ROBOT_RTSP", "رابط RTSP كامل (يتجاوز IP/الكود)", "password", "", "لو حطيت رابط كامل بيتستخدم بدل تركيب IP + كود. فيه بيانات سرية فمتكتبهوش في صور", restart="core", secret=True, group="البث", placeholder="rtsp://user:code@ip:554/h264/ch1/main/av_stream"),
        _f("PTZ_INVERT_X", "عكس التحريك يمين/شمال", "bool", "false", "لو «بص يمين» بتحرّك الكاميرا شمال", restart="core", group="PTZ"),
        _f("PTZ_INVERT_Y", "عكس التحريك فوق/تحت", "bool", "false", "", restart="core", group="PTZ"),
        _f("HCNETSDK_DIR", "مجلد HCNetSDK", "path", "", "بتاع EZVIZ Local SDK (الـ DLL بتاع PTZ والصوت). فاضي = C:\\Program Files (x86)\\...", restart="core", group="PTZ"),
    ]),
    dict(id="robot", title="الروبوت", icon="bot", fields=[
        _f("ROBOT_WAKE", "كلمة النداء «بر»", "bool", "true", "الاستماع الدائم لكلمة النداء", restart="core", group="التشغيل"),
        _f("ROBOT_WAKE_WORDS", "كلمات النداء", "str", "بر,بار,برر,برو,بره,bar,barr,bare", "افصل بين الكلمات بفاصلة", restart="core", group="التشغيل"),
        _f("ROBOT_PTZ", "تتبع الوجوه بالكاميرا (PTZ)", "bool", "true", "تحريك الكاميرا تلقائيًا ناحية الوجه", restart="core", group="التشغيل"),
        _f("ROBOT_SOUND_SCAN", "البحث عن الصوت (سماعة الكاميرا)", "bool", "true", "", restart="core", group="التشغيل"),
        _f("ROBOT_FPS", "معدل معالجة الفريمات", "float", "12", "أعلى = استجابة أسرع وحمولة أعلى على المعالج", restart="core", min=2, max=60, step="1", unit="fps", group="الأداء"),
        _f("ROBOT_LOOK_STEP", "مدة حركة «بص يمين/شمال»", "float", "0.9", "", restart="core", min=0.1, max=10, step="0.1", unit="ث", group="التوجيه بالصوت"),
        _f("ROBOT_LOOK_TILT", "مدة حركة «بص فوق/تحت»", "float", "0.6", "", restart="core", min=0.1, max=10, step="0.1", unit="ث", group="التوجيه بالصوت"),
        _f("ROBOT_TURN_180_S", "مدة لفّة 180° («وراك» / «قدامك»)", "float", "6.0", "زوّدها لو الكاميرا مابلفّتش دورة كاملة، ونقّصها لو بيزوّد", restart="core", min=1, max=20, step="0.5", unit="ث", group="التوجيه بالصوت"),
        _f("ROBOT_SPIN_STEP_S", "خطوة لفّة 360° («دور عليا»)", "float", "1.5", "طول كل نبضة دوران قبل فحص الوجوه", restart="core", min=0.3, max=8, step="0.1", unit="ث", group="التوجيه بالصوت"),
        _f("ROBOT_SPIN_SETTLE_S", "انتظار ثبات البث بعد كل خطوة", "float", "1.2", "لازم يتساوى تقريبًا مع تأخير RTSP عشان ما يعتبرش كادر قديم", restart="core", min=0, max=5, step="0.1", unit="ث", group="التوجيه بالصوت"),
        _f("ROBOT_SPIN_MAX_S", "حد أقصى لبحث 360°", "float", "30", "بيقف بعده لو مفيش وجه", restart="core", min=5, max=120, step="1", unit="ث", group="التوجيه بالصوت"),
        _f("ROBOT_VOICE_SPIN", "اللفّ لما أسمع كلام", "bool", "true", "أي كلام ومفيش وجه قدّام → يلف 360° لحد ما يلاقي المتكلّم", restart="core", group="التوجيه بالصوت"),
        _f("ROBOT_SPIN_STALL_DELTA", "حساسية اكتشاف حد المحرك", "float", "3.0", "لو فرق الصورة بعد الحركة أقل من القيمة دي → الكاميرا وصلت للحد وهيعكس. زوّدها لو الكاميرا بتلف فعليًا بس بيعتبرها وصلت للحد", restart="core", min=0.2, max=10, step="0.1", group="التوجيه بالصوت"),
        _f("ROBOT_SPIN_STALL_HITS", "محاولات قبل عكس الاتجاه", "int", "2", "بيمنع عكس الاتجاه بسبب كادر راكد أو إضاءة ثابتة", restart="core", min=1, max=6, group="التوجيه بالصوت"),
        _f("ROBOT_SPIN_STALL_PX", "أقل إزاحة صورة تثبت الحركة", "float", "1.0", "مقارنة الصورة بعد الحركة (phase correlation) — قلّلها لو الكاميرا بتحرك شوية ومابيتكشفش", restart="core", min=0.2, max=10, step="0.1", group="التوجيه بالصوت"),
        _f("ROBOT_LOOK_HOLD", "ثبات بعد أمر النظر", "float", "8", "قد إيه يفضل ثابت قبل ما يرجع يتتبع الوجوه", restart="core", min=1, max=120, step="1", unit="ث", group="التوجيه بالصوت"),
        _f("ROBOT_FAST_REGISTER", "بصمات التسجيل السريع", "int", "4", "عدد البصمات اللي بتتاخد لما تقول «دا فلان»", restart="core", min=1, max=20, group="التوجيه بالصوت"),
        _f("ROBOT_SIDE_VIEW", "منظور «اليمين/الشمال»", "select", "image", "image = زي ما يظهر في الكادر · user = زي ما بيشوفه اللي بيتكلم", ["image", "user"],
           {"image": "الكادر (image)", "user": "المتكلم (user)"}, restart="core", group="التوجيه بالصوت"),
        _f("TALK_LISTEN", "أقصى مدة استماع للجملة", "float", "6.0", "بيقطع على السكوت قبول كده", restart="core", min=1, max=30, step="0.5", unit="ث", group="الحوار"),
        _f("TALK_TURNS", "أقصى عدد ردود في الحوار", "int", "8", "", restart="core", min=1, max=50, group="الحوار"),
        _f("TALK_ATTEND", "الانتباه بعد الحوار", "float", "45", "يفضل صاحي كام ثانية بعد الحوار، لو الشخص كلمه تاني يكمّل", restart="core", min=5, max=600, step="5", unit="ث", group="الحوار"),
        _f("TALK_COOLDOWN", "فترة الهدوء قبل حوار جديد", "float", "60", "ثواني قبل ما يفتح حوار تاني مع نفس الشخص", restart="core", min=0, max=3600, step="5", unit="ث", group="الحوار"),
        _f("SILENCE_S", "مدة السكوت اللي بتقطع الاستماع", "float", "1.3", "", restart="core", min=0.3, max=5, step="0.1", unit="ث", group="الحوار"),
        _f("ASK_LISTEN", "مدة الاستماع للإجابة (اسأل الضيف)", "float", "4.0", "", restart="core", min=1, max=20, step="0.5", unit="ث", group="التعرف"),
        _f("ASK_COOLDOWN", "فترة الانتظار قبل سؤال نفس الوش تاني", "float", "300", "", restart="core", min=10, max=86400, step="10", unit="ث", group="التعرف"),
        _f("GREET_COOLDOWN", "فترة الانتظار قبل تحية نفس الشخص تاني", "float", "120", "", restart="core", min=0, max=86400, step="10", unit="ث", group="التحية"),
        _f("MATCH_THRESHOLD", "حساسية تطابق الوجه", "float", "0.38", "أقل = أصرم (أخطاء أقل بس ممكن ميتعرفش) · أعلى = أسهل", restart="core", min=0.1, max=0.8, step="0.01", group="التعرف (متقدم)"),
        _f("DETECT_SCORE", "حد اكتشاف الوجه", "float", "0.6", "", restart="core", min=0.1, max=1, step="0.05", group="التعرف (متقدم)"),
        _f("GREET_MIN_HITS", "ثبات الوجه قبل التحية", "int", "5", "عدد الفريمات اللازمة قبل ما يعتبر الوجه ثابت", restart="core", min=1, max=60, group="التعرف (متقدم)"),
        _f("REGISTER_COUNT", "بصمات التسجيل اليدوي", "int", "10", "من صفحة «الأشخاص»", restart="core", min=1, max=50, group="التعرف (متقدم)"),
        _f("PTZ_SPEED", "سرعة PTZ", "int", "4", "1-10 (من كاميرا EZVIZ) — أعلى = دوران أسرع", restart="core", min=1, max=10, group="التتبع (متقدم)"),
        _f("PTZ_DEADBAND", "منطقة الثبات PTZ", "float", "0.15", "مسافة من نص الكادر اللي مبيتحركش عندها", restart="core", min=0.02, max=0.5, step="0.01", group="التتبع (متقدم)"),
        _f("PTZ_MIN_MOVE", "أقل مدة حركة", "float", "0.30", "", restart="core", min=0.05, max=3, step="0.05", unit="ث", group="التتبع (متقدم)"),
        _f("PTZ_MAX_MOVE", "أقصى مدة حركة", "float", "1.20", "", restart="core", min=0.1, max=6, step="0.05", unit="ث", group="التتبع (متقدم)"),
        _f("PTZ_GAIN_X", "معامل التكبير الأفقي", "float", "1.75", "", restart="core", min=0.5, max=5, step="0.05", group="التتبع (متقدم)"),
        _f("PTZ_GAIN_Y", "معامل التكبير الرأسي", "float", "1.60", "", restart="core", min=0.5, max=5, step="0.05", group="التتبع (متقدم)"),
        _f("DETECT_WIDTH", "عرض إطار الكشف", "int", "640", "أقل = أسرع وأقل دقة في الوجوه البعيدة", restart="core", min=160, max=1920, step="32", unit="px", group="التتبع (متقدم)"),
        _f("TRACK_SMOOTH", "استجابة تنعيم الوجه", "float", "0.6", "أعلى = الكاميرا تلاحق الحركة أسرع وأقل تنعيم", restart="core", min=0.1, max=1, step="0.05", group="التتبع (متقدم)"),
        _f("FOLLOW_MIN_HITS", "كشفات قبل بدء التتبع", "int", "3", "أقل = أول حركة أسرع بعد ظهور الوجه", restart="core", min=1, max=30, group="التتبع (متقدم)"),
        _f("RECOGNIZE_INTERVAL", "فاصل بصمة التعرف", "float", "0.4", "أكبر = كشف أسرع وتعرف أقل تكرارًا", restart="core", min=0.1, max=5, step="0.1", unit="ث", group="التتبع (متقدم)"),
        _f("PTZ_SETTLE_MIN", "أقل انتظار بعد الحركة", "float", "1.00", "أقل = تصحيح أسرع؛ زوّده لو الكاميرا بتتذبذب", restart="core", min=0, max=10, step="0.05", unit="ث", group="التتبع (متقدم)"),
        _f("PTZ_SETTLE_MAX", "أقصى انتظار بعد الحركة", "float", "2.50", "أقل = رجوع أسرع للتتبع بعد كل حركة", restart="core", min=0, max=10, step="0.05", unit="ث", group="التتبع (متقدم)"),
        _f("PTZ_CMD_GAP", "مهلة بعد نبضة المحرك", "float", "0.40", "أقل = قرار تتبع تالي أسرع", restart="core", min=0, max=5, step="0.05", unit="ث", group="التتبع (متقدم)"),
        _f("PTZ_MIN_CMD_GAP", "فاصل أدنى بين أوامر PTZ", "float", "0.40", "بيمنع رفض الكاميرا لأوامر متقاربة ( login جديد لكل أمر )", restart="core", min=0, max=3, step="0.05", unit="ث", group="التتبع (متقدم)"),
        _f("SCAN_MOVE", "مدة حركة المسح", "float", "1.0", "لما مفيش وجه: بيمسح الكادر", restart="core", min=0.2, max=5, step="0.1", unit="ث", group="التتبع (متقدم)"),
        _f("SCAN_PAUSE", "وقفة المسح", "float", "1.5", "", restart="core", min=0.2, max=10, step="0.1", unit="ث", group="التتبع (متقدم)"),
        _f("SCAN_STEPS_BEFORE_TURN", "خطوات المسح قبل اللف", "int", "4", "", restart="core", min=1, max=20, group="التتبع (متقدم)"),
    ]),
    dict(id="voice", title="الصوت والنطق", icon="mic", fields=[
        _f("ROBOT_SPEAKER", "سماعة الإخراج", "select", "pc", "الافتراضي سماعة الجهاز؛ camera/auto بيجرّبوا سماعة الكاميرا ويرجعوا للجهاز لو فشل البث", ["pc", "camera", "auto"],
           {"pc": "سماعة الجهاز (افتراضي)", "camera": "سماعة الكاميرا", "auto": "تلقائي (كاميرا ← جهاز)"}, restart="core", group="الإخراج"),
        _f("ROBOT_TALK_BACKEND", "طريقة البث لسماعة الكاميرا", "select", "auto", "", ["auto", "rtsp", "hcnetsdk"],
           {"auto": "تلقائي", "rtsp": "RTSP", "hcnetsdk": "HCNetSDK"}, restart="core", group="الإخراج"),
        _f("WAHA_TTS_PROVIDER", "محرك النطق المفضل", "select", "auto", "auto: ElevenLabs ← Edge ← Piper · elevenlabs/edge: سحابي · piper: محلي 100%",
           ["auto", "elevenlabs", "edge", "piper"], {"auto": "تلقائي (سحابي ← محلي)", "elevenlabs": "ElevenLabs (سحابي)", "edge": "Microsoft Edge (سحابي)", "piper": "Piper (محلي)"}, restart="core", group="محركات النطق"),
        _f("TTS_EDGE_WAIT", "انتظار Edge-TTS قبل Piper", "float", "4.0", "لو edge تأخر أكتر من كده بيشغّل Piper بالتوازي", restart="core", min=0, max=30, step="0.5", unit="ث", group="محركات النطق"),
        _f("PIPER_PYTHON", "Python بتاع Piper", "path", "", "بيئة Python اللي فيها piper-tts ( Jarvis AR غالبًا)", restart="core", group="محركات النطق"),
        _f("PIPER_VOICE", "صوت Piper (.onnx)", "path", "", "ملف الصوت الأوفلاين", restart="core", group="محركات النطق"),
        _f("PIPER_SITE", "موقع تنزيل أصوات Piper", "str", "", "اختياري — رابط بديل لتنزيل الأصوات", restart="core", group="محركات النطق"),
        _f("WAHA_PY32", "Python 32-bit (HCNetSDK)", "path", "", "بيئة Python 3.11 32-bit اللي بيشغّل SDK بتاع EZVIZ للصوت", restart="core", group="الكاميرا"),
        _f("FFMPEG_BIN", "ffmpeg", "path", "", "فاضي = من حزمة Hermes المحلية أو PATH", restart="core", group="أدوات"),
    ]),
]
FIELD_INDEX: dict[str, dict] = {f["key"]: {**f, "section": s["id"]} for s in SECTIONS for f in s["fields"]}
SECRET_KEYS = {k for k, f in FIELD_INDEX.items() if f["secret"]} | {"EZVIZ_CODE", "WAHA_ROBOT_RTSP", "CLOUD_API_KEY", "GEMINI_API_KEY", "LOCAL_API_KEY", "VISION_API_KEY", "HERMES_API_KEY", "ELEVENLABS_KEY", "ELEVENLABS_API_KEY"}


# ============================================================================ أدوات .env
_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$")


def _read_env_lines() -> list[str]:
    if not ENV_PATH.exists():
        return []
    return ENV_PATH.read_text(encoding="utf-8").splitlines()


def _quote(v: str) -> str:
    if v == "" or re.search(r"[\s#\"'=$]", v):
        return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return v


def env_upsert(updates: dict[str, str | None]) -> None:
    """كتابة KEY=VALUE في .env مع الحفاظ على الترتيب والتعليقات؛ None = حذف المفتاح."""
    lines = _read_env_lines()
    done: set[str] = set()
    out: list[str] = []
    for line in lines:
        m = _LINE.match(line)
        if m and m.group(1) in updates:
            key = m.group(1)
            if key in done:
                continue
            done.add(key)
            val = updates[key]
            if val is None:
                continue
            out.append(f"{key}={_quote(val)}")
        else:
            out.append(line)
    for key, val in updates.items():
        if key in done or val is None:
            continue
        out.append(f"{key}={_quote(val)}")
    tmp = ENV_PATH.with_suffix(".env.tmp")
    tmp.write_text("\n".join(out) + ("\n" if out else ""), encoding="utf-8")
    os.replace(tmp, ENV_PATH)
    for key, val in updates.items():
        if val is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = val


def _effective(key: str) -> tuple[str, str]:
    """القيمة الفعلية ومصدرها — مع fallback لملف .env بتاع بروفايل Hermes لمفتاح ElevenLabs (زي waha_tts)."""
    v = os.getenv(key, "")
    if v:
        return v, "env"
    if key == "ELEVENLABS_KEY":
        v2 = os.getenv("ELEVENLABS_API_KEY", "")
        if v2:
            return v2, "env"
        p = Path(os.getenv("LOCALAPPDATA", "")) / "hermes" / "profiles" / "el-waha" / ".env"
        if p.is_file():
            m = re.search(r"^ELEVENLABS_API_KEY\s*=\s*(.+)$", p.read_text(encoding="utf-8"), re.M)
            if m:
                return m.group(1).strip().strip("\"'"), "profile"
    return "", ""


def _mask(v: str) -> str:
    v = v.strip()
    return ("••••" + v[-4:]) if len(v) >= 8 else ("••••" if v else "")


def _validate(field: dict, value: Any) -> str:
    key, typ = field["key"], field["type"]
    if value is None:
        return ""
    if isinstance(value, bool):
        value = "true" if value else "false"
    s = str(value).strip()
    if typ == "password" and s == "":
        return ""
    if typ in ("int", "float"):
        if s == "":
            raise HTTPException(422, f"{key}: لازم رقم")
        try:
            n = int(s) if typ == "int" else float(s)
        except ValueError:
            raise HTTPException(422, f"{key}: «{s}» مش رقم صحيح")
        if field.get("min") is not None and n < field["min"]:
            raise HTTPException(422, f"{key}: أقل قيمة {field['min']}")
        if field.get("max") is not None and n > field["max"]:
            raise HTTPException(422, f"{key}: أقصى قيمة {field['max']}")
        return str(n)
    if typ == "bool":
        if s.lower() in ("true", "1", "yes", "on", "نعم"):
            return "true"
        if s.lower() in ("false", "0", "no", "off", "لا", ""):
            return "false"
        raise HTTPException(422, f"{key}: القيمة لازم true أو false")
    if typ == "select" and field["options"] and s not in field["options"]:
        raise HTTPException(422, f"{key}: القيمة لازم تكون واحدة من {', '.join(field['options'])}")
    if typ == "url" and s and not re.match(r"^https?://[^\s]+$", s):
        raise HTTPException(422, f"{key}: العنوان لازم يبدأ بـ http:// أو https://")
    if len(s) > 2000:
        raise HTTPException(422, f"{key}: القيمة أطول من 2000 حرف")
    return s


def _present(field: dict) -> dict:
    raw, source = _effective(field["key"])
    typ = field["type"]
    d = {k: v for k, v in field.items() if k != "secret"}
    d["secret"] = field["secret"]
    if field["secret"]:
        d["value"] = ""
        d["has_value"] = bool(raw.strip())
        d["masked"] = _mask(raw)
        d["source"] = source
        d["length"] = len(raw.strip())
    else:
        d["value"] = raw
        d["source"] = "env" if raw else ""
        d["is_default"] = (raw == "" or raw == field["default"])
    return d


class UpdatePayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    clear: list[str] = Field(default_factory=list)


@router.get("/settings")
def get_settings(request: Request):
    sections = []
    for s in SECTIONS:
        sections.append({**s, "fields": [_present(f) for f in s["fields"]]})
    mtime = datetime.fromtimestamp(ENV_PATH.stat().st_mtime).isoformat(timespec="seconds") if ENV_PATH.exists() else None
    return {
        "env_path": str(ENV_PATH), "env_exists": ENV_PATH.exists(), "env_mtime": mtime,
        "sections": sections,
        "pending_restart": sorted(_pending_restart),
        "pending_restart_level": max((FIELD_INDEX.get(k, {}).get("restart", "none") for k in _pending_restart), key=lambda x: RESTART_LEVEL.get(x, 0), default="none"),
        "runtime": {"pid": os.getpid(), "port": request.url.port or 8765, "python": sys.executable,
                    "uptime_s": round(time.time() - STARTED_AT), "started_at": datetime.fromtimestamp(STARTED_AT).isoformat(timespec="seconds")},
    }


@router.put("/settings")
def put_settings(payload: UpdatePayload):
    updates: dict[str, str | None] = {}
    # 1) التحقق الأول (atomic — مفيش كتابة لو فيه خطأ واحد)
    for key, val in payload.values.items():
        field = FIELD_INDEX.get(key)
        if field is None:
            if key in SECRET_KEYS or not re.match(r"^[A-Z][A-Z0-9_]*$", key):
                raise HTTPException(400, f"مفتاح مش معروف: {key}")
            field = dict(key=key, type="str", secret=False)
        if field["secret"] and (val is None or str(val).strip() == ""):
            continue           # سر فاضي = سيبه زي ما هو (المسح بيتم من clear أو بكتابة قيمة جديدة)
        updates[key] = _validate(field, val)
    for key in payload.clear:
        if key in FIELD_INDEX or key in SECRET_KEYS:
            updates[key] = None
    if not updates:
        return {"ok": True, "written": [], "removed": [], "restart": "none", "pending_restart": sorted(_pending_restart)}
    written = [k for k, v in updates.items() if v is not None]
    removed = [k for k, v in updates.items() if v is None]
    # 2) الكتابة
    try:
        env_upsert(updates)
    except Exception as exc:
        raise HTTPException(500, f"فشل حفظ .env: {exc}")
    # 3) مستوى إعادة التشغيل
    level = "none"
    for k in written + removed:
        lv = FIELD_INDEX.get(k, {}).get("restart", "none")
        if RESTART_LEVEL[lv] > RESTART_LEVEL[level]:
            level = lv
        if lv != "none":
            _pending_restart.add(k)
    return {"ok": True, "written": written, "removed": removed, "restart": level,
            "restart_label": RESTART_LABEL.get(level, ""), "pending_restart": sorted(_pending_restart)}


@router.post("/settings/reset")
def reset_settings(payload: UpdatePayload):
    payload.values = {}
    return put_settings(UpdatePayload(values={}, clear=payload.clear))


@router.get("/settings/env-file")
def get_env_file():
    """محتوى .env مع إخفاء الأسرار — للمحرّر النصي."""
    lines = _read_env_lines()
    masked = []
    for line in lines:
        m = _LINE.match(line)
        if m and m.group(1) in SECRET_KEYS:
            masked.append(f"{m.group(1)}={_mask(m.group(2).strip().strip(chr(34)).strip(chr(39)))}")
        else:
            masked.append(line)
    return {"path": str(ENV_PATH), "content": "\n".join(masked), "secret_keys": sorted(SECRET_KEYS)}


class EnvFilePayload(BaseModel):
    content: str = Field(max_length=200_000)


@router.put("/settings/env-file")
def put_env_file(payload: EnvFilePayload):
    """كتابة .env كامل من المحرّر — أي سطر سر قيمته •••• بيتحتفظ بالقيمة القديمة."""
    old = {}
    for line in _read_env_lines():
        m = _LINE.match(line)
        if m:
            old[m.group(1)] = m.group(2)
    out = []
    for line in payload.content.replace("\r\n", "\n").split("\n"):
        m = _LINE.match(line)
        if m and m.group(1) in SECRET_KEYS and m.group(2).strip().strip("\"'").startswith("••••"):
            line = f"{m.group(1)}={old.get(m.group(1), '')}"
        out.append(line)
    tmp = ENV_PATH.with_suffix(".env.tmp")
    tmp.write_text("\n".join(out).rstrip("\n") + "\n", encoding="utf-8")
    os.replace(tmp, ENV_PATH)
    _pending_restart.add("__envfile__")
    return {"ok": True, "restart": "core", "message": "اتحفظ — أعد تشغيل Core عشان كل القيم تتفعّل."}


# ============================================================================ اختبار الاتصال
class TestPayload(BaseModel):
    target: str = Field(min_length=1, max_length=40)
    value: str | None = Field(default=None, max_length=2000)   # قيمة بديلة للاختبار قبل الحفظ


def _base(key: str, default: str = "") -> str:
    return (os.getenv(key, default) or default).rstrip("/")


def _tcp(ip: str, port: int, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


def _ping(ip: str) -> bool:
    try:
        r = subprocess.run(["ping", "-n", "1", "-w", "1500", ip], capture_output=True, timeout=10)
        return r.returncode == 0
    except Exception:
        return False


def _arp(ip: str) -> bool:
    try:
        out = subprocess.run(["arp", "-a"], capture_output=True, text=True, timeout=10, errors="replace").stdout
        return ip in out and "ff-ff-ff-ff-ff-ff" not in out and ("incomplete" not in out.lower())
    except Exception:
        return False


def _camera_ip() -> str:
    url = os.getenv("WAHA_ROBOT_RTSP", "")
    m = re.search(r"@([\d.]+):(\d+)", url)
    if m:
        return m.group(1)
    return os.getenv("EZVIZ_IP", "192.168.1.7")


def _test_camera(payload_value: str | None = None) -> dict:
    ip = (payload_value or "").strip() or _camera_ip()
    t0 = time.time()
    ping = _ping(ip)
    arp = _arp(ip)
    rtsp_port = int(os.getenv("EZVIZ_RTSP_PORT", "554") or 554)
    tcp = _tcp(ip, rtsp_port, 2.0)
    res = {"ip": ip, "ping": ping, "arp": arp, "tcp": tcp, "latency_ms": round((time.time() - t0) * 1000)}
    if not arp and not ping:
        return {**res, "ok": False, "message": f"الكاميرا {ip} مش على الشبكة خالص (مفيش ARP ولا ping) — راجع الكهرباء/Wi-Fi، أو VPN بـ TUN (Karing) بيبلع حركة الـ LAN."}
    if not tcp:
        return {**res, "ok": False, "message": f"الكاميرا {ip} على الشبكة بس بورت RTSP {rtsp_port} مش مفتوح."}
    # تجربة قراءة إطار فعلي
    try:
        import cv2  # noqa: F401
        cap = cv2.VideoCapture(payload_value or os.getenv("WAHA_ROBOT_RTSP", "") or f"rtsp://{os.getenv('EZVIZ_USER', 'admin')}:{os.getenv('EZVIZ_CODE', '')}@{ip}:{rtsp_port}/h264/ch1/{os.getenv('EZVIZ_STREAM', 'main')}/av_stream", cv2.CAP_FFMPEG)
        try:
            cap.set(cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 6000)
            cap.set(cv2.CAP_PROP_READ_TIMEOUT_MSEC, 4000)
        except Exception:
            pass
        ok, frame = cap.read()
        cap.release()
        if ok and frame is not None:
            return {**res, "ok": True, "message": f"البث شغال: {frame.shape[1]}×{frame.shape[0]} بكسل.", "latency_ms": round((time.time() - t0) * 1000)}
        return {**res, "ok": False, "message": "البورت مفتوح بس مفيش إطار — كود التحقق غلط أو البث مش شغال (شوف Karing bypass)."}
    except Exception as exc:
        return {**res, "ok": False, "message": f"OpenCV مش متاح: {exc}"}


def _test_llm(base: str, key: str, model: str, label: str) -> dict:
    t0 = time.time()
    headers = {"Authorization": "Bearer " + key} if key else {}
    try:
        r = requests.get(base + "/models", headers=headers, timeout=6)
        if r.status_code in (401, 403):
            return {"ok": False, "message": f"{label}: المفتاح مرفوض (HTTP {r.status_code})."}
        if not r.ok:
            return {"ok": False, "message": f"{label}: HTTP {r.status_code}."}
        ids = [m.get("id") for m in r.json().get("data", [])]
        loaded = _loaded_models(base)
        return {"ok": True, "message": f"{label}: السيرفر بيستجيب — {len(ids)} موديل معروض، المحمّل: {', '.join(loaded) or '—'}",
                "latency_ms": round((time.time() - t0) * 1000), "models": ids, "loaded": loaded}
    except Exception as exc:
        return {"ok": False, "message": f"{label}: السيرفر مش شغال ({type(exc).__name__}). شغّله الأول.", "latency_ms": round((time.time() - t0) * 1000)}


def _root(base: str) -> str:
    return re.sub(r"/v1$", "", base.rstrip("/"))


# ---------------------------------------------------------------- llama.cpp (سيرفر مباشر)
LLAMACPP_CANDIDATES = [r"D:\llama-prism-b12232-vulkan", r"D:\llama.cpp", r"D:\llama-stuff\llama-vulkan", r"D:\llama-stuff\llama-cuda"]
CREATE_NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
CREATE_BREAKAWAY_FROM_JOB = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)


def _llamacpp_bin() -> Path | None:
    """مسار llama-server.exe: من LLAMACPP_BIN أو أدوّر في الأماكن المعروفة (Vulkan الأول على أجهزة من غير NVIDIA)."""
    p = os.getenv("LLAMACPP_BIN", "").strip()
    if p:
        p = Path(p)
        if p.is_dir():
            p = p / "llama-server.exe"
        return p if p.exists() else None
    cands = list(LLAMACPP_CANDIDATES)
    if shutil.which("nvidia-smi"):
        cands = [r"D:\llama-stuff\llama-cuda"] + [c for c in cands if "cuda" not in c]
    for c in cands:
        if (Path(c) / "llama-server.exe").exists():
            return Path(c) / "llama-server.exe"
    try:
        for cand in sorted(Path(os.environ.get("LOCALAPPDATA", "")).glob("hermes/tools/llamacpp-*"), reverse=True):
            if (cand / "llama-server.exe").exists():
                return cand / "llama-server.exe"
    except Exception:
        pass
    w = shutil.which("llama-server")
    return Path(w) if w else None


def _dv(key: str) -> str:
    """القيمة من البيئة أو الافتراضي المعلن في المخطط (عشان المكان واحد)."""
    v = os.getenv(key, "").strip()
    return v if v else str(FIELD_INDEX.get(key, {}).get("default", ""))


def _llamacpp_version() -> str:
    b = _llamacpp_bin()
    if not b:
        return ""
    try:
        r = subprocess.run([str(b), "--version"], capture_output=True, text=True, timeout=8, errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = (r.stdout or "") + (r.stderr or "")
        m = re.search(r"build\s+(\d+)", out)
        return f"b{m.group(1)}" if m else out.strip().splitlines()[0][:40] if out.strip() else ""
    except Exception:
        return ""


def _llamacpp_port() -> int:
    try:
        return int(_dv("LLAMACPP_PORT") or 8080)
    except ValueError:
        return 8080


def _llamacpp_base() -> str:
    return (_dv("LLAMACPP_BASE_URL") or f"http://127.0.0.1:{_llamacpp_port()}/v1").rstrip("/")


def _llamacpp_models_dir() -> Path | None:
    d = _dv("LLAMACPP_MODELS_DIR")
    cands = [Path(d)] if d else []
    cands += [Path.home() / ".lmstudio" / "models"]
    for c in cands:
        if c.is_dir() and any(c.rglob("*.gguf")):
            return c
    return None


def _llamacpp_models() -> list[dict]:
    """كل ملفات GGUF (recursive) — بنميّز mmproj/mtp عن الموديلات الكاملة."""
    root = _llamacpp_models_dir()
    if root is None:
        return []
    rows = []
    for f in sorted(root.rglob("*.gguf"), key=lambda p: str(p).lower()):
        if len(rows) >= 400:
            break
        try:
            size = f.stat().st_size
        except OSError:
            continue
        name = f.name.lower()
        kind = "mmproj" if name.startswith(("mmproj", "mmproj-")) else "draft" if name.startswith(("mtp-", "draft")) else "model"
        rows.append({"id": f.relative_to(root).as_posix(), "path": str(f), "size_gb": round(size / 1e9, 1),
                     "kind": kind, "source": "lmstudio" if ".lmstudio" in str(root) else "dir"})
    return rows


def _llamacpp_pid(port: int | None = None) -> int | None:
    """PID بتاع llama-server.exe السامع على البورت (أو None) — مبيلمسش أي عملية تانية."""
    port = port or _llamacpp_port()
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, timeout=8, errors="replace",
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except Exception:
        return None
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0].upper() == "TCP" and parts[3].upper() == "LISTENING" and parts[1].endswith(f":{port}"):
            pid = int(parts[4])
            try:
                t = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"], capture_output=True, text=True, timeout=8, errors="replace",
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.lower()
            except Exception:
                return None
            return pid if "llama-server" in t or "llama-server" in t.replace('"', "") else None
    return None


def _llamacpp_status() -> dict:
    b = _llamacpp_bin()
    st = {"bin": str(b) if b else "", "bin_ok": b is not None, "version": _llamacpp_version() if b else "",
          "port": _llamacpp_port(), "base_url": _llamacpp_base(), "pid": _llamacpp_pid(),
          "running": False, "model": "", "models": _llamacpp_models(),
          "configured_model": os.getenv("LLAMACPP_MODEL", ""), "autostart": os.getenv("LLAMACPP_AUTOSTART", "false").lower() == "true"}
    try:
        headers = {"Authorization": "Bearer " + os.getenv("LLAMACPP_API_KEY", "").strip()} if os.getenv("LLAMACPP_API_KEY", "").strip() else {}
        r = requests.get(_root(_llamacpp_base()) + "/v1/models", headers=headers, timeout=2)
        if r.ok:
            data = r.json().get("data") or []
            st["running"] = True
            st["model"] = data[0].get("id") if data else ""
    except Exception:
        pass
    return st


def _llamacpp_stop() -> dict:
    t0 = time.time()
    pid = _llamacpp_pid()
    if pid is None:
        return {"ok": True, "stopped": False, "message": "مفيش llama-server شغال على البورت.", "latency_ms": round((time.time() - t0) * 1000)}
    r = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, text=True, timeout=20, errors="replace",
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return {"ok": r.returncode == 0, "stopped": r.returncode == 0, "message": f"llama-server (PID {pid}) اتوقف." if r.returncode == 0 else (r.stderr or r.stdout).strip()[:200],
            "latency_ms": round((time.time() - t0) * 1000)}


def _llamacpp_start(model: str | None = None, hf: str | None = None, timeout: int = 300) -> dict:
    """تشغيل llama-server في نافذة «WAHA llama.cpp» والانتظار لحد ما /health يرد 200."""
    t0 = time.time()
    b = _llamacpp_bin()
    if b is None:
        return {"ok": False, "message": "llama-server.exe مش موجود — حط المسار في LLAMACPP_BIN أو نزّله: winget install ggml.llamacpp"}
    port = _llamacpp_port()
    if _llamacpp_pid(port) is not None:
        _llamacpp_stop()
        time.sleep(1)
    args: list[str] = []
    alias = ""
    if hf:
        args += ["-hf", hf.strip()]
        alias = hf.strip().split("/")[-1].split(":")[0]
    else:
        m = (model or _dv("LLAMACPP_MODEL")).strip()
        if not m:
            return {"ok": False, "message": "مفيش نموذج — اختار GGUF من الجدول أو اكتب المسار في LLAMACPP_MODEL"}
        mp = Path(m)
        if not mp.exists():
            hit = next((x for x in _llamacpp_models() if x["id"].lower() == m.lower().replace("\\", "/") or x["path"].lower() == m.lower() or Path(x["path"]).name.lower() == Path(m).name.lower()), None)
            if hit:
                mp = Path(hit["path"])
            else:
                return {"ok": False, "message": f"ملف GGUF مش موجود: {m}"}
        args += ["-m", str(mp)]
        alias = mp.stem
    try:
        ctx = int(_dv("LLAMACPP_CTX") or 8192)
        ngl = int(_dv("LLAMACPP_NGL") if _dv("LLAMACPP_NGL") != "" else -1)
        thr = int(_dv("LLAMACPP_THREADS") or 0)
    except ValueError:
        return {"ok": False, "message": "LLAMACPP_CTX / LLAMACPP_NGL / LLAMACPP_THREADS لازم أرقام."}
    args += ["--port", str(port), "--host", "127.0.0.1", "-c", str(ctx), "-ngl", str(ngl), "--alias", alias]
    if thr > 0:
        args += ["-t", str(thr)]
    key = os.getenv("LLAMACPP_API_KEY", "").strip()
    if key:
        args += ["--api-key", key]
    extra = _dv("LLAMACPP_EXTRA").strip()
    if extra:
        args += [a.strip('"') for a in shlex.split(extra, posix=False)]
    cmd = ["cmd", "/c", "start", "WAHA llama.cpp", "/D", str(b.parent), str(b), *args]
    for flags in (CREATE_NEW_CONSOLE | CREATE_BREAKAWAY_FROM_JOB, CREATE_NEW_CONSOLE, 0):
        try:
            subprocess.Popen(cmd, cwd=str(b.parent), creationflags=flags, close_fds=True)
            break
        except (PermissionError, OSError):
            continue
    else:
        return {"ok": False, "message": "تعذر فتح نافذة llama.cpp"}
    # الانتظار: /health بيرد 503 وقت تحميل الموديل و200 لما يجهز
    health = f"http://127.0.0.1:{port}/health"
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(1.5)
        try:
            r = requests.get(health, timeout=3)
            if r.status_code == 200:
                return {"ok": True, "model": alias, "port": port, "message": f"llama-server جاهز على بورت {port} — الموديل {alias} ({round(time.time() - t0)} ث)",
                        "latency_ms": round((time.time() - t0) * 1000)}
        except requests.exceptions.RequestException:
            pass
    return {"ok": False, "model": alias, "port": port, "message": f"السيرفر ماردش خلال {timeout} ث — بص على نافذة «WAHA llama.cpp» (الموديل الكبير بياخد وقت، ولو فيه خطأ هيبان هناك)"}


def _lms_models() -> list[dict] | None:
    """كل موديلات LM Studio المنزّلة (مع حالة التحميل) عبر /api/v0 — أو None لو مش متاح."""
    try:
        r = requests.get(_root(_base("LMSTUDIO_BASE_URL", "http://127.0.0.1:1234/v1")) + "/api/v0/models", timeout=6)
        if not r.ok:
            return None
        return [
            {"id": m.get("model_key") or m.get("id"), "state": m.get("state"), "type": m.get("type"),
             "context": m.get("max_context_length"), "size_gb": round((m.get("disk_size_bytes") or 0) / 1e9, 1),
             "path": m.get("path"), "loaded_ctx": (m.get("loaded_context_length"))}
            for m in r.json().get("data", [])
        ]
    except Exception:
        return None


def _loaded_models(base: str | None = None) -> list[str]:
    base = base or _base("LMSTUDIO_BASE_URL", "http://127.0.0.1:1234/v1")
    try:
        r = requests.get(base + "/models", timeout=6)
        return [m.get("id") for m in r.json().get("data", [])]
    except Exception:
        return []


def _ollama_models() -> list[dict]:
    r = requests.get(_base("OLLAMA_BASE_URL", "http://127.0.0.1:11434") + "/api/tags", timeout=6)
    r.raise_for_status()
    return [{"id": m.get("name") or m.get("model"), "size_gb": round((m.get("size") or 0) / 1e9, 1), "details": m.get("details", {})} for m in r.json().get("models", [])]


@router.post("/settings/test")
def test_target(payload: TestPayload):
    t = payload.target
    try:
        if t == "lmstudio":
            return _test_llm(_base("LMSTUDIO_BASE_URL", "http://127.0.0.1:1234/v1"), os.getenv("LOCAL_API_KEY", ""), os.getenv("LOCAL_MODEL", ""), "LM Studio")
        if t == "robot_llm":
            return _test_llm(_base("WAHA_LLM_URL", "http://127.0.0.1:1234/v1"), "", os.getenv("WAHA_LLM", ""), "دماغ الروبوت")
        if t == "llamacpp":
            t0 = time.time()
            base = _llamacpp_base()
            if base.rstrip("/").endswith("/v1"):
                base = base.rstrip("/")[:-3]
            headers = {"Authorization": "Bearer " + os.getenv("LLAMACPP_API_KEY", "").strip()} if os.getenv("LLAMACPP_API_KEY", "").strip() else {}
            r = requests.get(base + "/health", headers=headers, timeout=4)
            if r.status_code != 200:
                return {"ok": False, "message": "llama-server سامع بس لسه بيحمّل الموديل (أو بيجهّز).", "latency_ms": round((time.time() - t0) * 1000)}
            try:
                m = requests.get(base + "/v1/models", headers=headers, timeout=4).json().get("data") or []
            except Exception:
                m = []
            return {"ok": True, "message": f"llama.cpp بيستجيب على بورت {_llamacpp_port()} — الموديل: {m[0].get('id') if m else '?'}",
                    "latency_ms": round((time.time() - t0) * 1000), "models": [x.get("id") for x in m]}
        if t == "ollama":
            t0 = time.time()
            ms = _ollama_models()
            return {"ok": True, "message": f"Ollama بيستجيب — {len(ms)} موديل: {', '.join(m['id'] for m in ms) or '—'}", "latency_ms": round((time.time() - t0) * 1000), "models": [m["id"] for m in ms]}
        if t in ("cloud", "gemini"):
            if t == "gemini":
                conf = CLOUD_PRESETS["gemini"]
                base, model, label = conf["base"], conf["model"], conf["label"]
                key = (os.getenv("GEMINI_API_KEY", "") or os.getenv("CLOUD_API_KEY", "")).strip()
            else:
                cfg = cloud_config()
                base, model, label, key = cfg["base"], cfg["model"], cfg["label"], cfg["key"]
            if not key:
                return {"ok": False, "message": f"مفيش مفتاح {label} محفوظ."}
            if not base:
                return {"ok": False, "message": "مفيش عنوان سحابي — اختر مزوّد من القائمة أو اكتب CLOUD_BASE_URL."}
            return _test_llm(base, key, model, label)
        if t == "vision":
            key = os.getenv("VISION_API_KEY", "") or os.getenv("LOCAL_API_KEY", "")
            return _test_llm(_base("VISION_BASE_URL") or _base("LMSTUDIO_BASE_URL", "http://127.0.0.1:1234/v1"), key, os.getenv("VISION_MODEL", ""), "الرؤية")
        if t == "hermes":
            t0 = time.time()
            base = _base("HERMES_BASE_URL", "http://127.0.0.1:8642")
            headers = {"Authorization": "Bearer " + os.getenv("HERMES_API_KEY", "").strip()} if os.getenv("HERMES_API_KEY", "").strip() else {}
            r = requests.get(base + "/health", headers=headers, timeout=4)
            if not r.ok:
                return {"ok": False, "message": f"Hermes رد بـ HTTP {r.status_code}."}
            caps = {}
            try:
                c = requests.get(base + "/v1/capabilities", headers=headers, timeout=4)
                if c.ok:
                    caps = c.json()
            except Exception:
                pass
            return {"ok": True, "message": "Hermes API Server بيستجيب.", "latency_ms": round((time.time() - t0) * 1000), "health": r.json(), "capabilities": caps}
        if t == "elevenlabs":
            key = _effective("ELEVENLABS_KEY")[0].strip()
            if not key:
                return {"ok": False, "message": "مفيش مفتاح ElevenLabs."}
            t0 = time.time()
            r = requests.get("https://api.elevenlabs.io/v1/user", headers={"xi-api-key": key}, timeout=8)
            if r.status_code in (401, 403):
                return {"ok": False, "message": "مفتاح ElevenLabs مرفوض."}
            if not r.ok:
                return {"ok": False, "message": f"ElevenLabs: HTTP {r.status_code}"}
            sub = r.json().get("subscription", {})
            return {"ok": True, "message": f"ElevenLabs شغال — خطة {sub.get('tier', '?')}، {sub.get('character_count', 0)}/{sub.get('character_limit', 0)} حرف مستخدم",
                    "latency_ms": round((time.time() - t0) * 1000), "subscription": sub}
        if t == "camera":
            return _test_camera(payload.value)
        if t in ("mic", "speaker"):
            import sounddevice as sd
            want_in = t == "mic"
            try:
                di = int(sd.default.device[0 if want_in else 1])
            except Exception:
                di = -1
            rows = []
            for i, d in enumerate(sd.query_devices()):
                if (want_in and d.get("max_input_channels", 0) > 0) or (not want_in and d.get("max_output_channels", 0) > 0):
                    rows.append({"index": i, "name": d.get("name"), "hostapi": sd.query_hostapis(d["hostapi"])["name"],
                                 "channels_in": d.get("max_input_channels"), "channels_out": d.get("max_output_channels"),
                                 "sr": int(d.get("default_samplerate", 0)), "default": i == di})
            return {"ok": bool(rows), "message": f"{len(rows)} جهاز {'إدخال' if want_in else 'إخراج'}", "devices": rows}
        if t == "tts":
            text = (payload.value or "أهلاً يا باشا، أنا واهة آي آي، كل حاجة تمام.").strip()[:200]
            try:
                from backend.robot.api import get_service
            except Exception:
                return {"ok": False, "message": "موديول الروبوت (النطق) مش متاح في الـ Core."}
            svc = get_service()
            wav = svc.speak(text)
            return {"ok": bool(wav), "message": f"اتنطقت التجربة عبر: {wav}" if wav else "النطق فشل — بص على لوج الروبوت.", "engine": wav}
        if t == "piper":
            py, voice = os.getenv("PIPER_PYTHON", ""), os.getenv("PIPER_VOICE", "")
            ok = bool(py) and Path(py).exists() and bool(voice) and Path(voice).exists()
            return {"ok": ok, "message": "Piper جاهز." if ok else "Piper مش مكتمل — راجع PIPER_PYTHON و PIPER_VOICE.", "python": py, "voice": voice}
        if t == "internet":
            t0 = time.time()
            r = requests.get("https://www.gstatic.com/generate_204", timeout=5)
            return {"ok": r.status_code == 204, "message": "الإنترنت شغال." if r.status_code == 204 else f"HTTP {r.status_code}", "latency_ms": round((time.time() - t0) * 1000)}
    except requests.exceptions.ConnectionError:
        return {"ok": False, "message": "الاتصال مرفوض — الخادم مش شغال."}
    except Exception as exc:
        return {"ok": False, "message": f"{type(exc).__name__}: {str(exc)[:200]}"}
    raise HTTPException(400, "هدف اختبار مش معروف")


# ============================================================================ النماذج
@router.get("/models/local")
def models_local():
    provider = os.getenv("LOCAL_PROVIDER", "lmstudio").lower()
    out = {"provider": provider, "lmstudio": None, "ollama": None, "loaded": [], "local_model": os.getenv("LOCAL_MODEL", ""), "vision_model": os.getenv("VISION_MODEL", ""), "robot_llm": os.getenv("WAHA_LLM", "auto")}
    out["lmstudio"] = _lms_models()
    try:
        out["loaded"] = _loaded_models()
    except Exception:
        pass
    if out["lmstudio"] is None and out["loaded"]:
        out["lmstudio"] = [{"id": m, "state": "loaded", "type": "llm"} for m in out["loaded"]]
    try:
        out["ollama"] = _ollama_models()
    except Exception:
        out["ollama"] = None
    out["lms_cli"] = str(Path(os.getenv("WAHA_LMS_CLI", str(Path.home() / ".lmstudio" / "bin" / "lms.exe"))))
    out["lms_cli_exists"] = Path(out["lms_cli"]).exists()
    try:
        out["llamacpp"] = _llamacpp_status()
    except Exception as exc:
        out["llamacpp"] = {"bin_ok": False, "running": False, "models": [], "error": str(exc)[:120]}
    return out


class ModelPayload(BaseModel):
    provider: str = "lmstudio"
    model: str = Field(min_length=1, max_length=300)
    gpu: str = "max"
    context: int = 4096


def _lms_cli() -> Path | None:
    p = Path(os.getenv("WAHA_LMS_CLI", str(Path.home() / ".lmstudio" / "bin" / "lms.exe")))
    return p if p.exists() else None


@router.post("/models/load")
def model_load(p: ModelPayload):
    t0 = time.time()
    if p.provider == "llamacpp":
        return _llamacpp_start(model=p.model)
    if p.provider == "llamacpp-hf":
        return _llamacpp_start(hf=p.model)
    if p.provider == "ollama":
        r = requests.post(_base("OLLAMA_BASE_URL", "http://127.0.0.1:11434") + "/api/generate", json={"model": p.model, "keep_alive": "30m"}, timeout=300)
        r.raise_for_status()
        return {"ok": True, "model": p.model, "message": f"Ollama حمّل {p.model}", "latency_ms": round((time.time() - t0) * 1000)}
    root = _root(_base("LMSTUDIO_BASE_URL", "http://127.0.0.1:1234/v1"))
    try:
        r = requests.post(root + "/api/v0/models/load", json={"model": p.model, "tty": False, "wait_for_load": True, "gpu": p.gpu, "context_length": p.context}, timeout=600, stream=True)
        if r.ok:
            last = {}
            for line in r.iter_lines(decode_unicode=True):
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except Exception:
                    continue
                last = ev
                if isinstance(ev, dict) and ev.get("error"):
                    return {"ok": False, "model": p.model, "message": f"LM Studio: {str(ev['error'])[:200]}", "latency_ms": round((time.time() - t0) * 1000)}
            st = last.get("status") if isinstance(last, dict) else None
            return {"ok": st in (None, "loaded", "done") or r.status_code == 200, "model": p.model, "status": st, "message": f"LM Studio: {st or 'اتبعت أمر التحميل'}", "latency_ms": round((time.time() - t0) * 1000)}
    except requests.exceptions.ConnectionError:
        pass
    except Exception:
        pass
    cli = _lms_cli()
    if cli is None:
        return {"ok": False, "model": p.model, "message": "REST بتاع LM Studio مردش وlms.exe مش موجود (~/.lmstudio/bin)."}
    try:
        args = [str(cli), "load", p.model, "--gpu", p.gpu, "--context-length", str(p.context)]
        r = subprocess.run(args, capture_output=True, text=True, timeout=600, errors="replace")
        out = (r.stdout or "") + (r.stderr or "")
        return {"ok": r.returncode == 0, "model": p.model, "message": out.strip().splitlines()[-1][:200] if out.strip() else ("تم التحميل" if r.returncode == 0 else "فشل"), "latency_ms": round((time.time() - t0) * 1000)}
    except Exception as exc:
        return {"ok": False, "model": p.model, "message": f"lms CLI: {exc}"}


@router.post("/models/unload")
def model_unload(p: ModelPayload):
    t0 = time.time()
    if p.provider in ("llamacpp", "llamacpp-hf"):
        return _llamacpp_stop()
    if p.provider == "ollama":
        r = requests.post(_base("OLLAMA_BASE_URL", "http://127.0.0.1:11434") + "/api/generate", json={"model": p.model, "keep_alive": 0}, timeout=120)
        return {"ok": r.ok, "model": p.model, "message": "اتفرّغ من Ollama" if r.ok else f"HTTP {r.status_code}", "latency_ms": round((time.time() - t0) * 1000)}
    root = _root(_base("LMSTUDIO_BASE_URL", "http://127.0.0.1:1234/v1"))
    try:
        r = requests.post(root + "/api/v0/models/unload", json={"model": p.model}, timeout=120)
        if r.ok:
            return {"ok": True, "model": p.model, "message": "اتفرّغ من LM Studio", "latency_ms": round((time.time() - t0) * 1000)}
    except Exception:
        pass
    cli = _lms_cli()
    if cli is None:
        return {"ok": False, "model": p.model, "message": "مش قادر أفرّغ — REST مرفوض وlms.exe مش موجود."}
    try:
        r = subprocess.run([str(cli), "unload", p.model], capture_output=True, text=True, timeout=120, errors="replace")
        return {"ok": r.returncode == 0, "model": p.model, "message": ((r.stdout or "") + (r.stderr or "")).strip().splitlines()[-1][:200] or "تم", "latency_ms": round((time.time() - t0) * 1000)}
    except Exception as exc:
        return {"ok": False, "model": p.model, "message": f"lms CLI: {exc}"}


@router.post("/models/server")
def model_server(p: dict):
    """start/stop لسيرفر LM Studio عبر lms CLI — أو لسيرفر llama.cpp المباشر."""
    action = p.get("action", "start")
    if p.get("provider") == "llamacpp":
        return _llamacpp_start(model=os.getenv("LLAMACPP_MODEL", "")) if action == "start" else _llamacpp_stop()
    cli = _lms_cli()
    if cli is None:
        raise HTTPException(501, "lms.exe مش موجود — شغّل السيرفر من LM Studio نفسه.")
    r = subprocess.run([str(cli), "server", action], capture_output=True, text=True, timeout=90, errors="replace")
    return {"ok": r.returncode == 0, "message": ((r.stdout or "") + (r.stderr or "")).strip()[-300:]}


@router.get("/models/eleven-voices")
def eleven_voices():
    key = _effective("ELEVENLABS_KEY")[0].strip()
    if not key:
        raise HTTPException(400, "مفيش مفتاح ElevenLabs محفوظ.")
    r = requests.get("https://api.elevenlabs.io/v1/voices", headers={"xi-api-key": key}, timeout=15)
    if r.status_code in (401, 403):
        raise HTTPException(401, "المفتاح مرفوض من ElevenLabs.")
    r.raise_for_status()
    vs = [{"id": v.get("voice_id"), "name": v.get("name"), "category": (v.get("category") or "").replace("premade", "جاهز").replace("cloned", "مستنسخ"), "labels": v.get("labels", {})} for v in r.json().get("voices", [])]
    return {"items": vs, "current": os.getenv("WAHA_ELEVEN_VOICE", "")}


# ============================================================================ البيانات
def _db() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH, timeout=5)
    con.row_factory = sqlite3.Row
    return con


def _dir_stats(p: Path, patterns: tuple[str, ...] = ("*",)) -> dict:
    files = [f for pat in patterns for f in p.glob(pat) if f.is_file()] if p.exists() else []
    return {"files": len(files), "bytes": sum(f.stat().st_size for f in files)}


def _human(n: int) -> str:
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} TB"


def _faces() -> list[dict]:
    rows = []
    if FACES_DIR.exists():
        for d in sorted(p for p in FACES_DIR.iterdir() if p.is_dir()):
            rows.append({"name": d.name, "samples": len(list(d.glob("*.npy"))), "bytes": sum(f.stat().st_size for f in d.iterdir() if f.is_file())})
    return rows


def _memory_stats() -> dict:
    if not MEMORY_PATH.exists():
        return {"exists": False, "persons": 0, "bytes": 0}
    try:
        data = json.loads(MEMORY_PATH.read_text(encoding="utf-8"))
        return {"exists": True, "persons": len(data), "bytes": MEMORY_PATH.stat().st_size}
    except Exception:
        return {"exists": True, "persons": 0, "bytes": MEMORY_PATH.stat().st_size}


def _backups() -> list[dict]:
    rows = []
    if BACKUPS_DIR.exists():
        for f in sorted(BACKUPS_DIR.glob("*.zip"), key=lambda p: p.stat().st_mtime, reverse=True):
            rows.append({"name": f.name, "bytes": f.stat().st_size, "created_at": datetime.fromtimestamp(f.stat().st_mtime).isoformat(timespec="seconds")})
    return rows


@router.get("/data/summary")
def data_summary():
    counts = {}
    with closing(_db()) as con:
        for (t,) in con.execute("SELECT name FROM sqlite_master WHERE type='table'"):
            counts[t] = con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
    faces = _faces()
    total = sum(f.stat().st_size for f in DATA_DIR.rglob("*") if f.is_file()) if DATA_DIR.exists() else 0
    return {
        "data_dir": str(DATA_DIR), "db_path": str(DB_PATH), "db_bytes": DB_PATH.stat().st_size if DB_PATH.exists() else 0,
        "counts": counts, "faces": faces, "faces_samples": sum(f["samples"] for f in faces),
        "greetings": _dir_stats(GREET_DIR), "snapshots": _dir_stats(SNAP_DIR), "memory": _memory_stats(),
        "logs": {"launcher_log_bytes": LOG_PATH.stat().st_size if LOG_PATH.exists() else 0},
        "backups": _backups(), "total_bytes": total, "human": {"db": _human(DB_PATH.stat().st_size) if DB_PATH.exists() else "0 B", "total": _human(total)},
        "env_path": str(ENV_PATH), "env_bytes": ENV_PATH.stat().st_size if ENV_PATH.exists() else 0,
    }


class DataPayload(BaseModel):
    kind: str = ""
    days: int = Field(default=30, ge=1, le=3650)
    confirm: bool = False
    include_env: bool = False
    name: str = Field(default="", max_length=120)
    which: str = Field(default="data", max_length=20)


def _robot_running() -> bool:
    try:
        from backend.robot.api import get_service
        return bool(get_service().running)
    except Exception:
        return False


@router.post("/data/clear")
def data_clear(p: DataPayload):
    kind = p.kind
    if kind in ("faces", "all", "robot_memory", "backups") and not p.confirm:
        raise HTTPException(400, "العملية دي خطيرة — لازم confirm=true من الواجهة بعد التأكيد.")
    done = []
    with closing(_db()) as con:
        try:
            if kind in ("messages", "all"):
                con.execute("DELETE FROM messages"); con.execute("DELETE FROM conversations"); done.append("الرسائل")
            if kind in ("events", "all"):
                con.execute("DELETE FROM events"); done.append("الأحداث")
            if kind == "settings_table":
                con.execute("DELETE FROM settings"); done.append("جدول settings")
            con.commit()
        finally:
            con.close()
    if kind in ("snapshots", "all") and SNAP_DIR.exists():
        for f in SNAP_DIR.iterdir():
            if f.is_file():
                f.unlink()
        done.append("اللقطات")
    if kind in ("greetings", "all") and GREET_DIR.exists():
        for f in GREET_DIR.iterdir():
            if f.is_file():
                f.unlink()
        done.append("كاش النطق")
    if kind in ("robot_memory", "all") and MEMORY_PATH.exists():
        MEMORY_PATH.unlink()
        done.append("ذاكرة الروبوت")
    if kind in ("logs", "all") and LOG_PATH.exists():
        LOG_PATH.write_text("", encoding="utf-8")
        done.append("اللوج")
    if kind in ("faces", "all") and FACES_DIR.exists():
        shutil.rmtree(FACES_DIR, ignore_errors=True)
        FACES_DIR.mkdir(parents=True, exist_ok=True)
        done.append("الوجوه")
    if kind in ("backups", "all") and BACKUPS_DIR.exists():
        shutil.rmtree(BACKUPS_DIR, ignore_errors=True)
        done.append("النسخ الاحتياطية")
    if not done:
        raise HTTPException(400, "نوع بيانات مش معروف")
    return {"ok": True, "cleared": done, "message": "اتمسح: " + "، ".join(done)}


@router.post("/data/prune")
def data_prune(p: DataPayload):
    cutoff = (datetime.now(timezone.utc) - timedelta(days=p.days)).isoformat()
    with closing(_db()) as con:
        try:
            a = con.execute("DELETE FROM events WHERE created_at < ?", (cutoff,)).rowcount
            b = con.execute("DELETE FROM messages WHERE created_at < ?", (cutoff,)).rowcount
            con.execute("DELETE FROM conversations WHERE id NOT IN (SELECT DISTINCT conversation_id FROM messages)")
            con.commit()
            con.execute("VACUUM")   # بيرجّع المساحة الفاضية لملف قاعدة البيانات
        finally:
            con.close()
    return {"ok": True, "events": a, "messages": b, "message": f"اتمسح {a} حدث و{b} رسالة أقدم من {p.days} يوم، وقاعدة البيانات اضغطت (VACUUM)."}


@router.get("/data/export")
def data_export():
    with closing(_db()) as con:
        convs = [dict(r) for r in con.execute("SELECT * FROM conversations")]
        msgs = [dict(r) for r in con.execute("SELECT * FROM messages ORDER BY created_at")]
        events = [dict(r) for r in con.execute("SELECT * FROM events ORDER BY created_at")]
    env = {k: v for k, v in _read_env_lines_parsed().items() if k not in SECRET_KEYS}
    dump = {"app": "WAHA AI EYE", "exported_at": datetime.now(timezone.utc).isoformat(), "conversations": convs, "messages": msgs, "events": events,
            "faces": _faces(), "memory": json.loads(MEMORY_PATH.read_text(encoding="utf-8")) if MEMORY_PATH.exists() else {},
            "settings": env, "secrets_omitted": sorted(SECRET_KEYS)}
    body = json.dumps(dump, ensure_ascii=False, indent=2).encode("utf-8")
    name = f"waha-export-{datetime.now().strftime('%Y%m%d-%H%M')}.json"
    return Response(content=body, media_type="application/json", headers={"Content-Disposition": f'attachment; filename="{name}"'})


def _read_env_lines_parsed() -> dict:
    out = {}
    for line in _read_env_lines():
        m = _LINE.match(line)
        if m:
            out[m.group(1)] = m.group(2).strip().strip("\"'")
    return out


@router.post("/data/backup")
def data_backup(p: DataPayload):
    BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
    name = f"waha-backup-{datetime.now().strftime('%Y%m%d-%H%M%S')}.zip"
    path = BACKUPS_DIR / name
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        if DB_PATH.exists():
            tmp = BACKUPS_DIR / "waha.db.tmp"
            with closing(sqlite3.connect(DB_PATH)) as src, closing(sqlite3.connect(tmp)) as dst:
                src.backup(dst)
            z.write(tmp, "waha.db")
            tmp.unlink(missing_ok=True)
        for base, arc in ((FACES_DIR, "robot/known_faces"), (GREET_DIR, "robot/greetings")):
            if base.exists():
                for f in base.rglob("*"):
                    if f.is_file():
                        z.write(f, str(Path(arc) / f.relative_to(base)))
        if MEMORY_PATH.exists():
            z.write(MEMORY_PATH, "backend/robot/chat_memory.json")
        if p.include_env and ENV_PATH.exists():
            z.write(ENV_PATH, ".env")
    return {"ok": True, "path": str(path), "name": name, "bytes": path.stat().st_size, "human": _human(path.stat().st_size), "include_env": p.include_env}


@router.get("/data/backups")
def data_backups():
    return {"dir": str(BACKUPS_DIR), "items": _backups()}


class RestorePayload(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    confirm: bool = False


@router.post("/data/restore")
def data_restore(p: RestorePayload):
    if not p.confirm:
        raise HTTPException(400, "الاسترجاع بيكتب فوق البيانات الحالية — لازم confirm=true.")
    path = (BACKUPS_DIR / p.name).resolve()
    if path.parent != BACKUPS_DIR.resolve() or not path.exists() or path.suffix != ".zip":
        raise HTTPException(404, "النسخة الاحتياطية مش موجودة.")
    pre = data_backup(DataPayload(include_env=False))
    robot_was = _robot_running()
    if robot_was:
        try:
            requests.post("http://127.0.0.1:%d/api/robot/stop" % _port(), timeout=20)
        except Exception:
            pass
        time.sleep(1.5)
    restored = []
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        if "waha.db" in names:
            tmp = BACKUPS_DIR / "restore.db.tmp"
            with z.open("waha.db") as src, open(tmp, "wb") as dst:
                shutil.copyfileobj(src, dst)
            with closing(sqlite3.connect(tmp)) as s, closing(sqlite3.connect(DB_PATH)) as d:
                s.backup(d)
            tmp.unlink(missing_ok=True)
            restored.append("قاعدة البيانات")
        faces_in = [n for n in names if n.startswith("robot/known_faces/")]
        if faces_in:
            shutil.rmtree(FACES_DIR, ignore_errors=True)
            FACES_DIR.mkdir(parents=True, exist_ok=True)
            for n in faces_in:
                target = FACES_DIR / Path(n).relative_to("robot/known_faces")
                if n.endswith("/"):
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(n) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
            restored.append("الوجوه")
        for n in names:
            if n.startswith("robot/greetings/") and not n.endswith("/"):
                target = GREET_DIR / Path(n).relative_to("robot/greetings")
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(n) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                restored.append("التحيات")
        if "backend/robot/chat_memory.json" in names:
            with z.open("backend/robot/chat_memory.json") as src:
                MEMORY_PATH.write_bytes(src.read())
            restored.append("ذاكرة الروبوت")
    if robot_was:
        threading.Thread(target=lambda: (time.sleep(1.0), _post_port("/api/robot/start")), daemon=True).start()
    return {"ok": True, "restored": sorted(set(restored)), "pre_restore_backup": pre.get("name"), "message": "اترجّع: " + "، ".join(sorted(set(restored))) + " — نسخة احتياطية من الحالة السابقة: " + str(pre.get("name"))}


def _port() -> int:
    return int(os.getenv("WAHA_PORT", "8765") or 8765)


def _post_port(path: str):
    try:
        requests.post(f"http://127.0.0.1:{_port()}{path}", timeout=60)
    except Exception:
        pass


@router.delete("/data/backups/{name}")
def data_backup_delete(name: str):
    path = (BACKUPS_DIR / name).resolve()
    if path.parent != BACKUPS_DIR.resolve() or path.suffix != ".zip":
        raise HTTPException(404, "مش موجود.")
    if not path.exists():
        raise HTTPException(404, "مش موجود.")
    path.unlink()
    return {"ok": True}


@router.get("/data/backups/{name}/download")
def data_backup_download(name: str):
    path = (BACKUPS_DIR / name).resolve()
    if path.parent != BACKUPS_DIR.resolve() or not path.exists():
        raise HTTPException(404, "مش موجود.")
    return FileResponse(path, filename=name, media_type="application/zip")


@router.post("/data/open")
def data_open(p: DataPayload):
    targets = {"data": DATA_DIR, "config": CONFIG_DIR, "backups": BACKUPS_DIR, "snapshots": SNAP_DIR, "faces": FACES_DIR, "greetings": GREET_DIR, "robot": ROBOT_DIR, "logs": DATA_DIR, "env": CONFIG_DIR}
    target = targets.get(p.which)
    if target is None:
        raise HTTPException(400, "مجلد مش معروف")
    target.mkdir(parents=True, exist_ok=True)
    os.startfile(str(target))
    return {"ok": True, "path": str(target)}


# ============================================================================ النظام
def _gpu() -> list[str]:
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total,memory.used,driver_version", "--format=csv,noheader"], capture_output=True, text=True, timeout=5, errors="replace")
        return [l.strip() for l in r.stdout.splitlines() if l.strip()]
    except Exception:
        return []


def _ram() -> dict:
    try:
        import ctypes
        class MS(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        m = MS(); m.dwLength = ctypes.sizeof(MS)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        return {"total_gb": round(m.ullTotalPhys / 1e9, 1), "free_gb": round(m.ullAvailPhys / 1e9, 1), "load_pct": m.dwMemoryLoad}
    except Exception:
        return {}


def _ips() -> list[str]:
    out = set()
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            out.add(ip)
    except Exception:
        pass
    try:
        txt = subprocess.run(["ipconfig"], capture_output=True, text=True, timeout=5, errors="replace").stdout
        for m in re.finditer(r"IPv4[^:\n]*:\s*([\d.]+)", txt):
            out.add(m.group(1))
    except Exception:
        pass
    return sorted(out)


def _tool_paths() -> dict:
    node = shutil.which("node")
    if not node:
        for cand in Path(os.environ.get("LOCALAPPDATA", "")).glob("hermes/tools/node-*/node.exe"):
            node = str(cand)
            break
    ffmpeg = os.getenv("FFMPEG_BIN") or shutil.which("ffmpeg")
    if not ffmpeg:
        for cand in Path(os.environ.get("LOCALAPPDATA", "")).glob("hermes/tools/ffmpeg-*/bin/ffmpeg.exe"):
            ffmpeg = str(cand)
            break
    lms = _lms_cli()
    hcn = Path(os.getenv("HCNETSDK_DIR", r"C:\Program Files (x86)\Ezviz Studio"))
    py32 = os.getenv("WAHA_PY32", "").strip()
    py32_path = Path(py32) if py32 else None
    lcpp = _llamacpp_bin()
    return {
        "node": node, "node_ok": bool(node),
        "ffmpeg": ffmpeg, "ffmpeg_ok": bool(ffmpeg and Path(ffmpeg).exists()),
        "lms_cli": str(lms) if lms else "", "lms_ok": lms is not None,
        "llamacpp": str(lcpp) if lcpp else "", "llamacpp_ok": lcpp is not None, "llamacpp_version": _llamacpp_version() if lcpp else "",
        "hcnetsdk": str(hcn), "hcnetsdk_ok": hcn.exists(),
        "py32": py32, "py32_ok": bool(py32_path and py32_path.exists()),
        "piper_python": os.getenv("PIPER_PYTHON", ""), "piper_voice": os.getenv("PIPER_VOICE", ""),
        "piper_ok": bool(os.getenv("PIPER_PYTHON", "").strip()) and Path(os.getenv("PIPER_PYTHON", "x")).exists()
                       and bool(os.getenv("PIPER_VOICE", "").strip()) and Path(os.getenv("PIPER_VOICE", "x")).exists(),
    }


def _versions() -> list[dict]:
    names = [("fastapi", "fastapi"), ("uvicorn", "uvicorn"), ("numpy", "numpy"), ("opencv-python", "cv2"), ("faster-whisper", "faster_whisper"),
             ("sounddevice", "sounddevice"), ("edge-tts", "edge_tts"), ("av", "av"), ("pycryptodome", "Crypto"), ("requests", "requests"),
             ("python-dotenv", "dotenv"), ("pyezvizapi", "pyezvizapi"), ("onnxruntime", "onnxruntime"), ("httpx", "httpx")]
    rows = []
    for pkg, mod in names:
        v = ""
        try:
            v = _md.version(pkg)
        except Exception:
            try:
                m = importlib.import_module(mod)
                v = getattr(m, "__version__", "?")
            except Exception:
                v = "—"
        rows.append({"package": pkg, "version": v})
    try:
        pj = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
        deps = {**pj.get("dependencies", {}), **pj.get("devDependencies", {})}
        for k in ("react", "electron", "vite", "typescript", "lucide-react"):
            if k in deps:
                rows.append({"package": k, "version": deps[k]})
    except Exception:
        pass
    return rows


@router.get("/system/info")
def system_info(request: Request):
    try:
        node_v = subprocess.run([_tool_paths()["node"], "--version"], capture_output=True, text=True, timeout=5).stdout.strip() if _tool_paths()["node"] else ""
    except Exception:
        node_v = ""
    du = shutil.disk_usage(DATA_DIR) if DATA_DIR.exists() else None
    robot = None
    try:
        from backend.robot.api import get_service
        robot = get_service().status()
    except Exception as exc:
        robot = {"error": str(exc)[:120]}
    return {
        "app": "WAHA AI EYE", "version": "1.0.0", "pid": os.getpid(), "port": request.url.port or _port(), "uptime_s": round(time.time() - STARTED_AT),
        "started_at": datetime.fromtimestamp(STARTED_AT).isoformat(timespec="seconds"),
        "python": {"version": sys.version.split()[0], "executable": sys.executable, "venv": sys.prefix != sys.base_prefix, "prefix": sys.prefix},
        "platform": {"system": platform.system(), "release": platform.release(), "machine": platform.machine(), "processor": os.environ.get("PROCESSOR_IDENTIFIER", platform.processor()),
                     "cpus": os.cpu_count(), "hostname": socket.gethostname(), "ram": _ram()},
        "gpu": _gpu(), "ips": _ips(), "tools": _tool_paths(), "versions": _versions(),
        "paths": {"root": str(ROOT), "data": str(DATA_DIR), "db": str(DB_PATH), "env": str(ENV_PATH), "faces": str(FACES_DIR), "backups": str(BACKUPS_DIR), "log": str(LOG_PATH), "launcher": str(LAUNCHER)},
        "disk": {"total_gb": round(du.total / 1e9, 1), "free_gb": round(du.free / 1e9, 1)} if du else None,
        "node_version": node_v, "robot": robot, "pending_restart": sorted(_pending_restart),
        "env_mtime": datetime.fromtimestamp(ENV_PATH.stat().st_mtime).isoformat(timespec="seconds") if ENV_PATH.exists() else None,
    }


@router.get("/system/logs")
def system_logs(lines: int = 150):
    lines = max(10, min(lines, 1000))
    out = []
    if LOG_PATH.exists():
        out = LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]
    return {"path": str(LOG_PATH), "lines": out, "bytes": LOG_PATH.stat().st_size if LOG_PATH.exists() else 0}


@router.post("/system/restart-core")
def restart_core(request: Request):
    if not RESTART_HELPER.exists() or not LAUNCHER.exists():
        raise HTTPException(501, "ملفات المشغّل مش موجودة (scripts/launch.py + scripts/restart_core.py) — أعد التشغيل من الملف اللي على سطح المكتب.")
    port = request.url.port or _port()
    flags = 0x00000008 | 0x00000200   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    robot_was, camera_was = _robot_running(), _camera_running()
    subprocess.Popen([sys.executable, "-X", "utf8", str(RESTART_HELPER), "--port", str(port), *(["--robot"] if robot_was else []), *(["--camera"] if camera_was else [])],
                     cwd=str(ROOT), creationflags=flags, close_fds=True, env={**os.environ, "PYTHONUTF8": "1", "WAHA_ROOT": str(ROOT)})

    def _die():
        time.sleep(0.6)
        try:
            if robot_was:
                from backend.robot.api import get_service
                get_service().stop()
        except Exception:
            pass
        os._exit(0)
    threading.Thread(target=_die, daemon=True).start()
    return {"ok": True, "message": "الـ Core هيقفل ويفتح تاني خلال ثواني — الواجهة هتفضل مفتوحة وترجع لوحدها.", "robot": robot_was, "camera": camera_was}


def _camera_running() -> bool:
    try:
        from backend.app import _camera_running
        return bool(_camera_running)
    except Exception:
        return False


@router.post("/system/restart-app")
def restart_app():
    """إعادة تشغيل كاملة عبر المشغّل (نفس دبل-كليك على ملف سطح المكتب) في نافذة جديدة."""
    if not LAUNCHER.exists():
        raise HTTPException(501, "scripts/launch.py مش موجود.")
    venv = ROOT / ".venv" / "Scripts" / "python.exe"
    py = venv if venv.exists() else Path(sys.executable)
    for flags in (0x00000010 | 0x01000000, 0x00000010):
        try:
            subprocess.Popen([str(py), "-X", "utf8", str(LAUNCHER)], cwd=str(ROOT), creationflags=flags, close_fds=True,
                             env={**os.environ, "PYTHONUTF8": "1", "WAHA_ROOT": str(ROOT), "PYTHONIOENCODING": "utf-8"})
            break
        except PermissionError:
            continue
    threading.Thread(target=lambda: (time.sleep(0.6), os._exit(0)), daemon=True).start()
    return {"ok": True, "message": "المشغّل افتتح في نافذة جديدة — هيعمل إيقاف وتشغيل لكل حاجة."}
