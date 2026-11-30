"""إعدادات وحدة الروبوت داخل WAHA AI EYE — كل القيم قابلة للتغيير من .env بدون تعديل الكود."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]                     # جذر مشروع WAHA AI EYE
DATA_DIR = Path(os.getenv("WAHA_DATA_DIR", str(ROOT / "data"))).expanduser()
ROBOT_DATA = DATA_DIR / "robot"
MODELS_DIR = Path(__file__).resolve().parent / "models"
FACES_DIR = ROBOT_DATA / "known_faces"
GREETINGS_DIR = ROBOT_DATA / "greetings"
SNAPSHOTS_DIR = ROBOT_DATA / "snapshots"
for p in (ROBOT_DATA, FACES_DIR, GREETINGS_DIR, SNAPSHOTS_DIR):
    p.mkdir(parents=True, exist_ok=True)

os.environ.setdefault("WAHA_TTS_CACHE", str(GREETINGS_DIR))
os.environ.setdefault("WAHA_SNAPSHOTS", str(SNAPSHOTS_DIR))
# كاش Whisper المحمول (لو موجود) — لو مفيش هيستخدم كاش huggingface المعتاد
for _cand in (r"G:\WAHA_ROBOT_PORTABLE\models\whisper", os.getenv("WAHA_WHISPER_CACHE", "")):
    if _cand and Path(_cand).is_dir():
        os.environ.setdefault("WHISPER_CACHE", _cand)
        break
# ffmpeg من حزمة Hermes المحلية إن وُجد
for _cand in Path(os.environ.get("LOCALAPPDATA", "")).glob("hermes/tools/ffmpeg-*/bin/ffmpeg.exe"):
    os.environ.setdefault("FFMPEG_BIN", str(_cand))
    break

USERNAME = os.getenv("EZVIZ_USER", "admin")
VERIFY_CODE = os.getenv("EZVIZ_CODE", "WPUQXC")
CAMERA_IP = os.getenv("EZVIZ_IP", "192.168.1.7")
STREAM = os.getenv("EZVIZ_STREAM", "main")
RTSP_URL = os.getenv("WAHA_ROBOT_RTSP", f"rtsp://{USERNAME}:{VERIFY_CODE}@{CAMERA_IP}:554/h264/ch1/{STREAM}/av_stream")
CAMERA_SERIAL = os.getenv("EZVIZ_SERIAL", "CS-TY1-B0-1G2WF0120220907CCRRK52725455")
CAMERA_CMD_PORT = int(os.getenv("EZVIZ_CMD_PORT", "8000"))

DETECT_MODEL = MODELS_DIR / "face_detection_yunet_2023mar.onnx"
RECOG_MODEL = MODELS_DIR / "face_recognition_sface_2021dec.onnx"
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


DETECT_WIDTH = _i("DETECT_WIDTH", 640)
DETECT_SCORE = _f("DETECT_SCORE", 0.6)
MATCH_THRESHOLD = _f("MATCH_THRESHOLD", 0.38)
RECOGNIZE_INTERVAL = _f("RECOGNIZE_INTERVAL", 0.4)
VOTE_WINDOW = _i("VOTE_WINDOW", 12)
MAX_MISSED = _i("MAX_MISSED", 12)
TRACK_SMOOTH = _f("TRACK_SMOOTH", 0.6)      # وزن القراءة الجديدة في تنعيم مربع الوجه (أعلى = أسرع استجابة)
FOLLOW_MIN_HITS = _i("FOLLOW_MIN_HITS", 3)  # أقل عدد كشفات قبل ما الوجه يبقى هدف للتتبع
REGISTER_COUNT = _i("REGISTER_COUNT", 10)
REGISTER_GAP = 0.5
GREET_MIN_HITS = _i("GREET_MIN_HITS", 5)
LOW_LIGHT_MEAN = 60.0

PTZ_SPEED = _i("PTZ_SPEED", 4)
PTZ_DEADBAND = _f("PTZ_DEADBAND", 0.15)
PTZ_MIN_MOVE = _f("PTZ_MIN_MOVE", 0.30)
PTZ_MAX_MOVE = _f("PTZ_MAX_MOVE", 1.20)
PTZ_GAIN_X = _f("PTZ_GAIN_X", 1.75)
PTZ_GAIN_Y = _f("PTZ_GAIN_Y", 1.60)
PTZ_SETTLE_MIN = _f("PTZ_SETTLE_MIN", 1.00)   # أقل وقت قبل اعتبار صورة البث «جديدة» بعد الحركة
PTZ_SETTLE_MAX = _f("PTZ_SETTLE_MAX", 2.50)   # أقصى وقت نستناه قبل الاعتبار نفسه
PTZ_CMD_GAP = _f("PTZ_CMD_GAP", 0.40)         # مهلة بعد كل نبضة محرك قبل قرار تتبع تالي
STATIC_DELTA = _f("STATIC_DELTA", 3.0)
PTZ_INVERT_X = os.getenv("PTZ_INVERT_X", "false").lower() == "true"
PTZ_INVERT_Y = os.getenv("PTZ_INVERT_Y", "false").lower() == "true"
SCAN_MOVE = _f("SCAN_MOVE", 1.0)
SCAN_PAUSE = _f("SCAN_PAUSE", 1.5)
SCAN_STEPS_BEFORE_TURN = _i("SCAN_STEPS_BEFORE_TURN", 4)
LOOK_STEP = float(os.getenv("ROBOT_LOOK_STEP", "0.9"))       # مدة حركة «بص يمين/شمال» بالثواني
LOOK_HOLD = float(os.getenv("ROBOT_LOOK_HOLD", "8"))         # قد إيه يفضل ثابت بعد أمر النظر قبل ما يرجع يتتبع
LOOK_TILT = float(os.getenv("ROBOT_LOOK_TILT", "0.6"))       # مدة حركة «بص فوق/تحت»
TURN_180_S = float(os.getenv("ROBOT_TURN_180_S", "6.0"))     # مدة لفّة 180° («وراك» / «قدامك») — قابلة للمعايرة
# «دور عليا» / سماع كلام: لفّ 360° على دفعات لحد ما يلاقي وجه
SPIN_STEP_S = float(os.getenv("ROBOT_SPIN_STEP_S", "1.5"))    # طول كل نبضة دوران
SPIN_SETTLE_S = float(os.getenv("ROBOT_SPIN_SETTLE_S", "1.2"))  # انتظار ثبات البث بعد كل نبضة قبل فحص الوجوه
SPIN_MAX_S = float(os.getenv("ROBOT_SPIN_MAX_S", "30"))       # حد أقصى للبحث كله
SPIN_STALL_DELTA = float(os.getenv("ROBOT_SPIN_STALL_DELTA", "3.0"))  # أقل فرق صورة يثبت إن المحرك تحرّك فعلًا
SPIN_STALL_PX = float(os.getenv("ROBOT_SPIN_STALL_PX", "1.0"))       # أقل إزاحة أفقية (بكسل بعد تصغير الصورة) تثبت الحركة
SPIN_STALL_HITS = int(os.getenv("ROBOT_SPIN_STALL_HITS", "2"))       # عدد محاولات متتالية قبل اعتبار الاتجاه «وصل للحد»
VOICE_SPIN = os.getenv("ROBOT_VOICE_SPIN", "true").lower() != "false"  # كلام بدون وجه → لفّ 360°
FAST_REGISTER_COUNT = int(os.getenv("ROBOT_FAST_REGISTER", "4"))   # بصمات التسجيل السريع بالصوت
FAST_REGISTER_GAP = 0.3

ROBOT_FPS = float(os.getenv("ROBOT_FPS", "12"))
ROBOT_PTZ = os.getenv("ROBOT_PTZ", "true").lower() != "false"
ROBOT_SOUND_SCAN = os.getenv("ROBOT_SOUND_SCAN", "true").lower() != "false"
ROBOT_WAKE = os.getenv("ROBOT_WAKE", "true").lower() != "false"
ROBOT_SPEAKER = os.getenv("ROBOT_SPEAKER", "pc")          # pc (الافتراضي: سماعة الجهاز) | camera | auto
ROBOT_TALK_BACKEND = os.getenv("ROBOT_TALK_BACKEND", "auto")   # auto | rtsp | hcnetsdk (طريقة البث لسماعة الكاميرا)
EZVIZ_RTSP_PORT = int(os.getenv("EZVIZ_RTSP_PORT", "554"))
ROBOT_LLM = os.getenv("ROBOT_LLM", "true").lower() != "false"
# المخرّج الصوتي (أوامر النظر والتقديم والنداء)
OWNER_NAME = os.getenv("ROBOT_OWNER", "محمود")             # صاحب المعمل: اللي بيرجعله الروبوت لو الضيف طلبه
SIDE_VIEW = os.getenv("ROBOT_SIDE_VIEW", "image").lower()  # image = «اللي على اليمين» زي ما يظهر في الكادر | user = زي ما بيشوفه المتكلم
