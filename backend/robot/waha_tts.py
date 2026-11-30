"""تحية صوتية بالاسم — WAHA_ROBOT
==============================
لما الكاميرا تعرّف شخص، تنطق تحية باسمه من سماعة الجهاز.

سلسلة التوليد:
  0) ElevenLabs (eleven_v3، صوت Adam، نطق عربي مع language_code=ar) → mp3 → wav   [أفضل نطق]
  1) Microsoft Neural (edge-tts، صوت مصري ar-EG-ShakirNeural) → mp3 → wav عبر ffmpeg   [محتاجة إنترنت]
  2) Piper محلي 100% (صوت كريم من مشروع jarvis-ar) لو الإنترنت مقطوع                [أوفلاين]
التشغيل: سماعة الجهاز هي الافتراضية (winsound). سماعة كاميرا EZVIZ اختيارية بس لما ROBOT_SPEAKER=camera|auto،
ولو بث الكاميرا فشل بيرجع الصوت تلقائيًا لسماعة الجهاز (غير متزامن، مبيوقفش حلقة الكاميرا).

التخزين: greetings/<الاسم>_<رقم>.wav — كل تحية تتولّد مرة واحدة وبعدها تشتغل فورًا من الكاش.

من السطر:
  py waha_tts.py محمود              → ولّد وشغّل «أهلاً يا محمود»
  py waha_tts.py محمود --no-play    → ولّد بس
  py waha_tts.py محمود --piper      → جرّب مسار Piper الأوفلاين
"""
from __future__ import annotations

import asyncio
import os
import re
import subprocess
import threading
import time
from pathlib import Path

from waha_audio import find_ffmpeg

HERE = Path(__file__).resolve().parent
CACHE = Path(os.getenv("WAHA_TTS_CACHE", str(HERE / "greetings")))

VOICE = os.getenv("GREET_VOICE", "ar-EG-ShakirNeural")            # صوت التحية (مصري)
PIPER_PY = os.getenv("PIPER_PYTHON", r"E:\__DEV26__\jarvis-ar\.venv\Scripts\python.exe")
PIPER_VOICE = os.getenv("PIPER_VOICE", r"E:\__DEV26__\jarvis-ar\voices\ar_JO-kareem-medium.onnx")
TEMPLATES = ["أهلاً يا {n}", "أهلاً بيك يا {n}", "إزيك يا {n}"]
GREET_COOLDOWN = float(os.getenv("GREET_COOLDOWN", "120"))      # ثواني بين تحية وتانية لنفس الشخص
GREET_FLASH = 3.0                                               # مدة ظهور التحية على الـ HUD


def _eleven_key() -> str:
    """المفتاح من البيئة أو من .env بتاع بروفايل el-waha — مش مكتوب في الكود."""
    k = os.getenv("ELEVENLABS_KEY") or os.getenv("ELEVENLABS_API_KEY")
    if k:
        return k.strip()
    env_file = Path(os.getenv("LOCALAPPDATA", "")) / "hermes" / "profiles" / "el-waha" / ".env"
    if env_file.is_file():
        m = re.search(r"^ELEVENLABS_API_KEY\s*=\s*(.+)$", env_file.read_text(encoding="utf-8"), re.M)
        if m:
            return m.group(1).strip().strip("\"'")
    return ""


ELEVEN_KEY = _eleven_key()
ELEVEN_MODEL = os.getenv("WAHA_ELEVEN_MODEL", "eleven_v3")      # eleven_flash_v2_5 للسرعة
ELEVEN_VOICE = os.getenv("WAHA_ELEVEN_VOICE", "pNInz6obpgDQGcFmaJgB")  # Adam
ENGINES = ("eleven", "edge", "piper")


def _safe(name: str) -> str:
    """اسم ملف آمن (العارض مش بيتغير — العربي بيفضل عربي)"""
    return re.sub(r"[^\w\-]+", "_", name.strip()).strip("_") or "person"


EDGE_WAIT = float(os.getenv("TTS_EDGE_WAIT", "4.0"))   # ثواني نستناها لـ edge قبل ما نشغّل Piper بالتوازي
OFFLINE = os.getenv("WAHA_OFFLINE", "").lower() in ("1", "true", "yes")   # اللابتوب من غير إنترنت → Piper بس
TTS_PROVIDER = os.getenv("WAHA_TTS_PROVIDER", "auto").strip().lower()       # auto | elevenlabs | edge | piper


