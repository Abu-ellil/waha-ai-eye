"""الكلام من سماعة كاميرا EZVIZ CS-TY1 — عدة طرق في موديول واحد
============================================================
الكاميرا (Hikvision-OEM) مافيهاش ONVIF/ISAPI على بورت 80؛ اللي فيه فعليًا:
  • RTSP على 554 — فيه قناة رجوع (ONVIF backchannel) للاستماع لو الـ DESCRIBE اتبعت بـ Require
  • HCNetSDK على 8000 (بروتوكول Hikvision الخاص — محتاج HCNetSDK.dll من EZVIZ Studio، 32-bit)

الطرق الموجودة هنا (كل طريقة ليها رقم وكلمة — عشان نعرف مين اللي شغال):
  1  rtsp-tcp-pcmu   Backchannel عبر TCP (interleaved) بصيغة PCMU (G.711 µ-law)   — الكلمة: واحد
  2  rtsp-udp-pcmu   Backchannel عبر UDP بصيغة PCMU                               — الكلمة: اتنين
  3  rtsp-tcp-pcma   Backchannel عبر TCP بصيغة PCMA (G.711 A-law)                — الكلمة: تلاتة
  4  rtsp-record     نشر RTSP كامل (ANNOUNCE → SETUP → RECORD) زي ffmpeg -f rtsp — الكلمة: أربعة
  5  hcnetsdk-dll    Voice Talk عبر HCNetSDK.dll (بايثون 32-bit + camera_talk.py) — الكلمة: خمسة

كل الطرق بتستخدم socket مربوط بعنوان الـ LAN (`lan_bind_ip`) عشان تتجاوز أي VPN/TUN
(Karing بيعمل اتصال وهمي "ناجح" لأي بورت ثم بيقفل من غير بيانات).

بيانات الدخول بتتقري وقت التشغيل من face_recognition_live.py (متتطبعش أبدًا).
"""
from __future__ import annotations

import hashlib
import math
import os
import re
import socket
import struct
import subprocess
import sys
import threading
import time
import wave
from dataclasses import dataclass, asdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_HOST = "192.168.1.7"
DEFAULT_PORT = 554
DEFAULT_PATH = "/h264/ch1/main/av_stream"
BACKCHANNEL = "www.onvif.org/ver20/backchannel"
SR = 8000                       # G.711
FRAME = 160                     # 20ms من PCMU/PCMA 8kHz
PT_PCMU, PT_PCMA = 0, 8
USER_AGENT = "waha-talk/2.0"


# ----------------------------------------------------------------------------
#  بيانات الكاميرا
# ----------------------------------------------------------------------------
def camera_settings() -> tuple[str, str, str]:
    """(host, code, serial) — من البيئة، أو config.py (WAHA AI EYE)، أو face_recognition_live.py — من غير طباعة"""
    host = os.getenv("EZVIZ_IP")
    code = os.getenv("EZVIZ_CODE")
    cfg: dict[str, str] = {}
    try:                                   # WAHA AI EYE: backend/robot/config.py (بيقرأ .env كمان)
        import config as _C                # noqa: PLC0415
        cfg = {"host": _C.CAMERA_IP, "code": _C.VERIFY_CODE, "serial": _C.CAMERA_SERIAL}
    except Exception:  # noqa: BLE001
        pass
    src = HERE / "face_recognition_live.py"
    text = src.read_text(encoding="utf-8") if src.is_file() else ""
    if not host:
        m = re.search(r'CAMERA_IP\s*=\s*os\.getenv\(\s*["\']EZVIZ_IP["\']\s*,\s*["\']([^"\']+)', text)
        host = cfg.get("host") or (m.group(1) if m else "") or DEFAULT_HOST
    if not code:
        m = re.search(r'VERIFY_CODE\s*=\s*os\.getenv\(\s*["\']EZVIZ_CODE["\']\s*,\s*["\']([^"\']+)', text)
        code = cfg.get("code") or (m.group(1) if m else "")
        if not code:
            raise RuntimeError("كود التحقق مش موجود (EZVIZ_CODE أو VERIFY_CODE في face_recognition_live.py / config.py)")
    serial = os.getenv("EZVIZ_SERIAL", "")
    if not serial:
        m = re.search(r'CAMERA_SERIAL\s*=\s*os\.getenv\(\s*["\']EZVIZ_SERIAL["\']\s*,\s*["\']([^"\']+)', text)
        serial = cfg.get("serial") or (m.group(1) if m else "")
    return host, code, serial


def _local_ipv4s() -> list[tuple[str, str]]:
    """[(ip, mask)] من ipconfig — عشان نختار كارت الشبكة اللي على نفس شبكة الكاميرا"""
    try:
        out = subprocess.run(["ipconfig", "-all"], capture_output=True, text=True, timeout=8,
                             encoding="utf-8", errors="replace").stdout
    except Exception:  # noqa: BLE001
        return []
    ips = []
    adapter_ip = adapter_mask = None
    for ln in out.splitlines():
        s = ln.strip()
        m = re.match(r"IPv4 Address[^:]*:\s*(\d+\.\d+\.\d+\.\d+)", s)
        if m:
            adapter_ip = m.group(1)
        m = re.match(r"(?:Subnet Mask|IPv4 Subnet Mask|Netmask)[^:]*:\s*(\d+\.\d+\.\d+\.\d+)", s)
        if m:
            adapter_mask = m.group(1)
            if adapter_ip:
                ips.append((adapter_ip, adapter_mask))
                adapter_ip = None
    return ips


def _ip2int(ip: str) -> int:
    return struct.unpack(">I", socket.inet_aton(ip))[0]


def lan_bind_ip(host: str) -> str | None:
    """عنوان الـ IP المحلي على نفس شبكة الكاميرا (عشان نربط الـ socket بيه ونتجاوز الـ TUN).
    WAHA_BIND_IP=0 يلغي الربط."""
    env = os.getenv("WAHA_BIND_IP")
    if env is not None:
        return None if env in ("0", "", "no") else env
    try:
        h = _ip2int(host)
    except OSError:
        return None
    best = None
    for ip, mask in _local_ipv4s():
        try:
            if (_ip2int(ip) & _ip2int(mask)) == (h & _ip2int(mask)) and not ip.startswith("169.254."):
                best = ip
                if ip.startswith("192.168.") or ip.startswith("10.") and not ip.startswith("10.20."):
                    break
        except OSError:
            continue
    if best:
        return best
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect((host, 9))
        ip = s.getsockname()[0]
        s.close()
        if ip and not ip.startswith("127."):
            return ip
    except Exception:  # noqa: BLE001
        pass
    return None


