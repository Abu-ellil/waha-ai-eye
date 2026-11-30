"""تكلم من سماعة كاميرا EZVIZ عبر RTSP ONVIF backchannel — من غير HCNetSDK ولا بايثون 32-bit
==========================================================================================
الكاميرا بتظهر تراك الصوت بتاعها (اللي بنبعت عليه) لما DESCRIBE يحمل هيدر الـ ONVIF backchannel:

  m=audio 0 RTP/AVP 0 104
  a=rtpmap:0 PCMU/8000/1
  a=sendonly
  a=control:.../trackID=4

بعدها SETUP للتراك ده (RTP over RTSP/TCP، interleaved) → PLAY → نبعت باكيتات RTP 20ms
(PCMU أو PCMA /8000) بإيقاع حقيقي → TEARDOWN. شغال على بايثون 64-bit (من غير audioop).

الاستخدام (الكود بيقرأ وقت التشغيل من face_recognition_live.py أو EZVIZ_CODE ومبيتطبعش أبدًا):
  py camera_talk_rtsp.py --tone 2                    → نغمة اختبار 1kHz من سماعة الكاميرا
  py camera_talk_rtsp.py --wav greetings/foo.wav     → يشغّل ملف wav
  py camera_talk_rtsp.py --probe                     → READY PCMU pt=0 (قناة الصوت موجودة) أو ERROR <سبب>
كود الخروج: 0 تمام، 3 الكاميرا رفضت/مفيش تراك صوت، 2 خطأ.
"""
from __future__ import annotations

import argparse
import hashlib
import math
import os
import re
import socket
import struct
import sys
import time
import wave
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_HOST = "192.168.1.7"
DEFAULT_PORT = 554
DEFAULT_PATH = "/h264/ch1/main/av_stream"
BACKCHANNEL = "www.onvif.org/ver20/backchannel"
SR = 8000
FRAME = 160                      # 20 ms من G.711 8kHz


def camera_code() -> str:
    """يقرأ كود التحقق وقت التشغيل؛ عمره ما يطبع أو يسجّل"""
    env = os.getenv("EZVIZ_CODE")
    if env:
        return env
    text = (HERE / "face_recognition_live.py").read_text(encoding="utf-8")
    m = re.search(r'VERIFY_CODE\s*=\s*os\.getenv\(\s*["\']EZVIZ_CODE["\']\s*,\s*["\']([^"\']+)["\']', text)
    if not m:
        raise RuntimeError("VERIFY_CODE not found in face_recognition_live.py")
    return m.group(1)


def _md5(s: str) -> str:
    return hashlib.md5(s.encode()).hexdigest()


class RTSP:
    def __init__(self, host: str, port: int, timeout: float = 6.0, password: str | None = None):
        self.url = f"rtsp://{host}:{port}{DEFAULT_PATH}"
        self.sock = socket.create_connection((host, port), timeout)
        self.sock.settimeout(timeout)
        self.f = self.sock.makefile("rwb")
        self.cseq = 0
        self.session = ""
        self.auth = ""
        self.user = "admin"
        self.password = password or ""

    def _read_headers(self):
        h = {}
        while True:
            line = self.f.readline()
            if not line or line in (b"\r\n", b"\n"):
                return h
            if line.startswith(b"RTSP/"):
                h[b"status"] = [line.strip()]
            elif b":" in line:
                k, v = line.split(b":", 1)
                h.setdefault(k.strip().lower(), []).append(v.strip())

    @staticmethod
    def _one(h, key, default=b""):
        v = h.get(key)
        return v[0] if v else default

    def request(self, method: str, url: str, headers: dict | None = None):
        self.cseq += 1
        lines = [f"{method} {url} RTSP/1.0", f"CSeq: {self.cseq}", "User-Agent: waha-camera-talk/1.0"]
        if self.session:
            lines.append(f"Session: {self.session}")
        if self.auth:
            lines.append(f"Authorization: {self.auth}")
        for k, v in (headers or {}).items():
            lines.append(f"{k}: {v}")
        self.f.write(("\r\n".join(lines) + "\r\n\r\n").encode())
        self.f.flush()
        h = self._read_headers()
        if not h:
            raise TimeoutError(f"الكاميرا ماردتش على {method} (RTSP معلّق؟)")
        n = int(self._one(h, b"content-length", b"0") or b"0")
        body = self.f.read(n) if n else b""
        status = self._one(h, b"status", b"?").decode("latin1").strip()
        session = self._one(h, b"session", b"").decode().split(";")[0].strip()
        if session:
            self.session = session
        challenges = [a for a in h.get(b"www-authenticate", []) if b"nonce=" in a.lower()]
        if " 401 " in status and challenges and not self.auth:
            a = challenges[0].decode("latin1")
            realm = re.search(r'realm="([^"]+)"', a).group(1)
            nonce = re.search(r'nonce="([^"]+)"', a).group(1)
            if not self.password:
                self.password = camera_code()
            ha1 = _md5(f"{self.user}:{realm}:{self.password}")
            ha2 = _md5(f"{method}:{url}")
            response = _md5(f"{ha1}:{nonce}:{ha2}")
            self.auth = (f'Digest username="{self.user}", realm="{realm}", nonce="{nonce}", '
                         f'uri="{url}", response="{response}"')
            return self.request(method, url, headers)
        return h, status, body

    def close(self):
        try:
            self.f.close()
        finally:
            self.sock.close()


