"""
متابعة الصوت من مايك الكاميرا عبر ffmpeg
=========================================
الكاميرا مايك واحد، فمفيش اتجاه للصوت — اللي بنعمله: رصد "حدث صوتي" (صوت أعلى من
أرضية الضوضاء المتكيفة) ونستخدمه كإشارة للبحث: لو في صوت ومفيش وجه → الكاميرا تدور.
لو ركّبت مايك array (زي ReSpeaker) بعدين، ضيف مصدر اتجاه (azimuth) وهنا مكان integration.
"""

import glob
import math
import os
import shutil
import subprocess
import threading
import time

import numpy as np

CHUNK_MS = 100
SAMPLE_RATE = 16000
CHUNK_BYTES = SAMPLE_RATE * 2 * CHUNK_MS // 1000
EVENT_RISE_DB = 12.0      # أعلى من أرضية الضوضاء بكام ديسيبل
EVENT_MIN_DB = -50.0      # وأعلى من ده كحد أدنى مطلق
EVENT_HOLD_MS = 150       # لازم الصوت يفضل عالي المدة دي
EVENT_LINGER = 1.5        # الحدث بيفضل "صحيح" المدة دي بعد ما يهدأ
EVENT_COOLDOWN = 2.0      # أقل وقت بين حدثين


def find_ffmpeg():
    """يدور على ffmpeg: متغير FFMPEG_BIN، ثم PATH، ثم أماكن شائعة"""
    candidates = [
        os.getenv("FFMPEG_BIN"),
        shutil.which("ffmpeg"),
        r"C:\ffmpeg\bin\ffmpeg.exe",
        r"C:\Program Files\ffmpeg\bin\ffmpeg.exe",
    ]
    local = os.getenv("LOCALAPPDATA", "")
    if local:
        candidates += sorted(glob.glob(os.path.join(local, "hermes", "tools", "ffmpeg*", "bin", "ffmpeg.exe")))
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    return None


class AudioMonitor:
    def __init__(self, rtsp_url, ffmpeg=None):
        self.url = rtsp_url
        self.ffmpeg = ffmpeg or find_ffmpeg()
        self.available = self.ffmpeg is not None
        self.running = True
        self.level_db = -90.0     # مستوى الصوت الآن (dBFS)
        self.noise_db = -60.0     # أرضية الضوضاء المتكيفة
        self.event = False        # حدث صوتي شغال دلوقتي
        self.events = 0           # عدد الأحداث من بدء التشغيل
        self._above_since = None
        self._event_until = 0.0
        self._next_allowed = 0.0
        self.proc = None
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _loop(self):
        if not self.available:
            return
        cmd = [
            self.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
            "-rtsp_transport", "tcp", "-fflags", "nobuffer", "-flags", "low_delay",
            "-i", self.url, "-vn", "-acodec", "pcm_s16le", "-ar", str(SAMPLE_RATE),
            "-ac", "1", "-f", "s16le", "pipe:1",
        ]
        while self.running:
            self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            self._above_since = None
            while self.running:
                buf = self.proc.stdout.read(CHUNK_BYTES)
                if not buf:
                    break
                samples = np.frombuffer(buf, dtype=np.int16).astype(np.float32)
                rms = float(np.sqrt(np.mean(samples ** 2))) + 1e-9
                db = 20 * math.log10(rms / 32768.0)
                self._update(db)
            try:
                self.proc.kill()
            except Exception:  # noqa: BLE001
                pass
            if self.running:
                time.sleep(1.0)   # البث قطع → إعادة الاتصال

    def _update(self, db):
        now = time.monotonic()
        self.level_db = db
        # أرضية الضوضاء: بتتبع أي صوت مش "عالي" بسرعة (فوق أو تحت)؛ الصوت العالي مش بيرفعها إلا بالراحة
        loud = db > max(self.noise_db + EVENT_RISE_DB, EVENT_MIN_DB)
        if not loud:
            self.noise_db = 0.85 * self.noise_db + 0.15 * db
        else:
            self.noise_db = 0.995 * self.noise_db + 0.005 * db
        if loud:
            self._above_since = self._above_since or now
            if (now - self._above_since) * 1000 >= EVENT_HOLD_MS and now >= self._next_allowed:
                self._event_until = now + EVENT_LINGER
                self._next_allowed = now + EVENT_COOLDOWN
                if not self.event:
                    self.events += 1
        else:
            self._above_since = None
        self.event = now < self._event_until

    def stop(self):
        self.running = False
        if self.proc:
            try:
                self.proc.kill()
            except Exception:  # noqa: BLE001
                pass