def _engine_order(prefer_piper: bool) -> list[str]:
    """ترتيب محركات النطق حسب إعداد المستخدم (سحابي أولًا أو محلي فقط)."""
    if TTS_PROVIDER in ("elevenlabs", "eleven"):
        return ["eleven"]
    if TTS_PROVIDER == "edge":
        return ["edge"]
    if TTS_PROVIDER == "piper":
        return ["piper"]
    return ["piper"] if OFFLINE else (["piper", "eleven", "edge"] if prefer_piper else ["eleven", "edge", "piper"])


def _synth_edge(text: str, mp3: Path, out_wav: Path):
    """edge-tts (صوت مصري، محتاج إنترنت) — الخدمة بترفض أحيانًا (NoAudioReceived) فبنعيد مرة"""
    import edge_tts
    ff = find_ffmpeg()
    if ff is None:
        raise RuntimeError("ffmpeg مش موجود")
    last_err = None
    for attempt in range(2):
        try:
            # مهلة قصيرة: الخدمة لما بتتعبت بتعلىّق من غير رد — مش مستنيين 60 ث
            asyncio.run(edge_tts.Communicate(text, VOICE, connect_timeout=4, receive_timeout=8).save(str(mp3)))
            break
        except Exception as e:  # noqa: BLE001
            last_err = e
            mp3.unlink(missing_ok=True)
            time.sleep(0.5)
    else:
        raise last_err or RuntimeError("edge-tts فشل مرتين")
    subprocess.run([ff, "-y", "-loglevel", "error", "-i", str(mp3),
                    "-ar", "22050", "-ac", "1", str(out_wav)], check=True, timeout=30)
    mp3.unlink(missing_ok=True)


def _synth_eleven(text: str, out_wav: Path):
    """ElevenLabs v3 — أنطق عربي طبيعي. mp3 → wav 22kHz mono زي باقي المسارات."""
    import json
    import urllib.error
    import urllib.request

    if not ELEVEN_KEY:
        raise RuntimeError("مفتاح ElevenLabs مش متحطط في .env")
    ff = find_ffmpeg()
    if ff is None:
        raise RuntimeError("ffmpeg مش موجود")
    payload = json.dumps({
        "text": text, "model_id": ELEVEN_MODEL, "language_code": "ar",
    }).encode("utf-8")
    req = urllib.request.Request(
        f"https://api.elevenlabs.io/v1/text-to-speech/{ELEVEN_VOICE}?output_format=mp3_44100_128",
        data=payload, method="POST",
        headers={"xi-api-key": ELEVEN_KEY, "Content-Type": "application/json",
                 "Accept": "audio/mpeg"},
    )
    with urllib.request.urlopen(req, timeout=25) as r:
        mp3_bytes = r.read()
    if not mp3_bytes:
        raise RuntimeError("ElevenLabs رجّع mp3 فاضي")
    mp3 = out_wav.with_suffix(".eleven.mp3")
    mp3.write_bytes(mp3_bytes)
    try:
        subprocess.run([ff, "-y", "-loglevel", "error", "-i", str(mp3),
                        "-ar", "22050", "-ac", "1", str(out_wav)], check=True, timeout=30)
    finally:
        mp3.unlink(missing_ok=True)


def _synth_piper(text: str, out_wav: Path):
    """Piper محلي 100% (صوت كريم) — ~8 ث لكنه دايمًا شغال"""
    if not (Path(PIPER_PY).is_file() and Path(PIPER_VOICE).is_file()):
        raise RuntimeError("Piper مش متثبت")
    env = None
    if site := os.getenv("PIPER_SITE"):
        env = os.environ.copy()
        env["PYTHONPATH"] = site + os.pathsep + env.get("PYTHONPATH", "")
    r = subprocess.run([PIPER_PY, "-m", "piper", "-m", PIPER_VOICE, "-f", str(out_wav)],
                       input=text.encode("utf-8"), capture_output=True, timeout=90, env=env)
    if r.returncode != 0 or not out_wav.exists():
        raise RuntimeError("Piper فشل: " + r.stderr.decode("utf-8", "replace")[-200:])