def tcp_connect(host: str, port: int, bind: str | None, timeout: float, allow_unbound: bool = False) -> socket.socket:
    """اتصال TCP مربوط بعنوان الـ LAN لو متاح — يرجّع socket مفتوح أو يرمي استثناء.
    allow_unbound=False (الافتراضي): ما بنرجعش لاتصال من غير ربط، لأن الـ TUN بيدّعي نجاح وهمي."""
    last = None
    attempts = [bind, None] if (bind and allow_unbound) else [bind]
    for b in attempts:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(timeout)
            if b:
                s.bind((b, 0))
            s.connect((host, port))
            return s
        except Exception as e:  # noqa: BLE001
            last = e
            try:
                s.close()
            except Exception:  # noqa: BLE001
                pass
    raise last or OSError("connect failed")


def rtsp_options(host: str, port: int, bind: str | None, timeout: float = 3.0) -> tuple[str, str]:
    """OPTIONS حقيقي على 554 — يرجّع (status line, Public header) — الإثبات الحقيقي إن دي كاميرا RTSP"""
    c = RtspClient(host, "", port=port, bind=bind, timeout=timeout, log=lambda *a: None)
    c.connect()
    try:
        h, status, _ = c.request("OPTIONS", f"rtsp://{host}:{port}/")
        return status.strip(), c._one(h, "public")
    finally:
        c.close()


def arp_entry(host: str) -> str | None:
    """MAC address من جدول ARP (لازم يكون موجود لو الكاميرا فعلًا على نفس الشبكة)"""
    try:
        out = subprocess.run(["arp", "-a"], capture_output=True, text=True, timeout=5).stdout
    except Exception:  # noqa: BLE001
        return None
    m = re.search(rf"(?m)^\s*{re.escape(host)}\s+([0-9a-fA-F]{{2}}(?:-[0-9a-fA-F]{{2}}){{5}})", out)
    return m.group(1) if m else None


def check_camera(host: str, bind: str | None) -> tuple[bool, list[str]]:
    """فحص الوصول للكاميرا: TCP 554/8000 مربوطين + ARP + كشف اعتراض الـ TUN"""
    notes = []
    ok = True
    mac = arp_entry(host)
    notes.append(f"ARP: {host} = {mac} (الكاميرا على الشبكة)" if mac else
                 f"ARP: مدخل {host} مش ظاهر في arp -a (مش شرط — الحكم على RTSP نفسه)")
    for port in (554, 8000):
        try:
            s = tcp_connect(host, port, bind, 2.5)
            s.close()
            if port == 554:
                st, public = rtsp_options(host, port, bind)
                notes.append(f"RTSP {port}: {st} | Public: {public or '?'}")
                if " 200 " not in st:
                    ok = False
            else:
                notes.append(f"TCP {port}: مفتوح (HCNetSDK)")
        except Exception as e:  # noqa: BLE001
            notes.append(f"TCP {port}: مقفول/مفيش رد ({type(e).__name__})")
            if port == 554:
                ok = False
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(3.0)
        s.connect((host, 554))
        s.close()
        if bind and not ok:
            notes.append("⚠️ اتصال من غير ربط بيتنجح وده مربوط بيفشل → في VPN/TUN (Karing؟) بيخطف الاتصالات؛ اقفله أو ضيف 192.168.0.0/16 كـ DIRECT")
    except Exception:  # noqa: BLE001
        pass
    return ok, notes

