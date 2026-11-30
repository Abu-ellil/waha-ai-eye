"""تكلم من سماعة كاميرا EZVIZ — HCNetSDK Voice Talk (يعيش في عملية بايثون 32-bit)
==============================================================================
HCNetSDK.dll بتاع EZVIZ Studio (Program Files (x86)) معمول 32-bit، فالملف ده لازم يتشغل
ببايثون 32-bit (Python311-32) ويستقبل أوامر نصية من العملية الأم (64-bit) عبر stdin:

  PLAY <wav>      → يحوّل الـ wav (أي تردد، مونو) لـ PCM 8kHz → G.711 (نوع الكاميرا) ويبعتله
                    بإيقاع زمني حقيقي (160 بايت كل 20ms). يطبع PLAYING ثم DONE (أو ABORTED مع STOP)
  STOP            → يقطع التشغيل الحالي
  PING            → PONG
  QUIT            → يقفل القناة والجلسة ويخرج

_stdout_: READY <codec> بعد ما يسجّل دخول ويفتح قناة الصوت؛ ERROR <رسالة> عند أي فشل.
بيانات صوت الكاميرا اللي بترجع (Callback) بتتجاهل — إحنا بنبعت بس.

من السطر (اختبار مباشر):  py32 camera_talk.py --host 192.168.1.7 --pass <كود> --wav file.wav
"""
from __future__ import annotations

import argparse
import audioop
import os
import struct
import sys
import threading
import time
import wave

import ctypes
from ctypes import wintypes

SDK_DIR_DEFAULT = r"C:\Program Files (x86)\Ezviz Studio"
LOG_DIR_DEFAULT = r"D:\WAHA_ROBOT\sdk_log"
SAMPLE_RATE = 8000
FRAME_BYTES = 160                 # 20ms من G.711 8kHz
FRAME_SEC = FRAME_BYTES / SAMPLE_RATE


def log(msg: str):
    print(msg, flush=True)


# ---------------------------------------------------------------------------
#  التركيبات (Structures) زي ما هي في HCNetSDK.h — محاذاة MSVC الافتراضية
# ---------------------------------------------------------------------------
class NET_DVR_LOCAL_SDK_PATH(ctypes.Structure):
    _fields_ = [("sPath", ctypes.c_char * 256), ("byRes", ctypes.c_ubyte * 128)]


class NET_DVR_LOCAL_TALK_MODE_CFG(ctypes.Structure):
    _fields_ = [("byTalkMode", ctypes.c_ubyte), ("byRes", ctypes.c_ubyte * 127)]


LOGIN_CB = ctypes.WINFUNCTYPE(None, ctypes.c_int32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p)


@LOGIN_CB
def _login_result_cb(user_id, result, dev_info, user):
    pass


class NET_DVR_USER_LOGIN_INFO(ctypes.Structure):
    """HCNetSDK.h الحديث — 400 بايت على 32-bit (النسخة القديمة كان فيها dwLoginMode بدل callback)"""
    _fields_ = [("sDeviceAddress", ctypes.c_char * 129),
                ("byUseTransport", ctypes.c_ubyte),
                ("wPort", ctypes.c_ushort),
                ("sUserName", ctypes.c_char * 64),
                ("sPassword", ctypes.c_char * 64),
                ("cbLoginResult", LOGIN_CB),
                ("pUser", ctypes.c_void_p),
                ("bUseAsynLogin", ctypes.c_uint32),
                ("byProxyType", ctypes.c_ubyte),
                ("byUseUTCTime", ctypes.c_ubyte),
                ("byLoginMode", ctypes.c_ubyte),
                ("byHttps", ctypes.c_ubyte),
                ("iProxyID", ctypes.c_int32),
                ("byRes3", ctypes.c_ubyte * 119)]


VOICE_CB = ctypes.WINFUNCTYPE(None, ctypes.c_int32, ctypes.c_char_p, ctypes.c_uint32, ctypes.c_ubyte, ctypes.c_void_p)


@VOICE_CB
def _voice_data_cb(handle, buf, size, flag, user):
    pass                                            # صوت الكاميرا الوارد — مش محتاجينه