# ---- G.711 (بايثون خالص) ----
def _ulaw(pcm: int) -> int:
    """عينة 16-bit → بايت G.711 u-law"""
    sign = (pcm >> 8) & 0x80
    if sign:
        pcm = -pcm
    pcm = min(pcm + 0x84, 32635)
    exponent = 7
    for mask in (0x4000, 0x2000, 0x1000, 0x800, 0x400, 0x200, 0x100):
        if pcm & mask:
            break
        exponent -= 1
    mantissa = (pcm >> (exponent + 3)) & 0x0F
    return (~(sign | (exponent << 4) | mantissa)) & 0xFF


def _alaw(pcm: int) -> int:
    """عينة 16-bit → بايت G.711 A-law"""
    sign = ((~pcm) >> 8) & 0x80
    if sign:
        pcm = -pcm - 1
    pcm = min(max(pcm, 0), 32635)
    seg = 7
    for mask in (0x4000, 0x2000, 0x1000, 0x800, 0x400, 0x200, 0x100):
        if pcm & mask:
            break
        seg -= 1
    val = (pcm >> 4) & 0x0F if seg == 0 else (pcm >> (seg + 3)) & 0x0F
    return (sign | (seg << 4) | val) ^ 0x55


ENCODERS = {"PCMU": (_ulaw, 0), "PCMA": (_alaw, 8)}     # اسم → (مُرمِّز، RTP payload type)


