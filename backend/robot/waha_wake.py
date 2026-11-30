"""كلمة النداء «بر» — سامع في الخلفية من مايك الجهاز، ولو سمع الاسم يفتح حوار مع اللي قدام الكاميرا
================================================================================================
بيستخدم نفس Whisper المحلي بتاع waha_ask (محمّل مرة واحدة). بيشتغل في ثريد منفصل عشان حلقة الكاميرا
ماتقفش، وبيسكت لحد ما الروبوت يخلص كلامه أو المايك يبقى مشغول بسؤال الاسم.
"""
from __future__ import annotations

import os
import re
import threading
import time

import numpy as np

from waha_ask import _norm, find_mic, record, transcribe

# صيغ مختلفة ممكن Whisper يطلعها لكلمة «بر» (النطق المصري)
WAKE_TOKENS = {t.strip() for t in os.getenv("ROBOT_WAKE_WORDS", "بر,بار,برر,برو,بره,bar,barr,bare").split(",") if t.strip()}
_ARabic = re.compile(r"[\u0600-\u06FFa-zA-Z]+")


def is_wake(text: str | None) -> bool:
    if not text:
        return False
    for raw in _ARabic.findall(text):
        w = _norm(raw).replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
        if w in WAKE_TOKENS:
            return True
    return False


class WakeWord:
    """سامع مستمر للاسم؛ عند الاكتشاف بينادي on_trigger(name)."""

    def __init__(self, sd=None, on_trigger=None, name_fn=None, busy_fn=None, on_speech=None,
                 chunk: float = 1.8, cooldown: float = 6.0, log=print):
        self.sd = sd if sd is not None else find_mic()[0]
        self.on_trigger = on_trigger
        self.name_fn = name_fn
        self.busy_fn = busy_fn
        self.on_speech = on_speech       # أي كلام مش «بر» — للأوامر المباشرة وللّف 360°
        self.speech_cooldown = 1.5
        self._last_speech = 0.0
        self.chunk = chunk
        self.cooldown = cooldown
        self.log = log
        self.available = self.sd is not None
        self.reason = "" if self.available else "مايك مش متاح"
        self.running = False
        self.status = ""
        self.hits = 0

    def start(self):
        if not self.available or self.running:
            return False
        self.running = True
        threading.Thread(target=self._loop, daemon=True, name="wake-word").start()
        return True

    def stop(self):
        self.running = False

    def _busy(self) -> bool:
        try:
            return bool(self.busy_fn()) if self.busy_fn else False
        except Exception:  # noqa: BLE001
            return False

    def _loop(self):
        last = 0.0
        while self.running:
            if self._busy():
                time.sleep(0.15)
                continue
            audio = record(self.chunk, self.sd)
            if audio is None or float(np.abs(audio).max()) < 0.018:
                time.sleep(0.25)      # المايك محجوز/فاضي — متلفّش في لوحة مفتوحة
                continue
            try:
                text = transcribe(audio).strip()
            except Exception:  # noqa: BLE001
                continue
            now = time.time()
            if not is_wake(text):
                if self.on_speech is not None and text and now - self._last_speech >= self.speech_cooldown:
                    self._last_speech = now
                    try:
                        self.on_speech(text)
                    except Exception as e:  # noqa: BLE001
                        self.log(f"⚠️ أمر صوتي فشل ({e.__class__.__name__}: {e})")
                continue
            if now - last < self.cooldown:
                continue
            last = now
            self.hits += 1
            self.status = "👂 سمعت «بر»"
            self.log(f"👂 سمعت «{text}» → كلمة النداء «بر» — بفتح الحوار")
            if self.on_trigger is not None:
                try:
                    name = self.name_fn() if self.name_fn else None
                    self.on_trigger(name or "الضيف")
                except Exception as e:  # noqa: BLE001
                    self.log(f"⚠️ فتح الحوار بالاسم فشل ({e.__class__.__name__}: {e})")
            time.sleep(1.0)     # خلّي الجملة الافتتاحية تبدأ قبل ما نسمع تاني


if __name__ == "__main__":
    print("قول «بر» ... (Ctrl+C للخروج)")
    w = WakeWord(on_trigger=lambda name: print(f"✅ ناديتني! حوار مع {name}", flush=True))
    w.start()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        w.stop()