# ---------------------------------------------------------------------------
class CameraTalk:
    def __init__(self, host: str, user: str, password: str, port: int = 8000, channel: int = 1,
                 codec: str = "auto", sdk_dir: str = SDK_DIR_DEFAULT, log_dir: str = LOG_DIR_DEFAULT):
        self.host, self.user, self.password, self.port, self.channel = host, user, password, port, channel
        self.want_codec = codec
        self.codec: str | None = None
        self.user_id = -1
        self.talk = -1
        self.mode = ""
        self.stop_evt = threading.Event()
        self.abort_evt = threading.Event()
        self.worker: threading.Thread | None = None
        self.sdk = None
        self.sdk_dir = sdk_dir
        self.log_dir = log_dir

    # ---- SDK ----
    def _err(self) -> str:
        try:
            code = ctypes.c_int32(self.sdk.NET_DVR_GetLastError())
            self.sdk.NET_DVR_GetErrorMsg.argtypes = [ctypes.POINTER(ctypes.c_int32)]
            self.sdk.NET_DVR_GetErrorMsg.restype = ctypes.c_char_p
            msg = self.sdk.NET_DVR_GetErrorMsg(ctypes.byref(code))
            text = msg.decode("utf-8", "replace") if msg else ""
            return f"SDK error {code.value}" + (f" ({text})" if text else "")
        except Exception:  # noqa: BLE001
            return "SDK error ?"

    def load(self):
        os.makedirs(self.log_dir, exist_ok=True)
        os.chdir(self.log_dir)                      # ملفات لوج الـ SDK تروح هنا مش في فولدر المشروع
        os.add_dll_directory(self.sdk_dir)
        self.sdk = ctypes.WinDLL(os.path.join(self.sdk_dir, "HCNetSDK.dll"))
        sdk = self.sdk
        sdk.NET_DVR_Init.restype = wintypes.BOOL
        sdk.NET_DVR_SetConnectTime.argtypes = [wintypes.DWORD, wintypes.DWORD]
        sdk.NET_DVR_SetReconnect.argtypes = [wintypes.DWORD, wintypes.BOOL]
        sdk.NET_DVR_SetLogToFile.argtypes = [wintypes.LONG, ctypes.c_char_p]
        if hasattr(sdk, "NET_DVR_SetLogToFile"):
            sdk.NET_DVR_SetLogToFile(1, self.log_dir.encode("utf-8"))
        sdk.NET_DVR_Login_V40.argtypes = [ctypes.POINTER(NET_DVR_USER_LOGIN_INFO), ctypes.c_void_p, ctypes.POINTER(ctypes.c_int32)]
        sdk.NET_DVR_Login_V40.restype = ctypes.c_int32
        sdk.NET_DVR_Logout.argtypes = [ctypes.c_int32]
        sdk.NET_DVR_GetCurrentAudioCompress.argtypes = [ctypes.c_int32, ctypes.c_void_p]
        sdk.NET_DVR_StartVoiceCom_MR_V30.argtypes = [ctypes.c_int32, wintypes.DWORD, VOICE_CB, ctypes.c_void_p]
        sdk.NET_DVR_StartVoiceCom_MR_V30.restype = ctypes.c_int32
        sdk.NET_DVR_StartVoiceCom_V30.argtypes = [ctypes.c_int32, wintypes.DWORD, wintypes.BOOL, VOICE_CB, ctypes.c_void_p]
        sdk.NET_DVR_StartVoiceCom_V30.restype = ctypes.c_int32
        sdk.NET_DVR_VoiceComSendData.argtypes = [ctypes.c_int32, ctypes.c_char_p, wintypes.DWORD]
        sdk.NET_DVR_VoiceComSendData.restype = wintypes.BOOL
        sdk.NET_DVR_StopVoiceCom.argtypes = [ctypes.c_int32]
        sdk.NET_DVR_StopVoiceCom.restype = wintypes.BOOL
        sdk.NET_DVR_GetLastError.restype = wintypes.DWORD
        sdk.NET_DVR_Cleanup.restype = wintypes.BOOL
        sdk.NET_DVR_SetSDKLocalCfg.argtypes = [ctypes.c_int32, ctypes.c_void_p]
        sdk.NET_DVR_SetSDKInitCfg.argtypes = [ctypes.c_int32, ctypes.c_void_p]
        # HCNetSDKCom مش جنب python.exe → لازم نقول للـ SDK فين مكوناته (不然 Login_V40 يفشل بـ error 41)
        path = NET_DVR_LOCAL_SDK_PATH()
        path.sPath = os.path.join(self.sdk_dir, "HCNetSDKCom").encode("utf-8")
        if not sdk.NET_DVR_SetSDKInitCfg(2, ctypes.byref(path)):   # NET_SDK_INIT_CFG_SDK_PATH
            log(f"WARN SetSDKInitCfg(path) فشل: {self._err()}")
        talk_cfg = NET_DVR_LOCAL_TALK_MODE_CFG()
        talk_cfg.byTalkMode = 1                 # Windows API mode — مش محتاجين AudioIntercom/OpenAL
        if not sdk.NET_DVR_SetSDKLocalCfg(5, ctypes.byref(talk_cfg)):   # NET_SDK_LOCAL_CFG_TYPE_TALK_MODE
            log(f"WARN SetSDKLocalCfg(talk) فشل: {self._err()}")
        if not sdk.NET_DVR_Init():
            raise RuntimeError("NET_DVR_Init فشل")
        log(f"INIT ok sdk_ver={sdk.NET_DVR_GetSDKVersion():08x}")   # الـ SDK اتحمّل
        for dll in ("HCCoreDevCfg.dll", "HCGeneralCfgMgr.dll", "HCPreview.dll", "HCVoiceTalk.dll",
                    "AnalyzeData.dll", "StreamTransClient.dll", "SystemTransform.dll", "AudioIntercom.dll"):
            try:
                ctypes.WinDLL(os.path.join(self.sdk_dir, "HCNetSDKCom", dll))
            except Exception as e:  # noqa: BLE001
                log(f"WARN تحميل {dll}: {e.__class__.__name__}")
        sdk.NET_DVR_SetConnectTime(3000, 3)
        sdk.NET_DVR_SetReconnect(10000, True)

    def login(self):
        info = NET_DVR_USER_LOGIN_INFO()
        info.sDeviceAddress = self.host.encode("utf-8")[:128]
        info.byUseTransport = 0
        info.wPort = self.port
        info.sUserName = self.user.encode("utf-8")[:63]
        info.sPassword = self.password.encode("utf-8")[:63]
        info.cbLoginResult = _login_result_cb
        info.pUser = None
        info.bUseAsynLogin = 0                    # تسجيل دخول متزامن (الـ callback مش مستخدم)
        info.byProxyType = 0                      # من غير بروكسي
        info.byUseUTCTime = 0
        info.byLoginMode = 0                      # 0 = بروتوكول SDK الخاص (زي pyezvizapi)
        info.byHttps = 0
        info.iProxyID = 0
        dev = ctypes.create_string_buffer(512)
        uid = ctypes.c_int32(-1)
        self.user_id = self.sdk.NET_DVR_Login_V40(ctypes.byref(info), dev, ctypes.byref(uid))
        if self.user_id < 0:
            raise RuntimeError(f"Login_V40 فشل: {self._err()}")
        serial = bytes(dev.raw[:48]).split(b"\x00")[0].decode("ascii", "replace")
        log(f"LOGIN ok user_id={self.user_id} serial={serial}")

    def _device_codec(self) -> str:
        buf = ctypes.create_string_buffer(64)
        struct.pack_into("<I", buf, 0, 64)
        if self.sdk.NET_DVR_GetCurrentAudioCompress(self.user_id, buf):
            enc = buf.raw[4]
            name = {0: "g722", 1: "u", 2: "a"}.get(enc, f"?{enc}")
            log(f"AUDIO enc_type={enc} ({name})")
            return name
        log(f"AUDIO GetCurrentAudioCompress فشل: {self._err()}")
        return ""

    def open_talk(self):
        found = self._device_codec()
        codec = self.want_codec if self.want_codec != "auto" else (found if found in ("a", "u") else "a")
        self.codec = codec
        if codec not in ("a", "u"):
            raise RuntimeError(f"نوع صوت الكاميرا {codec} مش مدعوم (محتاجين G.711 A أو U)")
        self.talk = self.sdk.NET_DVR_StartVoiceCom_MR_V30(self.user_id, self.channel, _voice_data_cb, None)
        self.mode = "MR_V30"
        if self.talk < 0:
            e1 = self._err()
            self.talk = self.sdk.NET_DVR_StartVoiceCom_V30(self.user_id, self.channel, 0, _voice_data_cb, None)
            self.mode = "V30"
            if self.talk < 0:
                raise RuntimeError(f"فتح قناة الصوت فشل (MR_V30: {e1}; V30: {self._err()})")
        log(f"TALK open handle={self.talk} mode={self.mode} codec=G711{codec.upper()}")

    def close(self):
        try:
            if self.talk >= 0:
                self.sdk.NET_DVR_StopVoiceCom(self.talk)
            if self.user_id >= 0:
                self.sdk.NET_DVR_Logout(self.user_id)
        finally:
            try:
                self.sdk.NET_DVR_Cleanup()
            except Exception:  # noqa: BLE001
                pass

    # ---- الصوت ----
    @staticmethod
    def load_pcm16(wav_path: str) -> tuple[bytes, int]:
        with wave.open(wav_path, "rb") as w:
            ch, sw, sr, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
            raw = w.readframes(n)
        if sw == 1:
            raw = audioop.bias(audioop.lin2lin(raw, 1, 2), 2, -128)
        elif sw == 3:
            raw = b"".join(raw[i:i + 3] + b"\x00" for i in range(0, len(raw), 3))   # 24→32 ثم ناخد 16
            raw = audioop.lin2lin(raw, 4, 2)
        elif sw != 2:
            raise RuntimeError(f"عرض عينة مش مدعوم: {sw * 8} bit")
        if ch == 2:
            raw = audioop.tomono(raw, 2, 0.5, 0.5)
        elif ch > 2:
            raw = audioop.tomono(raw, 2, 1.0, 0.0)
        if sr != SAMPLE_RATE:
            raw, _ = audioop.ratecv(raw, 2, 1, sr, SAMPLE_RATE, None)
        raw = audioop.mul(raw, 2, 1.6)                 # الكاميرا سماعتها ضعيفة → تعليه
        raw = audioop.lin2lin(raw, 2, 2)
        return raw, SAMPLE_RATE

    def play(self, wav_path: str) -> bool:
        """يشغّل ملف wav على الكاميرا بإيقاع حقيقي. يرجّع False لو اتقطع بـ STOP"""
        pcm, sr = self.load_pcm16(wav_path)
        enc = audioop.lin2alaw if self.codec == "a" else audioop.lin2ulaw
        g711 = enc(pcm, 2)
        total = len(g711) // FRAME_BYTES
        log(f"PLAYING {os.path.basename(wav_path)} {len(g711) / SAMPLE_RATE:.1f}s")
        t0 = time.perf_counter()
        ok = True
        for i in range(total):
            if self.abort_evt.is_set() or self.stop_evt.is_set():
                ok = False
                break
            chunk = g711[i * FRAME_BYTES:(i + 1) * FRAME_BYTES]
            if not self.sdk.NET_DVR_VoiceComSendData(self.talk, chunk, len(chunk)):
                log(f"WARN VoiceComSendData فشل عند فريم {i}: {self._err()}")
                time.sleep(0.05)
                continue
            # إيقاع حقيقي: كل فريم 20ms — نتأخر شوية بس لا نتقدم كتير (السماعة بتبوّظ)
            target = t0 + (i + 1) * FRAME_SEC
            delay = target - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
        # سيب tail صغير عشان آخر فريم يلعب قبل ما نرجع
        if ok:
            time.sleep(0.15)
        log(("DONE " if ok else "ABORTED ") + os.path.basename(wav_path))
        return ok