def synth(text: str, out_wav: Path, prefer_piper: bool = False) -> str | None:
    """يولّد wav للنص؛ يرجع 'eleven' أو 'edge' أو 'piper' حسب المسار اللي نجح.

    الترتيب الافتراضي: ElevenLabs ← Microsoft ← Piper. لو المفضل اتأخر أكتر من
    EDGE_WAIT بنطلق البديل بالتوازي وأول واحد يخلص يكسب — كلام الروبوت ميتأخرش.
    """
    out_wav = Path(out_wav)
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    tmp = {k: out_wav.with_suffix(f".{k}.part{'3' if k == 'edge' else ''}") for k in ENGINES}
    wav_of = lambda k: Path(str(tmp[k]) + ".wav") if k in ("eleven", "edge") else tmp[k]
    done: dict[str, str] = {}

    def job(kind: str):
        try:
            if kind == "eleven":
                _synth_eleven(text, wav_of(kind))
            elif kind == "edge":
                _synth_edge(text, tmp[kind], wav_of(kind))
            else:
                _synth_piper(text, wav_of(kind))
            done[kind] = "ok"
        except Exception as e:  # noqa: BLE001
            done[kind] = f"err: {e.__class__.__name__}: {e}"

    def finish(kind: str) -> str | None:
        try:
            os.replace(wav_of(kind), out_wav)
            return kind
        except Exception:  # noqa: BLE001
            return None

    order = _engine_order(prefer_piper)
    for p in tmp.values():
        Path(str(p) + ".wav").unlink(missing_ok=True)
        p.unlink(missing_ok=True)
    threads: dict[str, threading.Thread] = {}

    def start(kind: str):
        threads[kind] = threading.Thread(target=job, args=(kind,), daemon=True)
        threads[kind].start()

    start(order[0])
    t0 = time.perf_counter()
    while True:
        for k in order:                      # أول مسار خلص يكسب (حتى لو مسار تاني لسه شغال)
            if done.get(k) == "ok":
                return finish(k)
        nxt = next((k for k in order if k not in threads), None)
        if nxt is not None:
            idx = order.index(nxt)
            failed = any(done.get(k, "").startswith("err") for k in order[:idx])
            # ElevenLabs/Edge لهم 4 ثواني قبل ما نطلق البديل؛ Piper فوري لو اللي قبله فشل
            wait = 0.0 if prefer_piper else EDGE_WAIT
            if failed or time.perf_counter() - t0 > wait:
                start(nxt)
                t0 = time.perf_counter()
        if len(threads) == len(order) and all(k in done for k in threads):
            return None
        time.sleep(0.05)


def camera_in_use() -> bool:
    """هل آخر تشغيل راح لسماعة الكاميرا (عشان نحسب تأخيرها)"""
    try:
        from waha_speaker import camera_speaker     # استيراد متأخر عشان مفيش دائرة
        return camera_speaker() is not None
    except Exception:  # noqa: BLE001
        return False


def _play_device(wav: Path) -> bool:
    """يشغّل wav من السماعة الافتراضية في Windows (سماعة الجهاز)."""
    try:
        import winsound
        winsound.PlaySound(str(wav), winsound.SND_FILENAME | winsound.SND_ASYNC)
        return True
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ التشغيل فشل ({e.__class__.__name__}: {e})")
        return False


def _fallback_if_camera_failed(cam, wav: Path, mark: int, failures: int):
    """يراقب بث الكاميرا في الخلفية؛ لو فشل (أو ما بعتش RESULT) يشغّل الملف من سماعة الجهاز.

    cam.play() بيرجع True بمجرد ما عملية الـ RTSP تبدأ، قبل ما نعرف نتيجة البث —
    فمن غير المراقبة ده الصوت بيضيع من الكاميرا ومن الجهاز معاً.
    """
    def watch():
        try:
            seconds = max(0.0, (wav.stat().st_size - 44) / 44100.0)   # 22050Hz 16bit mono
            deadline = time.time() + max(25.0, seconds + 10)
            while cam.busy and time.time() < deadline:
                time.sleep(0.1)
            lines = list(cam.lines)
            if len(lines) >= mark:                       # deque محدود 50 سطر → لو لفّ ما نعتمدش على الفهرس
                fresh = lines[mark:]
                accepted = any(l.startswith("RESULT") and l.endswith("accepted") for l in fresh) \
                    or any(l.startswith("DONE") for l in fresh)
                failed = any(l.startswith(("ERROR", "ABORTED", "RESULT failed")) for l in fresh)
                if failed or not accepted:
                    _play_device(wav)
            elif cam.failures > failures:
                _play_device(wav)
        except Exception:  # noqa: BLE001
            pass
    threading.Thread(target=watch, daemon=True).start()