def wav_to_pcm16_8k(path: str | Path, gain: float = 1.6) -> list[int]:
    """أي wav PCM (مونو/ستيريو، 8/16/24-bit) → عينات 16-bit مونو 8kHz (مع تعليه عشان سماعة الكاميرا ضعيفة)"""
    with wave.open(str(path), "rb") as w:
        ch, width, rate, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        raw = w.readframes(n)
    if width == 1:
        samples = [(b - 128) << 8 for b in raw]
    elif width == 2:
        samples = list(struct.unpack(f"<{len(raw)//2}h", raw))
    elif width == 3:
        samples = [struct.unpack("<i", raw[i:i+3] + b"\x00")[0] >> 8 for i in range(0, len(raw), 3)]
    else:
        raise ValueError(f"unsupported sample width {width}")
    if ch > 1:
        samples = [sum(samples[i:i+ch]) // ch for i in range(0, len(samples), ch)]
    if rate != SR:
        out = []
        for i in range(int(len(samples) * SR / rate)):
            pos = i * rate / SR
            lo = int(pos)
            hi = min(lo + 1, len(samples) - 1)
            out.append(int(samples[lo] + (samples[hi] - samples[lo]) * (pos - lo)))
        samples = out
    return [max(-32768, min(32767, int(v * gain))) for v in samples]


def encode(samples: list[int], codec: str) -> bytes:
    enc, _ = ENCODERS[codec]
    return bytes(enc(v) for v in samples)


def tone_pcmu(seconds: float, freq: int = 1000, volume: float = 0.5) -> list[int]:
    return [int(32767 * volume * math.sin(2 * math.pi * freq * i / SR)) for i in range(int(SR * seconds))]


def find_backchannel(sdp: bytes, want: str = "auto") -> tuple[str, int, str] | None:
    """يرجّع (اسم الترميز، payload type، رابط التراك) لتراك الصوت sendonly 8kHz — أو None"""
    found = []
    for block in re.split(rb"(?m)^(?=m=)", sdp)[1:]:      # lookahead يُبقي سطر m= داخل البلوك
        if b"a=sendonly" not in block:
            continue
        m = re.search(rb"m=audio\s+\d+\s+RTP/AVP\s+([0-9 ]+)", block)
        c = re.search(rb"(?m)^a=control:(\S+)", block)
        if not (m and c):
            continue
        for pt in m.group(1).split():
            rm = re.search(rb"a=rtpmap:" + pt + rb"\s+(PCMU|PCMA)/8000", block)
            if rm:
                found.append((rm.group(1).decode(), int(pt), c.group(1).decode()))
    if not found:
        return None
    if want != "auto":
        for f in found:
            if f[0] == want:
                return f
        return None
    return found[0]


def probe(host: str, port: int, want: str = "auto", timeout: float = 6.0) -> tuple[bool, str]:
    """يتأكد إن الكاميرا بترد وفيها تراك صوت (backchannel). يرجّع (تمام، وصف)"""
    rtsp = None
    try:
        rtsp = RTSP(host, port, timeout)
        _, status, sdp = rtsp.request("DESCRIBE", rtsp.url, {"Accept": "application/sdp", "Require": BACKCHANNEL})
        if " 200 " not in status:
            return False, f"DESCRIBE {status}"
        tr = find_backchannel(sdp, want)
        if not tr:
            return False, "مفيش تراك صوت (backchannel) في SDP — الكاميرا مش بتدعم التكلم"
        return True, f"{tr[0]} pt={tr[1]}"
    except Exception as e:  # noqa: BLE001
        return False, f"{e.__class__.__name__}: {e}"
    finally:
        if rtsp is not None:
            rtsp.close()


def play(host: str, port: int, payload: bytes, codec: str = "PCMU", verbose: bool = True) -> bool:
    """يفتح الـ backchannel ويبعت G.711. True لو كل الخطوات اتقبلت"""
    pt = ENCODERS[codec][1]
    rtsp = RTSP(host, port)
    try:
        _, status, sdp = rtsp.request("DESCRIBE", rtsp.url, {"Accept": "application/sdp", "Require": BACKCHANNEL})
        if " 200 " not in status:
            if verbose:
                print("DESCRIBE", status, flush=True)
            return False
        tr = find_backchannel(sdp, codec)
        if not tr:
            if verbose:
                print("NO", codec, "sendonly backchannel track in SDP", flush=True)
            return False
        _, pt, control = tr
        h, status, _ = rtsp.request("SETUP", control, {"Transport": "RTP/AVP/TCP;unicast;interleaved=4-5"})
        transport = RTSP._one(h, b"transport", b"").decode()
        if " 200 " not in status:
            if verbose:
                print("SETUP", status, transport.strip(), flush=True)
            return False
        m = re.search(r"ssrc\s*=\s*([0-9A-Fa-f]+)", transport)
        ssrc = int(m.group(1), 16) if m else 0x1234ABCD
        m = re.search(r"interleaved\s*=\s*(\d+)", transport)
        channel = int(m.group(1)) if m else 4
        # Hikvision/EZVIZ بتقبل PLAY على رابط التراك نفسه (مش الـ aggregate) للـ backchannel
        _, status, _ = rtsp.request("PLAY", control)
        if " 200 " not in status:
            if verbose:
                print("PLAY", status, "→ بجرب PLAY على الرابط الأساسي", flush=True)
            _, status, _ = rtsp.request("PLAY", rtsp.url)
            if " 200 " not in status:
                if verbose:
                    print("PLAY", status, flush=True)
                return False
        if verbose:
            print(f"DESCRIBE 200 | SETUP 200 ({transport.strip()}) | PLAY 200", flush=True)
            print(f"PLAYING {len(payload)/SR:.1f}s {codec}/8000 on interleaved ch={channel} ssrc=0x{ssrc:08x}", flush=True)
        t0 = time.perf_counter()
        seq, ts = 1, 0
        for i in range(0, len(payload), FRAME):
            chunk = payload[i:i+FRAME]
            rtp = struct.pack("!BBHII", 0x80, pt, seq, ts, ssrc) + chunk
            try:
                rtsp.sock.sendall(struct.pack("!BBH", 0x24, channel, len(rtp)) + rtp)
            except OSError as e:
                if verbose:
                    print(f"WARN send: {e}", flush=True)
                break
            seq = (seq + 1) & 0xFFFF
            ts = (ts + FRAME) & 0xFFFFFFFF
            delay = t0 + (i // FRAME + 1) * (FRAME / SR) - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
        if verbose:
            print(f"DONE sent {len(payload)} bytes in {time.perf_counter()-t0:.2f}s", flush=True)
        time.sleep(0.2)
        try:
            rtsp.sock.settimeout(2)
            rtsp.request("TEARDOWN", rtsp.url)
        except Exception:  # noqa: BLE001
            pass
        return True
    finally:
        rtsp.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default=DEFAULT_HOST)
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--wav", help="play this wav through the camera speaker")
    ap.add_argument("--tone", type=float, metavar="SECONDS", help="play a 1 kHz test tone")
    ap.add_argument("--freq", type=int, default=1000)
    ap.add_argument("--codec", default="auto", choices=["auto", "PCMU", "PCMA", "u", "a"])
    ap.add_argument("--probe", action="store_true", help="only check that the camera exposes a talk track")
    a = ap.parse_args()
    want = {"u": "PCMU", "a": "PCMA"}.get(a.codec, a.codec)
    if a.probe or not (a.wav or a.tone):
        ok, info = probe(a.host, a.port, want)
        print(("READY " if ok else "ERROR ") + info, flush=True)
        return 0 if ok else 3
    try:
        samples = wav_to_pcm16_8k(a.wav) if a.wav else tone_pcmu(a.tone, a.freq)
        ok, info = probe(a.host, a.port, want, 4.0)      # نعرف الترميز اللي الكاميرا بتدعمه قبل ما نرمّز
        if not ok:
            print("ERROR", info, flush=True)
            return 3
        codec = info.split()[0]
        ok = play(a.host, a.port, encode(samples, codec), codec)
        print("RESULT", "accepted" if ok else "failed", flush=True)
        return 0 if ok else 3
    except Exception as e:  # noqa: BLE001
        print(f"ERROR {type(e).__name__}: {e}", flush=True)
        return 2


if __name__ == "__main__":
    sys.exit(main())