# ---------------------------------------------------------------------------
def serve(ct: CameraTalk):
    ct.stop_evt.clear()
    try:
        ct.load()
        ct.login()
        ct.open_talk()
    except Exception as e:  # noqa: BLE001
        log(f"ERROR {e.__class__.__name__}: {e}")
        try:
            ct.close()
        except Exception:  # noqa: BLE001
            pass
        return 3
    log(f"READY G711{ct.codec.upper()} {ct.mode}")
    worker = None

    def run(path):
        try:
            ct.play(path)
        except Exception as e:  # noqa: BLE001
            log(f"ERROR play {e.__class__.__name__}: {e}")
            log(f"ABORTED {os.path.basename(path)}")

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        cmd, _, arg = line.partition(" ")
        if cmd == "PLAY":
            if worker is not None and worker.is_alive():
                log(f"BUSY {os.path.basename(arg)}")           # مش هنعمله — الأم هتستنى
                continue
            ct.abort_evt.clear()
            worker = threading.Thread(target=run, args=(arg,), daemon=True)
            worker.start()
        elif cmd == "STOP":
            ct.abort_evt.set()
        elif cmd == "PING":
            log("PONG")
        elif cmd == "QUIT":
            break
        else:
            log(f"ERROR unknown command {cmd}")
    ct.stop_evt.set()
    ct.abort_evt.set()
    if worker is not None:
        worker.join(3.0)
    ct.close()
    log("BYE")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", required=True)
    ap.add_argument("--user", default="admin")
    ap.add_argument("--pass", dest="password", required=True)
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--channel", type=int, default=1)
    ap.add_argument("--codec", default="auto", choices=["auto", "a", "u"])
    ap.add_argument("--wav", help="شغّل الملف ده واقفل (اختبار)")
    ap.add_argument("--sdk-dir", default=os.getenv("HCNETSDK_DIR", SDK_DIR_DEFAULT))
    a = ap.parse_args()
    ct = CameraTalk(a.host, a.user, a.password, a.port, a.channel, a.codec, a.sdk_dir)
    if a.wav:
        try:
            ct.load(); ct.login(); ct.open_talk()
            ct.play(a.wav)
        finally:
            ct.close()
        sys.exit(0)
    sys.exit(serve(ct))