# ----------------------------------------------------------------------------
#  G.711 + تحويل wav (Python 3.14 مافيهوش audioop)
# ----------------------------------------------------------------------------
def _read_wav(path) -> tuple[list[int], int]:
    with wave.open(str(path), "rb") as w:
        ch, sw, sr, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        raw = w.readframes(n)
    if sw == 2:
        samples = list(struct.unpack(f"<{len(raw)//2}h", raw))
    elif sw == 1:
        samples = [(b - 128) << 8 for b in raw]
    elif sw == 3:
        samples = [struct.unpack("<i", raw[i:i+3] + b"\x00")[0] >> 8 for i in range(0, len(raw), 3)]
    else:
        raise ValueError(f"عرض عينة مش مدعوم {sw*8}")
    if ch > 1:
        samples = [sum(samples[i:i+ch]) // ch for i in range(0, len(samples), ch)]
    return samples, sr


def resample(samples: list[int], sr: int, target: int = SR) -> list[int]:
    if sr == target:
        return samples
    ratio = sr / target
    n = int(len(samples) / ratio)
    out = []
    for i in range(n):
        pos = i * ratio
        lo = int(pos)
        hi = min(lo + 1, len(samples) - 1)
        out.append(int(samples[lo] + (samples[hi] - samples[lo]) * (pos - lo)))
    return out


def ulaw_encode(s: int) -> int:
    sign = (s >> 8) & 0x80
    if sign:
        s = -s
    s = min(s + 0x84, 32635)
    expo = 7
    for mask in (0x4000, 0x2000, 0x1000, 0x800, 0x400, 0x200, 0x100):
        if s & mask:
            break
        expo -= 1
    return (~(sign | (expo << 4) | ((s >> (expo + 3)) & 0x0F))) & 0xFF


def _alaw_decode(a: int) -> int:
    """A-law → 16-bit (نفس alaw2linear بتاعة ffmpeg)"""
    a ^= 0x55
    t = a & 0x0F
    seg = (a & 0x70) >> 4
    t = (t + t + 1 + 32) << (seg + 2) if seg else (t + t + 1) << 3
    return t if (a & 0x80) else -t


def _build_alaw_table() -> bytes:
    """جدول 16-bit → A-law بأقرب مستوى، بنفس خوارزمية build_xlaw_table في ffmpeg (pcm_tablegen.h)
    → الناتج مطابق بايت-ببايت لمُرمِّز ffmpeg pcm_alaw."""
    tbl = bytearray(16384)
    j = 1
    tbl[8192] = 0xD5
    for i in range(127):
        v = (_alaw_decode(i ^ 0xD5) + _alaw_decode((i + 1) ^ 0xD5) + 4) >> 3
        while j < v:
            tbl[8192 - j] = i ^ (0xD5 ^ 0x80)
            tbl[8192 + j] = i ^ 0xD5
            j += 1
    while j < 8192:
        tbl[8192 - j] = 127 ^ (0xD5 ^ 0x80)
        tbl[8192 + j] = 127 ^ 0xD5
        j += 1
    tbl[0] = tbl[1]
    return bytes(tbl)


_ALAW_TABLE = _build_alaw_table()


def alaw_encode(s: int) -> int:
    """G.711 A-law من 16-bit — مطابق لمُرمِّز ffmpeg pcm_alaw.
    النسخة القديمة كانت بتقسم على 8 وتستخدم جدول مقاطع غلط → 99% من العينات بتطلع ضوضاء."""
    return _ALAW_TABLE[(s + 32768) >> 2]


def wav_to_g711(path, codec: str = "pcmu", gain: float = 1.6) -> bytes:
    """أي wav → G.711 8kHz بايت (مع تعليه ×gain — سماعة الكاميرا ضعيفة)"""
    samples, sr = _read_wav(path)
    samples = resample(samples, sr)
    enc = ulaw_encode if codec == "pcmu" else alaw_encode
    out = bytearray()
    for v in samples:
        v = int(v * gain)
        out.append(enc(max(-32768, min(32767, v))))
    # آخر 20ms تكملة
    while len(out) % FRAME:
        out.append(enc(0))
    return bytes(out)


def tone_g711(seconds: float, freq: int = 1000, volume: float = 0.6, codec: str = "pcmu") -> bytes:
    enc = ulaw_encode if codec == "pcmu" else alaw_encode
    return bytes(enc(int(32767 * volume * math.sin(2 * math.pi * freq * i / SR))) for i in range(int(SR * seconds)))


# ----------------------------------------------------------------------------
#  RTSP client (Digest auth + interleaved)
# ----------------------------------------------------------------------------
def _md5(s: str) -> str:
    return hashlib.md5(s.encode()).hexdigest()


def parse_sdp(sdp: bytes | str) -> dict:
    """يرجّع {session_control, tracks:[{kind, pts, rtpmaps, control, dir, fmtp}]}"""
    text = sdp.decode("utf-8", "replace") if isinstance(sdp, bytes) else sdp
    blocks = re.split(r"(?m)^(?=m=)", text)
    head = blocks[0]
    session_control = None
    m = re.search(r"(?m)^a=control:(.*)$", head)
    if m:
        session_control = m.group(1).strip()
    tracks = []
    for b in blocks[1:]:
        lines = [ln for ln in b.strip().splitlines() if ln.strip()]
        m = re.match(r"m=(\w+)\s+(\d+)\s+(\S+)\s+(.+)", lines[0])
        if not m:
            continue
        kind, _port, _proto, pts = m.groups()
        tr = {"kind": kind, "pts": pts.split(), "rtpmaps": {}, "control": None, "dir": "sendrecv", "fmtp": {}}
        for ln in lines[1:]:
            if not ln.startswith("a="):
                continue
            k, _, v = ln[2:].partition(":")
            if k == "rtpmap":
                pt, _, rest = v.partition(" ")
                tr["rtpmaps"][pt.strip()] = rest.strip()
            elif k == "control":
                tr["control"] = v.strip()
            elif k == "fmtp":
                pt, _, rest = v.partition(" ")
                tr["fmtp"][pt.strip()] = rest
            elif k in ("sendonly", "recvonly", "sendrecv", "inactive"):
                tr["dir"] = k
        tracks.append(tr)
    return {"session_control": session_control, "tracks": tracks}


def pick_backchannel(sdp: dict) -> tuple[dict | None, str]:
    """يرجّع تراك الاستماع (backchannel) من الـ SDP + سبب الاختيار"""
    audios = [t for t in sdp["tracks"] if t["kind"] == "audio"]
    if not audios:
        return None, "مفيش تراك صوت في الـ SDP"
    mic = next((t for t in audios if t["dir"] in ("recvonly", "sendrecv")), audios[0])
    back = [t for t in audios if t is not mic and t["dir"] == "sendonly"]
    if back:
        return back[0], "تراك sendonly (backchannel) موجود"
    others = [t for t in audios if t is not mic]
    if others:
        return others[-1], "مفيش sendonly صريح — بنجرب آخر تراك صوت"
    return None, "فيه تراك صوت واحد بس (المايك) — الكاميرا ما عرضتش قناة رجوع"


class RtspClient:
    def __init__(self, host: str, code: str, port: int = DEFAULT_PORT, path: str = DEFAULT_PATH,
                 user: str = "admin", bind: str | None = None, timeout: float = 6.0, log=print):
        self.host, self.port, self.path, self.user, self.code = host, port, path, user, code
        self.url = f"rtsp://{host}:{port}{path}"
        self.bind = bind
        self.timeout = timeout
        self.log = log
        self.sock: socket.socket | None = None
        self.buf = b""
        self.cseq = 0
        self.session = ""
        self.challenge: dict | None = None
        self.nc = 0

    # -- transport --
    def connect(self):
        self.sock = tcp_connect(self.host, self.port, self.bind, self.timeout)
        self.sock.settimeout(self.timeout)
        return self

    def close(self):
        try:
            if self.sock:
                self.sock.close()
        finally:
            self.sock = None

    def _fill(self):
        chunk = self.sock.recv(65536)
        if not chunk:
            raise ConnectionError("RTSP: الكاميرا قفلت الاتصال")
        self.buf += chunk

    def _skip_interleaved(self):
        while self.buf[:1] == b"$":
            while len(self.buf) < 4:
                self._fill()
            length = struct.unpack(">H", self.buf[2:4])[0]
            while len(self.buf) < 4 + length:
                self._fill()
            self.buf = self.buf[4 + length:]

    def _read_response(self):
        while True:
            self._skip_interleaved()
            idx = self.buf.find(b"\r\n\r\n")
            if idx >= 0:
                break
            self._fill()
        head = self.buf[:idx].decode("latin1")
        self.buf = self.buf[idx + 4:]
        lines = head.split("\r\n")
        status = lines[0]
        headers: dict[str, list[str]] = {}
        for ln in lines[1:]:
            k, _, v = ln.partition(":")
            if k:
                headers.setdefault(k.strip().lower(), []).append(v.strip())
        n = int(self._one(headers, "content-length", "0") or 0)
        while len(self.buf) < n:
            self._fill()
        body = self.buf[:n]
        self.buf = self.buf[n:]
        return headers, status, body

    @staticmethod
    def _one(h: dict, key: str, default: str = "") -> str:
        v = h.get(key)
        return v[0] if v else default

    def _auth_header(self, method: str, url: str) -> str:
        ch = self.challenge or {}
        realm, nonce = ch.get("realm", ""), ch.get("nonce", "")
        ha1 = _md5(f"{self.user}:{realm}:{self.code}")
        ha2 = _md5(f"{method}:{url}")
        parts = [f'username="{self.user}"', f'realm="{realm}"', f'nonce="{nonce}"', f'uri="{url}"']
        if ch.get("qop"):
            self.nc += 1
            cnonce = _md5(f"{time.time()}:{self.user}")[:16]
            resp = _md5(f"{ha1}:{nonce}:{self.nc:08x}:{cnonce}:auth:{ha2}")
            parts += [f'qop={ch["qop"]}', f"nc={self.nc:08x}", f'cnonce="{cnonce}"']
        else:
            resp = _md5(f"{ha1}:{nonce}:{ha2}")
        parts.append(f'response="{resp}"')
        if ch.get("opaque"):
            parts.append(f'opaque="{ch["opaque"]}"')
        return "Digest " + ", ".join(parts)

    def request(self, method: str, url: str, headers: dict | None = None, body: bytes = b""):
        """بتبعت الطلب، ولو رجع 401 بتحسب Digest وبتعيد. ترجّع (headers, status, body)"""
        for attempt in range(3):
            self.cseq += 1
            lines = [f"{method} {url} RTSP/1.0", f"CSeq: {self.cseq}", f"User-Agent: {USER_AGENT}"]
            if self.session:
                lines.append(f"Session: {self.session}")
            if self.challenge:
                lines.append(f"Authorization: {self._auth_header(method, url)}")
            hdrs = dict(headers or {})
            if body:
                hdrs["Content-Length"] = str(len(body))
                hdrs.setdefault("Content-Type", "application/sdp")
            for k, v in hdrs.items():
                lines.append(f"{k}: {v}")
            self.sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin1") + body)
            h, status, resp_body = self._read_response()
            code = status.split(" ")[1] if " " in status else "?"
            sess = self._one(h, "session").split(";")[0].strip()
            if sess:
                self.session = sess
            if code == "401":
                auth = self._one(h, "www-authenticate")
                self.challenge = {
                    "realm": (re.search(r'realm="([^"]*)"', auth) or [None, ""])[1],
                    "nonce": (re.search(r'nonce="([^"]*)"', auth) or [None, ""])[1],
                    "qop": ((re.search(r'qop="([^"]*)"', auth) or [None, ""])[1] or "").split(",")[0].strip(),
                    "opaque": (re.search(r'opaque="([^"]*)"', auth) or [None, ""])[1],
                }
                if attempt == 2:
                    return h, status, resp_body
                continue
            return h, status, resp_body
        return {}, "RTSP/1.0 0 ?", b""

    def abs_url(self, control: str) -> str:
        if not control:
            return self.url
        if control.startswith("rtsp://"):
            return control
        if control.startswith("*"):
            return self.url
        base = self.url.rstrip("/")
        return f"{base}/{control.lstrip('/')}"

    def send_interleaved(self, channel: int, payload: bytes):
        self.sock.sendall(struct.pack("!BBH", 0x24, channel, len(payload)) + payload)

    def drain(self, seconds: float = 0.0):
        """يقرأ أي بيانات متبقية (RTCP/صوت) عشان ميتملّش البافر"""
        if not self.sock:
            return
        end = time.perf_counter() + seconds
        self.sock.settimeout(0.05)
        try:
            while True:
                try:
                    data = self.sock.recv(65536)
                    if not data:
                        break
                except socket.timeout:
                    if time.perf_counter() >= end:
                        break
                    continue
                if time.perf_counter() >= end:
                    break
        except Exception:  # noqa: BLE001
            pass
        finally:
            if self.sock:
                self.sock.settimeout(self.timeout)


# ----------------------------------------------------------------------------
#  النتيجة
# ----------------------------------------------------------------------------
@dataclass
class TalkResult:
    method: str
    ok: bool                 # البروتوكول قبل كل الخطوات والبث اتبعت كامل
    stage: str               # آخر مرحلة وصلنا ليها: connect/describe/setup/play/stream/teardown/unavailable
    detail: str              # تفاصيل (رسالة الخطأ أو إحصائيات)
    sent_seconds: float = 0.0
    payload_type: int | None = None
    transport: str = ""

    def as_dict(self):
        return asdict(self)


def rtp_stream(payload: bytes, pt: int, ssrc: int = 0x1234ABCD, seq0: int = 1, ts0: int = 0):
    """بيولّد باكيتات RTP جاهزة (160 بايت صوت = 20ms)"""
    seq, ts = seq0, ts0
    for i in range(0, len(payload), FRAME):
        chunk = payload[i:i + FRAME]
        if len(chunk) < FRAME:
            chunk = chunk + b"\xff" * (FRAME - len(chunk)) if pt == PT_PCMU else chunk + b"\xd5" * (FRAME - len(chunk))
        yield struct.pack("!BBHII", 0x80, pt, seq, ts, ssrc) + chunk
        seq = (seq + 1) & 0xFFFF
        ts = (ts + FRAME) & 0xFFFFFFFF


def pace(packets, send, per_packet: float = FRAME / SR):
    """بتبعت الباكيتات بإيقاع زمني حقيقي (20ms)"""
    t0 = time.perf_counter()
    n = 0
    for i, pkt in enumerate(packets):
        send(pkt)
        n += 1
        delay = t0 + (i + 1) * per_packet - time.perf_counter()
        if delay > 0:
            time.sleep(delay)
    return n


# ----------------------------------------------------------------------------
#  الطرق
# ----------------------------------------------------------------------------
def talk_backchannel(wav_path, *, codec: str = "pcmu", transport: str = "tcp", host: str, code: str,
                     bind: str | None = None, port: int = DEFAULT_PORT, path: str = DEFAULT_PATH,
                     gain: float = 1.6, pt_override: int | None = None, log=print) -> TalkResult:
    name = f"rtsp-{transport}-{codec}"
    res = TalkResult(method=name, ok=False, stage="connect", detail="", transport=transport)
    c = RtspClient(host, code, port, path, bind=bind, log=log)
    udp = None
    try:
        c.connect()
        # 1) DESCRIBE مع Require backchannel — ولو اترفض نجرب من غيره
        h, status, sdp = c.request("DESCRIBE", c.url, {"Accept": "application/sdp", "Require": BACKCHANNEL})
        used_require = " 200 " in status
        if not used_require:
            log(f"   DESCRIBE بـ Require backchannel → {status.strip()} → نجرب DESCRIBE عادي")
            h, status, sdp = c.request("DESCRIBE", c.url, {"Accept": "application/sdp"})
        if " 200 " not in status:
            res.stage, res.detail = "describe", f"DESCRIBE {status.strip()}"
            return res
        res.stage = "describe"
        parsed = parse_sdp(sdp)
        tr, why = pick_backchannel(parsed)
        log(f"   SDP: {len(parsed['tracks'])} تراك — {', '.join(t['kind']+':'+t['dir'] for t in parsed['tracks'])} | {why}")
        if tr is None:
            res.detail = why
            return res
        # 2) نوع الحمولة
        want = "PCMU/8000" if codec == "pcmu" else "PCMA/8000"
        pt = pt_override
        if pt is None:
            for p in tr["pts"]:
                if tr["rtpmaps"].get(p, "").upper().startswith(want.split("/")[0]):
                    pt = int(p)
                    break
            if pt is None:
                pt = PT_PCMU if codec == "pcmu" else PT_PCMA
                log(f"   ⚠️ الـ SDP ما عرضش {want} (المعروض: {tr['rtpmaps'] or tr['pts']}) → بنجرب PT {pt} على مسؤوليتنا")
        res.payload_type = pt
        payload = wav_to_g711(wav_path, codec, gain)
        # 3) SETUP
        control = c.abs_url(tr["control"])
        if transport == "tcp":
            h, status, _ = c.request("SETUP", control, {"Transport": "RTP/AVP/TCP;unicast;interleaved=4-5"})
            tp = c._one(h, "transport")
            if " 200 " not in status:
                res.stage, res.detail = "setup", f"SETUP {status.strip()} {tp}".strip()
                return res
            m = re.search(r"interleaved=(\d+)-(\d+)", tp)
            chan = int(m.group(1)) if m else 4
            res.detail = f"SETUP 200 ({tp.strip()})"
        else:
            udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            udp.bind((bind or "0.0.0.0", 0))
            lport = udp.getsockname()[1]
            h, status, _ = c.request("SETUP", control, {"Transport": f"RTP/AVP;unicast;client_port={lport}-{lport+1};"})
            tp = c._one(h, "transport")
            if " 200 " not in status:
                res.stage, res.detail = "setup", f"SETUP {status.strip()} {tp}".strip()
                return res
            m = re.search(r"server_port=(\d+)-(\d+)", tp)
            if not m:
                res.stage, res.detail = "setup", f"SETUP 200 لكن مفيش server_port ({tp.strip()})"
                return res
            rport = int(m.group(1))
            res.detail = f"SETUP 200 ({tp.strip()})"
        res.stage = "play"
        # 4) PLAY
        h, status, _ = c.request("PLAY", c.url, {"Range": "npt=now-"})
        if " 200 " not in status:
            h, status, _ = c.request("PLAY", control, {"Range": "npt=now-"})
            if " 200 " not in status:
                res.detail = f"PLAY {status.strip()}"
                return res
        res.stage = "stream"
        # 5) البث بإيقاع حقيقي
        packets = list(rtp_stream(payload, pt))
        t0 = time.perf_counter()
        if transport == "tcp":
            sent = pace(packets, send=lambda pkt: c.send_interleaved(chan, pkt))
        else:
            sent = pace(packets, send=lambda pkt: udp.sendto(pkt, (host, rport)))
        res.sent_seconds = time.perf_counter() - t0
        res.ok = sent == len(packets)
        res.stage = "teardown"
        time.sleep(0.25)
        try:
            c.request("TEARDOWN", c.url)
        except Exception:  # noqa: BLE001
            pass
        res.detail += f" | PT={pt} | {sent}/{len(packets)} باكيت في {res.sent_seconds:.1f}s" + ("" if used_require else " | من غير Require")
        return res
    except Exception as e:  # noqa: BLE001
        res.detail = f"{res.detail} | {type(e).__name__}: {e}".strip(" |")
        return res
    finally:
        c.close()
        if udp:
            udp.close()


def talk_rtsp_record(wav_path, *, host: str, code: str, bind: str | None = None, port: int = DEFAULT_PORT,
                     codec: str = "pcmu", gain: float = 1.6, log=print) -> TalkResult:
    """ANNOUNCE (SDP من عندنا) → SETUP mode=record → RECORD → بث. نجرب مسارين."""
    res = TalkResult(method="rtsp-record", ok=False, stage="connect", detail="", transport="tcp")
    payload = wav_to_g711(wav_path, codec, gain)
    pt = PT_PCMU if codec == "pcmu" else PT_PCMA
    attempts = []
    for path in ("/talk", "/h264/ch1/main/av_stream", "/audio"):
        c = RtspClient(host, code, port, path, bind=bind, log=log)
        try:
            c.connect()
            url = c.url
            # 401 أول شيء عشان نجيب nonce
            c.request("OPTIONS", url)
            sdp = ("\r\n".join([
                "v=0", f"o=- 0 0 IN IP4 {bind or host}", "s=waha-talk", f"c=IN IP4 {bind or host}", "t=0 0",
                f"m=audio 0 RTP/AVP {pt}", f"a=rtpmap:{pt} {'PCMU' if pt == PT_PCMU else 'PCMA'}/8000/1",
                "a=control:trackID=0", "a=sendonly", "",
            ])).encode()
            _, st, _ = c.request("ANNOUNCE", url, {"Content-Type": "application/sdp"}, body=sdp)
            attempts.append(f"ANNOUNCE {path} → {st.strip()}")
            if " 20" not in st and " 201" not in st:
                continue
            track = c.abs_url("trackID=0")
            h, st, _ = c.request("SETUP", track, {"Transport": "RTP/AVP/TCP;unicast;interleaved=0-1;mode=record"})
            attempts.append(f"SETUP → {st.strip()}")
            if " 200 " not in st:
                continue
            tp = c._one(h, "transport")
            m = re.search(r"interleaved=(\d+)-(\d+)", tp)
            chan = int(m.group(1)) if m else 0
            _, st, _ = c.request("RECORD", url, {"Range": "npt=now-"})
            attempts.append(f"RECORD → {st.strip()}")
            if " 200 " not in st:
                continue
            res.stage = "stream"
            packets = list(rtp_stream(payload, pt))
            t0 = time.perf_counter()
            sent = pace(packets, send=lambda pkt: c.send_interleaved(chan, pkt))
            res.sent_seconds = time.perf_counter() - t0
            res.ok = sent == len(packets)
            res.stage = "teardown"
            try:
                c.request("TEARDOWN", url)
            except Exception:  # noqa: BLE001
                pass
            res.payload_type = pt
            res.detail = " | ".join(attempts) + f" | {sent} باكيت"
            return res
        except Exception as e:  # noqa: BLE001
            attempts.append(f"{path}: {type(e).__name__}: {e}")
        finally:
            c.close()
    res.detail = " | ".join(attempts)
    res.stage = res.stage if res.stage != "connect" else "announce"
    return res


def talk_hcnetsdk_dll(wav_path, *, host: str, code: str, port: int = 8000, log=print) -> TalkResult:
    """Voice Talk عبر HCNetSDK.dll (32-bit) في عملية Python311-32 — نفس مسار waha_speaker."""
    res = TalkResult(method="hcnetsdk-dll", ok=False, stage="unavailable", detail="", transport="sdk")
    sdk_dir = os.getenv("HCNETSDK_DIR", r"C:\Program Files (x86)\Ezviz Studio")
    py32 = os.getenv("WAHA_PY32", r"C:\Users\WAHA\AppData\Local\Programs\Python\Python311-32\python.exe")
    if not Path(sdk_dir, "HCNetSDK.dll").is_file():
        res.detail = f"HCNetSDK.dll مش موجود في {sdk_dir} — محتاج تثبيت EZVIZ Studio"
        return res
    if not Path(py32).is_file():
        res.detail = f"بايثون 32-bit مش موجود: {py32}"
        return res
    helper = HERE / "camera_talk.py"
    import subprocess
    cmd = [py32, str(helper), "--host", host, "--user", "admin", "--pass", code, "--port", str(port), "--wav", str(wav_path),
           "--sdk-dir", sdk_dir]
    t0 = time.perf_counter()
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=120, encoding="utf-8", errors="replace",
                       cwd=str(HERE / "sdk_log") if (HERE / "sdk_log").is_dir() else None)
    lines = [ln for ln in (r.stdout + r.stderr).splitlines() if ln.strip() and "DeprecationWarning" not in ln and "import audioop" not in ln]
    res.detail = " | ".join(lines[-6:])
    res.ok = any(ln.startswith("DONE") for ln in lines)
    res.stage = "stream" if res.ok else "failed"
    res.sent_seconds = time.perf_counter() - t0
    return res


