"""
تحكم محركات الكاميرا EZVIZ CS-TY1 (Pan/Tilt) محليًا بدون سحابة
===============================================================
الكاميرا Hikvision-OEM ومافيهاش ONVIF؛ المسار الوحيد للتحكم هو بورت HCNetSDK (8000)
بنفس كود التحقق بتاع RTSP. بيستخدم pyezvizapi (Python خالص، من غير DLL).

كل أمر = تسجيل دخول جديد (~150-300ms)، فالحركة بتبقى "نبضات": ابدأ → انتظر → قف.

تحسين السرعة: لو المتابعة طلبت نفس الاتجاه أثناء حركة شغالة، بنمدّ نفس النبضة
من غير ما نبعت START/new login — عشان كده الحركة بتفضل متصلة بدل ما تبدأ وتقف
كل شوية. أول ما الهدف يبقى في النص بنبعت STOP مرة واحدة.
لو pyezvizapi مش متسطب → LoggingPTZ بيطبع الأوامر بس (البرنامج يكمل عادي).
"""

import os
import threading
import time

try:
    from pyezvizapi.streaming.local.hcnetsdk.api import (
        HcNetSdkLanEndpoint,
        HcNetSdkPurePythonClient,
        EzvizPtzCommand,
        EZVIZ_LAN_PTZ_ACTION_START,
        EZVIZ_LAN_PTZ_ACTION_STOP,
    )
    PTZ_AVAILABLE = True
except (ImportError, AttributeError):
    PTZ_AVAILABLE = False

# كاميرا CS-TY1 بتطلب login جديد لكل أمر PTZ — إعادة استخدام الجلسة بيوصل
# الأمر بس المحرك ما بيتحركش. فبنحتفظ بطريقة الـ ptz_control الأصلية.
STOP_LATENCY = 0.15
MIN_CMD_GAP = float(os.getenv("PTZ_MIN_CMD_GAP", "0.30"))
DIRECTIONS = ("UP", "DOWN", "LEFT", "RIGHT")


class EzvizLocalPTZ:
    label = "EZVIZ local SDK (port 8000) — شغال"

    def __init__(self, host, password, serial, command_port=8000, timeout=5.0):
        self.sdk = HcNetSdkPurePythonClient(
            HcNetSdkLanEndpoint(serial=serial, host=host, command_port=command_port),
            password, timeout=timeout,
        )
        self.busy = False
        self.errors = 0
        self.error = ""
        self.last = ""
        self._last_cmd = 0.0
        self._cooldown_until = 0.0
        self._until = 0.0
        self._started = 0.0
        self._lock = threading.Lock()

    @property
    def elapsed(self) -> float:
        return time.time() - self._started if self._started else 0.0

    def _send(self, direction, action, speed, on_sent=None, ack_timeout=1.5):
        # الكاميرا بترفض الـ login المتقارب/المتكرر — نعيد المحاولة بعد مهلة بدل ما نفقد الأمر
        for attempt in range(3):
            cooldown = self._cooldown_until - time.time()
            if cooldown > 0:
                time.sleep(cooldown)
            wait = MIN_CMD_GAP - (time.time() - self._last_cmd)
            if wait > 0:
                time.sleep(wait)
            self._last_cmd = time.time()
            try:
                # كل أمر لازم login جديد — ده اللي الكاميرا بتقبله فعليًا
                self.sdk.ptz_control(EzvizPtzCommand[direction], action=action, speed=speed,
                                     ack_timeout=ack_timeout, on_sent=on_sent)
                return True
            except Exception as e:  # noqa: BLE001 — أي خطأ في الشبكة/الكاميرا ميجيبش البرنامج
                if attempt < 2:
                    time.sleep(1.0 + attempt)   # backoff قبل إعادة تسجيل الدخول
                    continue
                self.errors += 1
                self.error = f"{type(e).__name__}: {e}"
                self._cooldown_until = time.time() + 3.0   # خلّي الكاميرا تهدى شوية
                return False

    def move(self, direction, duration, speed=4):
        """يحرّك المحرك في اتجاه لمدة ثواني. لو شغال في نفس الاتجاه بنمدّه من غير login جديد."""
        if direction not in DIRECTIONS:
            raise ValueError(direction)
        now = time.time()
        with self._lock:
            if self.busy:
                if direction == self.last:
                    # نفس الاتجاه: تحديث مدة الحركة بس — مفيش START/STOP ولا login إضافي
                    self._until = max(self._until, now + max(0.05, duration))
                    return True
                return False
            self.busy = True
            self.last = direction
            self._started = now
            self._until = now + max(0.05, duration)

        def run():
            try:
                # لازم START و STOP يتسلسلوا: كاميرا EZVIZ بتعمل login جديد لكل أمر،
                # ولو حصل تداخل بينهم بترفض الأوامر (HCNetSDK command-port login failed).
                self._send(direction, EZVIZ_LAN_PTZ_ACTION_START, speed, ack_timeout=0.5)
                while time.time() < self._until:
                    time.sleep(0.05)
            finally:
                self._send(direction, EZVIZ_LAN_PTZ_ACTION_STOP, speed, ack_timeout=0.5)
                with self._lock:
                    self.busy = False

        threading.Thread(target=run, daemon=True).start()
        return True

    def release(self):
        """وقف الحركة الجارية في أقرب فرصة (أمر STOP واحد بدل أربعة)."""
        self._until = 0.0

    def stop(self):
        if self.busy:
            self.release()
            t = time.time()
            while self.busy and time.time() - t < 3.0:
                time.sleep(0.05)
        else:
            for d in DIRECTIONS:
                self._send(d, EZVIZ_LAN_PTZ_ACTION_STOP, 4)


class LoggingPTZ:
    """بديل من غير محركات: بيطبع الأمر بس — للاختبار أو لو pyezvizapi ناقص"""

    label = "محاكاة (الأوامر بتتطبع بس) — pyezvizapi مش متسطب"
    busy = False
    errors = 0
    error = ""
    last = ""
    elapsed = 0.0

    def move(self, direction, duration, speed=4):
        print(f"   🎡 [PTZ] {direction} {duration:.2f}s speed={speed}", flush=True)
        return True

    def release(self):
        pass

    def stop(self):
        pass


def make_ptz(host, password, serial, command_port=8000):
    """يرجّع كنترولر المحركات الحقيقي لو الإمكانيات موجودة، والمحاكاة غير كده"""
    if PTZ_AVAILABLE:
        return EzvizLocalPTZ(host, password, serial, command_port)
    return LoggingPTZ()
