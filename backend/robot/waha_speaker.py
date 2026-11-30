"""مخرج الصوت — سماعة الكاميرا أو سماعة الجهاز
=================================================
الروبوت لما يتكلم (تحية / حوار / سؤال الاسم) الصوت يطلع من **سماعة كاميرا EZVIZ** بدل سماعة الكمبيوتر.

طريقان لسماعة الكاميرا (`--talk-backend`):
  rtsp      → `waha_talk.py`: قناة ONVIF backchannel على RTSP (بورت 554) — بايثون عادي 64-bit، من غير أي SDK.
              **مجرّب على الكاميرا الحقيقية 2026-11-29: PCMU/TCP هو اللي بيطلّع صوت** (UDP وPCMA دوشة بس).
  hcnetsdk  → `camera_talk.py`: HCNetSDK Voice Talk (بورت 8000) — محتاج HCNetSDK.dll (برنامج EZVIZ Studio) وبايثون 32-bit.
  auto      → rtsp الأول، لو الكاميرا مش بتدعمه → hcnetsdk.

لو الكاميرا مش شغالة / رفضت → `play()` في waha_tts بيرجع لسماعة الجهاز (winsound) تلقائيًا، فالكلام مبيتقطعش.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

HERE = Path(__file__).resolve().parent
PY = sys.executable                                                          # نفس بايثون العملية الأم (rtsp)
PY32 = os.getenv("WAHA_PY32", r"C:\Users\WAHA\AppData\Local\Programs\Python\Python311-32\python.exe")
HELPER_RTSP = HERE / "waha_talk.py"      # المكتبة المجربة (camera_talk_rtsp.py القديم بيفشل مع SDP الكاميرا الحقيقية)
HELPER_SDK = HERE / "camera_talk.py"
SDK_DIR = os.getenv("HCNETSDK_DIR", r"C:\Program Files (x86)\Ezviz Studio")


class CameraSpeaker:
    """سماعة الكاميرا — rtsp (عملية لكل تشغيل) أو hcnetsdk (عملية 32-bit دايمة بتستقبل أوامر على stdin)"""

    def __init__(self, host: str, user: str = "admin", password: str = "", port: int = 8000, rtsp_port: int = 554,
                 channel: int = 1, codec: str = "auto", backend: str = "auto", log=print):
        self.host, self.user, self.password, self.port = host, user, password, port
        self.rtsp_port, self.channel, self.want_codec = rtsp_port, channel, codec
        self.want_backend = backend
        self.backend: str | None = None
        self.log = log
        self.proc: subprocess.Popen | None = None
        self.available = False
        self.reason = ""
        self.codec = ""
        self.mode = ""
        self.busy = False                 # في ملف بيتشغل دلوقتي
        self.playing = ""                 # اسم آخر ملف اتشغل
        self.failures = 0                 # إخفاقات متتالية (2 → نعتبر السماعة راحت)
        self.lines: deque[str] = deque(maxlen=50)
        self._lock = threading.Lock()
        self._ready = threading.Event()

    # ---- تشغيل ----
    def start(self, timeout: float = 30.0) -> bool:
        """يتأكد إن سماعة الكاميرا متاحة ويجهّزها. يرجّع True لو جاهزة"""
        reasons = []
        if self.want_backend in ("auto", "rtsp"):
            try:
                sys.path.insert(0, str(HERE))
                import waha_talk as T           # noqa: PLC0415
                want = {"u": "PCMU", "a": "PCMA"}.get(self.want_codec, self.want_codec)
                ok, info = T.probe_backchannel(self.host, self.rtsp_port, want if want != "auto" else "PCMU",
                                               bind=T.lan_bind_ip(self.host), timeout=6.0, log=lambda *a: None)
            except Exception as e:  # noqa: BLE001
                ok, info = False, f"{e.__class__.__name__}: {e}"
            if ok:
                self.backend, self.codec = "rtsp", info.split()[0]
                self.mode = f"RTSP backchannel {info}"
                self.available = True
                return True
            reasons.append(f"rtsp: {info}")
        if self.want_backend in ("auto", "hcnetsdk"):
            if not Path(PY32).exists():
                reasons.append(f"hcnetsdk: بايثون 32-bit مش موجود: {PY32}")
            elif not Path(SDK_DIR, "HCNetSDK.dll").exists():
                reasons.append(f"hcnetsdk: HCNetSDK.dll مش موجود: {SDK_DIR}")
            else:
                return self._start_sdk(timeout)
        self.reason = " | ".join(reasons) or "مفيش طريقة متاحة"
        return False

    def _start_sdk(self, timeout: float) -> bool:
        args = [PY32, str(HELPER_SDK), "--host", self.host, "--user", self.user, "--pass", self.password,
                "--port", str(self.port), "--channel", str(self.channel), "--codec", self.want_codec, "--sdk-dir", SDK_DIR]
        try:
            self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                         text=True, encoding="utf-8", errors="replace", bufsize=1,
                                         creationflags=subprocess.CREATE_NO_WINDOW)
        except Exception as e:  # noqa: BLE001
            self.reason = f"تشغيل camera_talk فشل ({e.__class__.__name__}: {e})"
            return False
        self.backend = "hcnetsdk"
        threading.Thread(target=self._reader_sdk, daemon=True).start()
        if not self._ready.wait(timeout):
            self.reason = "مهلة تسجيل الدخول للكاميرا (الكاميرا معلّقة؟)"
            self.close()
            return False
        return self.available

    def _reader_sdk(self):
        assert self.proc is not None and self.proc.stdout is not None
        for raw in self.proc.stdout:
            line = raw.strip()
            if not line:
                continue
            with self._lock:
                self.lines.append(line)
            tag, _, rest = line.partition(" ")
            if tag == "READY":
                self.codec, _, self.mode = rest.partition(" ")
                self.available = True
                self._ready.set()
            elif tag in ("LOGIN", "TALK", "AUDIO", "INIT"):
                self.log(f"🔊 الكاميرا: {line}")
            elif tag == "PLAYING":
                self.busy, self.playing = True, rest
            elif tag in ("DONE", "ABORTED"):
                self.busy = False
            elif tag == "ERROR":
                if not self.available:
                    self.reason = rest
                else:
                    self.log(f"⚠️ سماعة الكاميرا: {line}")
                self._ready.set()
            elif tag == "BYE":
                break
        self.available, self.busy = False, False
        self.reason = self.reason or "عملية camera_talk قفلت"
        self._ready.set()

    # ---- استخدام ----
    def _send(self, line: str) -> bool:
        if not (self.available and self.proc and self.proc.poll() is None):
            return False
        try:
            assert self.proc.stdin is not None
            self.proc.stdin.write(line + "\n")
            self.proc.stdin.flush()
            return True
        except Exception as e:  # noqa: BLE001
            self.reason = f"الكتابة لـ camera_talk فشلت ({e.__class__.__name__})"
            self.available = False
            return False

    def play(self, wav) -> bool:
        """يشغّل wav على سماعة الكاميرا (غير متزامن). لو مشغول بملف تاني → False"""
        if not self.available or self.busy:
            return False
        if self.backend == "hcnetsdk":
            return self._send(f"PLAY {Path(wav)}")
        return self._play_rtsp(wav)

    def _play_rtsp(self, wav) -> bool:
        codec = {"u": "PCMU", "a": "PCMA"}.get(self.want_codec, self.want_codec)
        if codec == "auto" and self.codec:
            codec = self.codec                      # اللي اكتشفناه في الـ probe
        args = [PY, str(HELPER_RTSP), "--host", self.host, "--port", str(self.rtsp_port), "--codec", codec, "--wav", str(wav)]
        try:
            self.proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                         encoding="utf-8", errors="replace", bufsize=1,
                                         creationflags=subprocess.CREATE_NO_WINDOW)
        except Exception as e:  # noqa: BLE001
            self.reason = f"تشغيل camera_talk_rtsp فشل ({e.__class__.__name__}: {e})"
            self.available = False
            return False
        self.busy, self.playing = True, Path(wav).name
        threading.Thread(target=self._reader_rtsp, daemon=True).start()
        return True

    def _reader_rtsp(self):
        assert self.proc is not None and self.proc.stdout is not None
        ok = False
        for raw in self.proc.stdout:
            line = raw.strip()
            if not line:
                continue
            with self._lock:
                self.lines.append(line)
            if line.startswith("PLAYING"):
                self.log(f"🔊 الكاميرا: {line}")
            elif line.startswith("RESULT"):
                ok = line.endswith("accepted")
            elif line.startswith(("DESCRIBE", "SETUP", "PLAY ", "NO ", "WARN")):
                self.log(f"⚠️ سماعة الكاميرا: {line}")
            elif line.startswith("ERROR"):
                self.reason = line[6:].strip()
                self.log(f"⚠️ سماعة الكاميرا: {line}")
        self.proc.wait()
        self.busy = False
        self.failures = 0 if ok else self.failures + 1
        if self.failures >= 2:
            self.available = False
            self.log(f"⚠️ سماعة الكاميرا: بطلت تستجيب ({self.reason}) → الصوت من سماعة الجهاز")

    def stop(self):
        if self.backend == "hcnetsdk":
            self._send("STOP")
        elif self.proc is not None and self.proc.poll() is None:
            self.proc.kill()

    def close(self):
        if self.proc is None:
            return
        try:
            if self.proc.poll() is None:
                if self.backend == "hcnetsdk":
                    self._send("QUIT")
                    try:
                        self.proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        self.proc.kill()
                else:
                    self.proc.kill()
                    self.proc.wait(timeout=3)
        finally:
            self.available = False
            self.busy = False
            self.proc = None


# ---------------------------------------------------------------------------
#  المخرج الحالي (بتستخدمه waha_tts.play)
# ---------------------------------------------------------------------------
_camera: CameraSpeaker | None = None


def set_camera_speaker(sp: CameraSpeaker | None):
    global _camera
    _camera = sp


def camera_speaker() -> CameraSpeaker | None:
    return _camera if (_camera is not None and _camera.available) else None


def wav_duration(wav) -> float:
    """مدة ملف wav بالثواني (من الهيدر)"""
    import wave
    try:
        with wave.open(str(wav), "rb") as w:
            return w.getnframes() / float(w.getframerate() or 1)
    except Exception:  # noqa: BLE001
        return 0.0