# ----------------------------------------------------------------------------
#  تسجيل مايك الكاميرا (عشان نتأكد بنفسنا إن السماعة طلّعت صوت)
# ----------------------------------------------------------------------------
def find_ffmpeg():
    try:
        from waha_audio import find_ffmpeg as _f
        return _f()
    except Exception:  # noqa: BLE001
        return None


class AacMicCapture:
    """تسجيل مايك الكاميرا بعميل الـ RTSP بتاعنا (SETUP interleaved للتراك AAC 16k) →
    نفكك AU headers (RFC 3640) → ADTS → فك AAC بـ PyAV جوه العملية (bit-identical مع ffmpeg، ~1ms/فريم) → raw s16le 16k mono.
    مافيهاش مشكلة Karing TUN لأن الـ socket مربوط بعنوان الـ LAN بنفسنا.
    (ffmpeg من pipe ما ينفعش هنا: إصدار 9 على ويندوز ما بيفتحش المخرجات قبل ما المدخل يخلص.)"""

    def __init__(self, host: str, code: str, bind: str | None, out: Path, log=print):
        self.host, self.code, self.bind, self.out, self.log = host, code, bind, out, log
        self.c: RtspClient | None = None
        self.proc = None
        self.fh = None
        self.codec = None
        self.decoded = 0
        self.err = ""
        self.packets = 0
        self.bad = 0
        self._stop = threading.Event()

    def start(self) -> bool:
        try:
            import av       # noqa: PLC0415   # بييجي مع faster-whisper
            import numpy as np   # noqa: PLC0415
        except ImportError as e:
            self.err = f"PyAV/numpy مش موجودين ({e})"
            return False
        try:
            self.out.parent.mkdir(parents=True, exist_ok=True)
            c = RtspClient(self.host, self.code, bind=self.bind, timeout=6.0, log=lambda *a: None)
            c.connect()
            _, st, sdp = c.request("DESCRIBE", c.url, {"Accept": "application/sdp"})
            if " 200 " not in st:
                raise RuntimeError(f"DESCRIBE {st.strip()}")
            p = parse_sdp(sdp)
            audios = [t for t in p["tracks"] if t["kind"] == "audio" and t["dir"] != "sendonly"]
            if not audios:
                raise RuntimeError("مفيش تراك مايك في الـ SDP")
            tr = audios[0]
            pt = tr["pts"][0]
            rtpmap = tr["rtpmaps"].get(pt, "")
            if "mpeg4-generic" not in rtpmap:
                raise RuntimeError(f"المايك مش AAC: {rtpmap}")
            fmtp = tr["fmtp"].get(pt, "")
            sl = int((re.search(r"SizeLength=(\d+)", fmtp) or [None, "13"])[1])
            il = int((re.search(r"IndexLength=(\d+)", fmtp) or [None, "3"])[1])
            idl = int((re.search(r"IndexDeltaLength=(\d+)", fmtp) or [None, "3"])[1])
            rate = int(rtpmap.split("/")[1]) if "/" in rtpmap else 16000
            sf = {96000: 0, 88200: 1, 64000: 2, 48000: 3, 44100: 4, 32000: 5, 24000: 6, 22050: 7, 16000: 8,
                  12000: 9, 11025: 10, 8000: 11, 7350: 12}.get(rate, 8)
            _, st, _ = c.request("SETUP", c.abs_url(tr["control"]), {"Transport": "RTP/AVP/TCP;unicast;interleaved=0-1"})
            if " 200 " not in st:
                raise RuntimeError(f"SETUP {st.strip()}")
            _, st, _ = c.request("PLAY", c.url, {"Range": "npt=0.000-"})
            if " 200 " not in st:
                raise RuntimeError(f"PLAY {st.strip()}")
            self.codec = av.CodecContext.create("aac", "r")
            self._av, self._np = av, np
            self.fh = open(self.out, "wb")           # بيتكتب فريم فريم → now() = الحجم/32000
            self.c = c
            threading.Thread(target=self._reader, args=(sl, il, idl, sf), daemon=True).start()
            for _ in range(120):
                if self._stop.is_set() or self.err:
                    if not self.err:
                        self.err = "قارئ الماييك وقف"
                    break
                if self.out.stat().st_size > 16000 * 2 * 0.3:
                    return True
                time.sleep(0.1)
            self.err = self.err or "المايك ما بداش خلال 12 ث"
            return False
        except Exception as e:  # noqa: BLE001
            self.err = f"{e.__class__.__name__}: {e}"
            self.stop()
            return False

    @staticmethod
    def _adts(au: bytes, sf: int, ch: int = 1) -> bytes:
        n = len(au) + 7
        return bytes([0xFF, 0xF1, 0x40 | (sf << 2) | ((ch >> 2) & 1), ((ch & 3) << 6) | ((n >> 11) & 3),
                      (n >> 3) & 0xFF, ((n & 7) << 5) | 0x1F, 0xFC]) + au

    def _reader(self, sl: int, il: int, idl: int, sf: int):
        sock = self.c.sock
        buf = self.c.buf          # أي بيانات كانت في البافر بعد PLAY
        self.c.buf = b""
        codec, fh, av, np = self.codec, self.fh, self._av, self._np
        hdr_bits = sl + il
        last_rr = time.perf_counter()
        media_ssrc = None
        last_seq = 0
        while not self._stop.is_set():
            try:
                # تقرير RTCP RR كل 5 ث (RFC 3550) — الكاميرا بتكمل إرسال من غيره، بس ده السلوك الصح
                if media_ssrc is not None and time.perf_counter() - last_rr > 5.0:
                    self._send_rr(media_ssrc, last_seq)
                    last_rr = time.perf_counter()
                sock.settimeout(0.5)
                try:
                    chunk = sock.recv(65536)
                except socket.timeout:
                    continue
                if not chunk:
                    raise ConnectionError("الكاميرا قفلت تراك الماييك")
                buf += chunk
                while True:
                    if len(buf) < 4:
                        break
                    if buf[0] != 0x24:
                        # مش فريم interleaved (رد RTSP مثل TEARDOWN) → تجاهل لحد \r\n\r\n
                        i = buf.find(b"\r\n\r\n")
                        if i < 0:
                            break
                        buf = buf[i + 4:]
                        continue
                    chan = buf[1]
                    ln = struct.unpack(">H", buf[2:4])[0]
                    if len(buf) < 4 + ln:
                        break
                    payload = buf[4:4 + ln]
                    buf = buf[4 + ln:]
                    if ln == 0 or chan == 1:     # فريم فاضي أو قناة RTCP
                        continue
                    self.packets += 1
                    if len(payload) < 12:
                        self.bad += 1
                        continue
                    media_ssrc = struct.unpack(">I", payload[8:12])[0]
                    last_seq = struct.unpack(">H", payload[2:4])[0]
                    off = 12 + 4 * (payload[0] & 0x0F)
                    if payload[0] & 0x10:   # extension
                        if len(payload) < off + 4:
                            self.bad += 1; continue
                        off += 4 + struct.unpack(">H", payload[off + 2:off + 4])[0]
                    body = payload[off:]
                    if len(body) < 2 + il // 8 + 1:
                        self.bad += 1
                        continue
                    total_bits = struct.unpack(">H", body[:2])[0]
                    n = total_bits // hdr_bits if hdr_bits else 0
                    raw = body[2:]
                    bitpos = 0

                    def bits(p, k):
                        v = 0
                        for i in range(k):
                            v = (v << 1) | ((raw[(p + i) // 8] >> (7 - (p + i) % 8)) & 1)
                        return v
                    sizes = []
                    for i in range(n):
                        sizes.append(bits(bitpos, sl))
                        bitpos += sl
                        bitpos += il if i == 0 else idl
                    cur = 2 + (bitpos + 7) // 8
                    aus = []
                    for s in sizes:
                        aus.append(body[cur:cur + s])
                        cur += s
                    if not aus or any(len(a) == 0 for a in aus):
                        self.bad += 1
                        continue
                    for a in aus:          # فريم AAC خام → ADTS → PyAV (خرجه float planar → int16)
                        try:
                            for fr in codec.decode(av.Packet(self._adts(a, sf))):
                                fh.write(np.clip(fr.to_ndarray()[0] * 32767, -32768, 32767).astype("<i2").tobytes())
                                self.decoded += 1
                            fh.flush()
                        except Exception:  # noqa: BLE001
                            self.bad += 1
            except Exception as e:  # noqa: BLE001
                if not self._stop.is_set():
                    self.err = f"reader: {e.__class__.__name__}: {e}"
                break

    def _send_rr(self, ssrc: int, last_seq: int):
        """RTCP Receiver Report على قناة 1 (RFC 3550: V/RC | PT=201 | length=7 | SSRC + report block)."""
        try:
            rr = struct.pack("!BBHI", 0x81, 201, 7, 0x1234ABCD) + \
                 struct.pack("!IIIIII", ssrc, 0, (last_seq & 0xFFFF), 0, 0, 0)
            self.c.send_interleaved(1, rr)
        except Exception:  # noqa: BLE001
            pass

    def now(self) -> float:
        return (self.out.stat().st_size / (16000 * 2)) if self.out.exists() else 0.0

    def stop(self) -> float:
        dur = self.now()
        self._stop.set()
        try:
            if self.c:
                self.c.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            if self.fh:
                self.fh.flush()
                self.fh.close()
                self.fh = None
        except Exception:  # noqa: BLE001
            pass
        try:
            if self.proc and self.proc.poll() is None:
                self.proc.stdin.close()
                self.proc.wait(3)
        except Exception:  # noqa: BLE001
            try:
                self.proc.kill()
            except Exception:  # noqa: BLE001
                pass
        return dur


class MicCapture:
    """الواجهة اللي بيستخدمها الاختبار: مايك بعميل الـ RTSP بتاعنا؛ لو فشل → ffmpeg RTSP مباشر"""

    def __init__(self, host: str, code: str, bind: str | None, out: Path, log=print):
        self.host, self.code, self.bind, self.out, self.log = host, code, bind, out, log
        self.impl = None
        self.err = ""

    def start(self) -> bool:
        for cls in (AacMicCapture, FfmpegMicCapture):
            self.impl = cls(self.host, self.code, self.bind, self.out, self.log)
            if self.impl.start():
                return True
            self.err = f"{cls.__name__}: {self.impl.err}"
            self.log(f"   ⚠️ مايك {cls.__name__} فشل: {self.impl.err}")
        self.impl = None
        return False

    def now(self) -> float:
        return self.impl.now() if self.impl else 0.0

    def stop(self) -> float:
        return self.impl.stop() if self.impl else 0.0


class FfmpegMicCapture:
    """ffmpeg بيسحب RTSP بنفسه (لو الـ TUN مش شغال أو local_addr اتبعت على إنه خيار للـ tcp)"""

    def __init__(self, host: str, code: str, bind: str | None, out: Path, log=print):
        self.url = f"rtsp://admin:{code}@{host}:554{DEFAULT_PATH}"
        self.host, self.code, self.bind, self.out, self.log = host, code, bind, out, log
        self.proc = None
        self.err = ""
        self.ff = find_ffmpeg()

    def start(self) -> bool:
        if not self.ff:
            self.err = "ffmpeg مش موجود"
            return False
        cmd = [self.ff, "-hide_banner", "-loglevel", "error", "-nostdin"]
        cmd += ["-rtsp_transport", "tcp", "-i", self.url, "-vn", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1",
                "-f", "s16le", "-y", str(self.out)]
        self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        for _ in range(120):
            if self.out.exists() and self.out.stat().st_size > 16000 * 2 * 0.3:
                return True
            if self.proc.poll() is not None:
                self.err = self.proc.stderr.read().decode("utf-8", "replace")[-300:]
                return False
            time.sleep(0.1)
        self.err = "المايك ما بداش خلال 12 ث"
        return False

    def now(self) -> float:
        return (self.out.stat().st_size / (16000 * 2)) if self.out.exists() else 0.0

    def stop(self) -> float:
        dur = self.now()
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(3)
            except Exception:  # noqa: BLE001
                self.proc.kill()
        return dur


def wav_to_raw(path: Path, out: Path):
    """wav → raw s16le 16k mono"""
    samples, sr = _read_wav(path)
    samples = resample(samples, sr, 16000)
    out.write_bytes(struct.pack(f"<{len(samples)}h", *samples))


def analyze_raw(path: Path, t_start: float, t_end: float, pre: float = 1.0, post: float = 2.5) -> dict:
    """مستوى الصوت (dBFS) قبل / أثناء / بعد الفترة [t_start, t_end] — فريمات 100ms"""
    import numpy as np
    data = np.frombuffer(path.read_bytes(), dtype=np.int16).astype(np.float32) / 32768.0
    if data.size < 1600:
        return {"floor_db": -99.0, "peak_db": -99.0, "rise_db": 0.0, "frames": 0}
    n = data.size // 1600
    frames = data[: n * 1600].reshape(n, 1600)
    rms = np.sqrt(np.mean(frames ** 2, axis=1)) + 1e-9
    db = 20 * np.log10(rms)
    idx = np.arange(n) * 0.1
    during = db[(idx >= t_start + 0.3) & (idx <= t_end + post)]
    before = db[(idx >= max(0.0, t_start - pre)) & (idx < t_start)]
    after = db[idx > t_end + post]
    floor = float(np.median(np.concatenate([before, after]))) if (before.size or after.size) else float(np.percentile(db, 20))
    peak = float(during.max()) if during.size else -99.0
    return {"floor_db": round(floor, 1), "peak_db": round(peak, 1), "rise_db": round(peak - floor, 1), "frames": n}


def _pick_whisper_model() -> str:
    """small لو موجود محليًا، غير كده tiny (الموديل بينزل مرة واحدة في كاش HF)"""
    import waha_ask
    want = waha_ask.WHISPER_MODEL
    if waha_ask._local_model_dir(want):
        return want
    for alt in ("tiny", "base"):
        if waha_ask._local_model_dir(alt):
            waha_ask.WHISPER_MODEL = alt
            return alt
    return want


def probe_backchannel(host: str, port: int = DEFAULT_PORT, codec: str = "PCMU", bind: str | None = None,
                      timeout: float = 6.0, log=print) -> tuple[bool, str]:
    """فحص سريع: الكاميرا بتعرّض قناة رجوع؟ → (True, 'PCMU pt=0 trackID=4') أو (False, السبب)"""
    want = {"u": "PCMU", "a": "PCMA", "pcmu": "PCMU", "pcma": "PCMA"}.get((codec or "").lower(), (codec or "PCMU").upper())
    c = RtspClient(host, camera_settings()[1], port=port, bind=bind, timeout=timeout, log=lambda *a: None)
    try:
        c.connect()
        _, status, sdp = c.request("DESCRIBE", c.url, {"Accept": "application/sdp", "Require": BACKCHANNEL})
        if " 200 " not in status:
            return False, f"DESCRIBE {status.strip()}"
        tr, why = pick_backchannel(parse_sdp(sdp))
        if tr is None:
            return False, why
        pt = None
        for p in tr["pts"]:
            if tr["rtpmaps"].get(p, "").upper().startswith(want):
                pt = int(p)
                break
        if pt is None:
            if want == "PCMA":
                return False, f"الكاميرا ما عرضتش PCMA (المعروض: {tr['rtpmaps']})"
            pt = PT_PCMU
        return True, f"{want} pt={pt} {tr['control'].rsplit('/', 1)[-1]}"
    except Exception as e:  # noqa: BLE001
        return False, f"{e.__class__.__name__}: {e}"
    finally:
        c.close()


# ----------------------------------------------------------------------------
#  CLI — نفس بروتوكول camera_talk_rtsp.py اللي waha_speaker بيقراه:
#    --probe                  → READY <info> (exit 0) | ERROR <reason> (exit 3)
#    --wav F [--codec PCMU]   → PLAYING <name> … RESULT accepted|failed
# ----------------------------------------------------------------------------
def _main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="الكلام من سماعة كاميرا EZVIZ عبر RTSP backchannel (waha_talk)")
    ap.add_argument("--host", default=None)
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--codec", default="PCMU", help="PCMU | PCMA | u | a")
    ap.add_argument("--transport", default="tcp", choices=["tcp", "udp"])
    ap.add_argument("--wav", help="ملف صوت (أي صيغة wav)")
    ap.add_argument("--gain", type=float, default=1.6)
    ap.add_argument("--tone", type=float, default=None, help="ثواني نغمة 1kHz بدل الكلام")
    ap.add_argument("--probe", action="store_true")
    a = ap.parse_args(argv)
    host, code, _ = camera_settings()
    host = a.host or host
    bind = lan_bind_ip(host)
    codec = {"u": "pcmu", "a": "pcma"}.get(a.codec.lower(), a.codec.lower())
    quiet = lambda *x: None
    if a.probe:
        ok, info = probe_backchannel(host, a.port, codec, bind, log=quiet)
        print(("READY " if ok else "ERROR ") + info, flush=True)
        return 0 if ok else 3
    if a.tone is not None:
        pcm = tone_g711(a.tone, 1000, 0.6, codec)
        c = RtspClient(host, code, a.port, bind=bind, log=quiet)
        try:
            c.connect()
            _, st, sdp = c.request("DESCRIBE", c.url, {"Accept": "application/sdp", "Require": BACKCHANNEL})
            tr, why = pick_backchannel(parse_sdp(sdp)) if " 200 " in st else (None, st)
            if tr is None:
                print("ERROR " + why, flush=True); return 3
            pt = PT_PCMU if codec == "pcmu" else PT_PCMA
            _, st, _ = c.request("SETUP", c.abs_url(tr["control"]), {"Transport": "RTP/AVP/TCP;unicast;interleaved=4-5"})
            _, st, _ = c.request("PLAY", c.url, {"Range": "npt=now-"})
            print(f"PLAYING tone {a.tone}s", flush=True)
            pace(rtp_stream(pcm, pt), send=lambda p: c.send_interleaved(4, p))
            c.request("TEARDOWN", c.url)
            print("RESULT accepted", flush=True); return 0
        except Exception as e:  # noqa: BLE001
            print(f"ERROR {e.__class__.__name__}: {e}", flush=True); return 3
        finally:
            c.close()
    if not a.wav:
        ap.print_help(); return 2
    print(f"PLAYING {Path(a.wav).name}", flush=True)
    r = talk_backchannel(a.wav, codec=codec, transport=a.transport, host=host, code=code, bind=bind, port=a.port, gain=a.gain, log=quiet)
    print(f"RESULT {'accepted' if r.ok else 'failed'}", flush=True)
    if not r.ok:
        print(f"ERROR {r.stage}: {r.detail}", flush=True)
    return 0 if r.ok else 3


def transcribe_raw(path: Path, t_start: float, t_end: float, post: float = 2.5, pre: float = 0.3) -> str:
    """Whisper على الجزء اللي فيه الكلام (من waha_ask)"""
    try:
        import numpy as np
        import waha_ask
        data = np.frombuffer(path.read_bytes(), dtype=np.int16).astype(np.float32) / 32768.0
        a, b = int(max(0, t_start - pre) * 16000), int(min(len(data) / 16000, t_end + post) * 16000)
        seg = data[a:b]
        if seg.size < 1600:
            return ""
        model = _pick_whisper_model()
        import waha_ask as _wa
        segs, _ = _wa.load_whisper().transcribe(seg, language="ar", beam_size=1, best_of=1,
                                                 condition_on_previous_text=False, no_speech_threshold=0.6, vad_filter=True)
        txt = " ".join(s.text.strip() for s in segs).strip()
        return txt + (f" (whisper-{model})" if model != "small" else "")
    except Exception as e:  # noqa: BLE001
        return f"(whisper فشل: {type(e).__name__}: {e})"


if __name__ == "__main__":
    sys.exit(_main())
