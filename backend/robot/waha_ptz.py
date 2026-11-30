"""
تحكم محركات الكاميرا EZVIZ CS-TY1 (Pan/Tilt) محليًا بدون سحابة
================================================================
الكاميرا Hikvision-OEM ومافيهاش ONVIF؛ المسار الوحيد للتحكم هو بورت HCNetSDK (8000)
بنفس كود التحقق بتاع RTSP. بيستخدم pyezvizapi (Python خالص، من غير DLL).

كل أمر = تسجيل دخول جديد (~150-300ms)، فالحركة بتبقى "نبضات": ابدأ → انتظر → قف.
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
except ImportError:
    PTZ_AVAILABLE = False

STOP_LATENCY = 0.15   # الوقت اللي بياخده أمر القفل لحد ما يوصل (تسجيل دخول جديد)
# كل أمر بيعمل login جديد على بورت 8000. لو بعتنا أوامر متقاربة الكاميرا ترفضها
# (HCNetSDK command-port login failed) — فبنفرض فاصل أدنى بين أي أمرين.
MIN_CMD_GAP = float(os.getenv("PTZ_MIN_CMD_GAP", "0.40"))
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
        self._last_cmd = 0.0

    def _send(self, direction, action, speed, on_sent=None, ack_timeout=1.5):
        wait = MIN_CMD_GAP - (time.time() - self._last_cmd)
        if wait > 0:
            time.sleep(wait)
        self._last_cmd = time.time()
        try:
            self.sdk.ptz_control(EzvizPtzCommand[direction], action=action, speed=speed,
                                 ack_timeout=ack_timeout, on_sent=on_sent)
            return True
        except Exception as e:  # noqa: BLE001 — أي خطأ في الشبكة/الكاميرا ميجيبش البرنامج
            self.errors += 1
            self.error = f"{type(e).__name__}: {e}"
            return False

    def move(self, direction, duration, speed=4):
        """يحرّك المحرك في اتجاه (UP/DOWN/LEFT/RIGHT) لمدة ثواني — في خيط منفصل"""
        if direction not in DIRECTIONS:
            raise ValueError(direction)
        if self.busy:
            return False
        self.busy = True
        self.last = direction

        def run():
            try:
                # لازم START و STOP يتسلسلوا: كاميرا EZVIZ بتعمل login جديد لكل أمر،
                # ولو حصل تداخل بينهم بترفض الأوامر (HCNetSDK command-port login failed).
                self._send(direction, EZVIZ_LAN_PTZ_ACTION_START, speed, ack_timeout=0.5)
                # القفل بيوصل بعد STOP_LATENCY من إرساله، فنبطّلها من مدة الحركة
                time.sleep(max(0.05, duration - STOP_LATENCY))
            finally:
                self._send(direction, EZVIZ_LAN_PTZ_ACTION_STOP, speed, ack_timeout=0.5)
                self.busy = False

        threading.Thread(target=run, daemon=True).start()
        return True

    def stop(self):
        for d in DIRECTIONS:
            self._send(d, EZVIZ_LAN_PTZ_ACTION_STOP, 4)


class LoggingPTZ:
    """بديل من غير محركات: بيطبع الأمر بس — للاختبار أو لو pyezvizapi ناقص"""
    label = "محاكاة (الأوامر بتتطبع بس) — pyezvizapi مش متسطب"
    busy = False
    errors = 0
    error = ""

    def __init__(self, *_, **__):
        pass

    def move(self, direction, duration, speed=4):
        print(f"   🎡 [PTZ] {direction} {duration:.2f}s speed={speed}", flush=True)
        return True

    def stop(self):
        pass


def make_ptz(host, password, serial, command_port=8000):
    """يرجّع كنترولر المحركات المناسب: الحقيقي لو الإمكانيات موجودة، والمحاكاة غير كده"""
    if PTZ_AVAILABLE:
        return EzvizLocalPTZ(host, password, serial, command_port)
    return LoggingPTZ()