def play(wav: Path) -> bool:
    """يشغّل wav من سماعة الجهاز (الافتراضي)، أو من الكاميرا لو ROBOT_SPEAKER=camera/auto فقط.

    أي فشل في بث الكاميرا بيرجّع الصوت تلقائيًا لسماعة الجهاز.
    """
    use_camera = os.getenv("ROBOT_SPEAKER", "pc").strip().lower() in ("camera", "auto")
    if use_camera:
        try:
            from waha_speaker import camera_speaker     # استيراد متأخر عشان مفيش دائرة
            cam = camera_speaker()
            if cam is not None:
                t0 = time.time()
                while cam.busy and time.time() - t0 < 4.0:   # لسه بتشغل جملة → استناها (تشغيل جديد بيقطع القديم)
                    time.sleep(0.05)
                if not cam.busy:
                    mark, failures = len(cam.lines), cam.failures
                    if cam.play(wav):
                        _fallback_if_camera_failed(cam, wav, mark, failures)
                        return True
        except Exception:  # noqa: BLE001
            pass
    return _play_device(wav)


class Greeter:
    """يبعّث تحية صوتية باسم الشخص المعروف — مرة كل GREET_COOLDOWN ثانية لكل اسم،
    والتحية بتتولّد في ثريد منفصل عشان مبيتأثرش بيها fps الكاميرا."""

    def __init__(self, cooldown: float = GREET_COOLDOWN, templates: list[str] | None = None):
        self.cooldown = cooldown
        self.templates = templates or TEMPLATES
        self.last: dict[str, float] = {}
        self.count: dict[str, int] = {}
        self.flash = ("", 0.0)
        self.history: list[tuple[float, str, str]] = []   # (وقت، اسم، نص)
        self.engine = "edge"        # آخر مسار توليد نجح
        self.last_error: str | None = None
        self.speaking_until = 0.0   # وقت نهاية تشغيل آخر تحية (الحوار بيستناه عشان ميقصّهوش)

    def flash_text(self) -> str:
        """نص آخر تحية لو لسه ظاهرة على الـ HUD"""
        return self.flash[0] if time.time() < self.flash[1] else ""

    def greet(self, name: str) -> str | None:
        """يرجع نص التحية لو اتنطقت (أو قيد التوليد)، أو None لو لسه في فترة الهدوء"""
        now = time.time()
        if now - self.last.get(name, -1e9) < self.cooldown:
            return None
        idx = self.count.get(name, 0) % len(self.templates)
        text = self.templates[idx].format(n=name)
        self.count[name] = idx + 1
        self.last[name] = now
        self.flash = (text, now + GREET_FLASH)
        self.history.append((now, name, text))
        threading.Thread(target=self._speak, args=(name, idx, text), daemon=True).start()
        return text

    def _speak(self, name: str, idx: int, text: str):
        wav = CACHE / f"{_safe(name)}_{idx}.wav"
        try:
            if not wav.exists():
                used = synth(text, wav, prefer_piper=(self.engine == "piper"))
                if used is None:
                    # فشل التوليد → نسمح بمحاولة تانية بعد 10 ثواني بدل انتظار الـ cooldown كله
                    self.last[name] = time.time() - self.cooldown + 10.0
                    self.last_error = "synth failed"
                    return
                self.engine = used
            play(wav)
            # سماعة الكاميرا بتاخد ~0.8ث قبل ما يبدأ الصوت (تشغيل عملية + فتح قناة RTSP) → نضيفها على المدة
            lag = 0.8 if camera_in_use() else 0.0
            self.speaking_until = time.time() + lag + max(0.0, (wav.stat().st_size - 44) / 44100.0)   # 22050Hz 16bit mono
        except Exception as e:  # noqa: BLE001
            self.last_error = f"{e.__class__.__name__}: {e}"


if __name__ == "__main__":
    import sys
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        print(__doc__)
        sys.exit(1)
    name = args[0]
    text = TEMPLATES[0].format(n=name)
    wav = CACHE / f"{_safe(name)}_test.wav"
    t0 = time.perf_counter()
    used = synth(text, wav, prefer_piper="--piper" in sys.argv)
    print(f"{'✅' if used else '❌'} «{text}» → {wav.name} via {used} in {time.perf_counter() - t0:.1f}s"
          + (f" | {wav.stat().st_size // 1024} KB" if wav.exists() else ""))
    if used and "--no-play" not in sys.argv:
        play(wav)
        time.sleep(2.5)
