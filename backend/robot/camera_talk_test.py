"""اختبار الكلام من سماعة الكاميرا — كل طريقة بكلمة مختلفة
=========================================================
كل طريقة بتقول كلمة (رقمها) 3 مرات على سماعة الكاميرا، وبنفس الوقت بنسجّل صوت مايك الكاميرا
عشان نقيس ourselves: هل طلع صوت فعلًا (ارتفاع dB) وإيه الكلمة اللي اتسمعت (Whisper).

التشغيل:
  python camera_talk_test.py --check            فحص الوصول للكاميرا بس
  python camera_talk_test.py --probe            عرض الـ SDP (عادي + Require backchannel) وإيه التراكات المتاحة
  python camera_talk_test.py                    كل الطرق بالترتيب (1..5)
  python camera_talk_test.py --methods 1,2,4    طرق معينة بس
  python camera_talk_test.py --tone             نغمة بدل الكلام (لسماعة مش بتشغل كلام؟)
  python camera_talk_test.py --no-mic           من غير تسجيل مايك (أسرع)

النتيجة: جدول على الشاشة + talk_test_report.json + تسجيلات المايك في talk_test/
         (في WAHA AI EYE: الاتنين في data/robot/؛ الكلمات المتولّدة في كاش التحيات)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import waha_talk as wt  # noqa: E402
from waha_tts import CACHE as GREETINGS  # noqa: E402   # كاش الكلمات (WAHA_TTS_CACHE / greetings)

METHODS = {
    "1": dict(name="rtsp-tcp-pcmu", word="واحد", desc="RTSP backchannel TCP + PCMU"),
    "2": dict(name="rtsp-udp-pcmu", word="اتنين", desc="RTSP backchannel UDP + PCMU"),
    "3": dict(name="rtsp-tcp-pcma", word="تلاتة", desc="RTSP backchannel TCP + PCMA"),
    "4": dict(name="rtsp-record", word="أربعة", desc="RTSP ANNOUNCE/RECORD (زي ffmpeg -f rtsp)"),
    "5": dict(name="hcnetsdk-dll", word="خمسة", desc="HCNetSDK.dll Voice Talk (بايثون 32-bit)"),
}
try:                                   # WAHA AI EYE: المخرجات في data/robot بدل جنب الكود
    import config as _C                # noqa: PLC0415
    OUT = _C.ROBOT_DATA / "talk_test"
    REPORT = _C.ROBOT_DATA / "talk_test_report.json"
except Exception:  # noqa: BLE001
    OUT = HERE / "talk_test"
    REPORT = HERE / "talk_test_report.json"
OUT.mkdir(parents=True, exist_ok=True)
GREETINGS.mkdir(parents=True, exist_ok=True)


def log(msg=""):
    print(msg, flush=True)


def make_beeps(k: int, out_wav: Path, freq: int = 880):
    """كلمة بديلة لو الـ TTS فشل: k صفارات (الطريقة 3 = 3 صفارات)"""
    import wave, math, struct
    sr = 16000
    with wave.open(str(out_wav), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
        frames = bytearray()
        for _ in range(k):
            frames += struct.pack(f"<{int(sr*0.35)}h", *[int(12000 * math.sin(2 * math.pi * freq * i / sr)) for i in range(int(sr * 0.35))])
            frames += b"\x00" * (2 * int(sr * 0.25))
        w.writeframes(bytes(frames))


def synth_word(word: str, out_wav: Path, repeat: int, key: str = "1") -> str:
    """نولّد جملة 'واحد، واحد، واحد' بـ TTS (Eleven → edge → Piper) — كاش في greetings/.
    edge-tts ساعات بيفشل مؤقتًا → 3 محاولات؛ ولو كله فشل: صفارات بعدد رقم الطريقة."""
    text = "، ".join([word] * repeat)
    if not out_wav.exists():
        import waha_tts
        eng = None
        for i in range(3):
            eng = waha_tts.synth(text, out_wav)
            if eng:
                return eng
            time.sleep(2.0 + i)
        make_beeps(int(key), out_wav)
        return f"beeps×{key} (TTS فشل)"
    return "cached"


def run_method(key: str, wav: Path, args, host: str, code: str, bind: str | None) -> dict:
    m = METHODS[key]
    log(f"\n━━━ طريقة {key}: {m['name']} — الكلمة «{m['word']}» ━━━")
    mic = None
    t_start = t_end = 0.0
    rec_path = OUT / f"{key}_{m['name']}.raw"
    if not args.no_mic:
        mic = wt.MicCapture(host, code, bind, rec_path, log=log)
        if mic.start():
            log(f"   🎙️ تسجيل المايك شغال ({type(mic.impl).__name__})")
        else:
            mic = None
    try:
        if mic:
            time.sleep(args.preroll)
            t_start = mic.now()
        t0 = time.perf_counter()
        if key == "1":
            r = wt.talk_backchannel(wav, codec="pcmu", transport="tcp", host=host, code=code, bind=bind, port=args.port, gain=args.gain, log=log)
        elif key == "2":
            r = wt.talk_backchannel(wav, codec="pcmu", transport="udp", host=host, code=code, bind=bind, port=args.port, gain=args.gain, log=log)
        elif key == "3":
            r = wt.talk_backchannel(wav, codec="pcma", transport="tcp", host=host, code=code, bind=bind, port=args.port, gain=args.gain, log=log)
        elif key == "4":
            r = wt.talk_rtsp_record(wav, host=host, code=code, bind=bind, port=args.port, gain=args.gain, log=log)
        else:
            r = wt.talk_hcnetsdk_dll(wav, host=host, code=code, port=args.sdk_port, log=log)
        t_end = t_start + (time.perf_counter() - t0) if mic else 0.0
        log(f"   ▶ {r.method}: {'✅' if r.ok else '❌'} مرحلة={r.stage} | {r.detail}")
        d = r.as_dict()
    except Exception as e:  # noqa: BLE001
        log(f"   ▶ استثناء: {type(e).__name__}: {e}")
        d = dict(method=m["name"], ok=False, stage="exception", detail=f"{type(e).__name__}: {e}", sent_seconds=0.0,
                 payload_type=None, transport="")
    if mic:
        time.sleep(args.postroll)
        dur = mic.stop()
        log(f"   ⏹️ المايك: {dur:.1f}ث مسجلة — بنحلل...")
        a = wt.analyze_raw(rec_path, t_start, t_end)
        heard = wt.transcribe_raw(rec_path, t_start, t_end)
        d.update(mic_seconds=round(dur, 1), mic_floor_db=a["floor_db"], mic_peak_db=a["peak_db"], mic_rise_db=a["rise_db"],
                 heard=heard, word=m["word"], mic_file=str(rec_path))
        log(f"   📊 الصوت: أرضية {a['floor_db']} dB → ذروة {a['peak_db']} dB (+{a['rise_db']} dB) | Whisper سمع: «{heard}»")
        if a["rise_db"] >= 12 and not heard.split(" (whisper")[0].strip():
            log("   ℹ️ الكاميرا بتكتم ماييكها أثناء التشغيل (AEC) — بيتسجّل أول ~200ms بس فالكلمة مش بتوصل لـ Whisper؛ القرار على ارتفاع الصوت")
    d.update(key=key, word=m["word"], desc=m["desc"])
    return d


def sdp_report(host: str, code: str, bind: str | None):
    c = wt.RtspClient(host, code, bind=bind, log=log)
    c.connect()
    try:
        for label, hdrs in (("DESCRIBE عادي", {"Accept": "application/sdp"}),
                            ("DESCRIBE + Require backchannel", {"Accept": "application/sdp", "Require": wt.BACKCHANNEL})):
            h, status, sdp = c.request("DESCRIBE", c.url, hdrs)
            log(f"\n── {label} → {status.strip()}")
            if " 200 " in status:
                text = sdp.decode("utf-8", "replace")
                log(text)
                p = wt.parse_sdp(sdp)
                tr, why = wt.pick_backchannel(p)
                log(f"→ تراكات: {[(t['kind'], t['dir'], t['pts'], t['rtpmaps']) for t in p['tracks']]}")
                log(f"→ backchannel: {tr['control'] if tr else None} — {why}")
            else:
                log(h.get("www-authenticate", [""]))
    finally:
        c.close()
    # OPTIONS — إيه الرسائل المدعومة (RECORD/ANNOUNCE؟)
    c = wt.RtspClient(host, code, bind=bind, log=log)
    c.connect()
    try:
        h, status, _ = c.request("OPTIONS", c.url)
        log(f"\n── OPTIONS → {status.strip()} | Public: {wt.RtspClient._one(h, 'public')}")
    finally:
        c.close()
    # ISAPI على 80 (مش متوقع على الموديل ده)
    try:
        import http.client
        conn = http.client.HTTPConnection(host, 80, timeout=4, source_address=(bind, 0) if bind else None)
        conn.request("GET", "/ISAPI/System/deviceInfo")
        resp = conn.getresponse()
        body = resp.read(400)
        log(f"\n── ISAPI /ISAPI/System/deviceInfo → HTTP {resp.status} | WWW-Authenticate: {resp.getheader('WWW-Authenticate')}")
        log(f"   {body[:200]!r}")
        conn.close()
    except Exception as e:  # noqa: BLE001
        log(f"\n── ISAPI بورت 80: {type(e).__name__}: {e}")


def print_table(results: list[dict]):
    log("\n╔══════════════════════════════════════════════════════════════════════════════╗")
    log("║  النتيجة — كل طريقة بكلمتها                                              ║")
    log("╠══════════════════════════════════════════════════════════════════════════════╣")
    log("║ # │ الطريقة          │ الكلمة  │ بروتوكول │ مرحلة     │ الصوت على السماعة    ║")
    log("╠───┼──────────────────┼─────────┼──────────┼───────────┼───────────────────────╣")
    for d in results:
        ok = "✅" if d["ok"] else "❌"
        if "mic_rise_db" in d:
            rise = d["mic_rise_db"]
            heard = (d.get("heard") or "").strip()
            import re as _re
            _n = lambda s: _re.sub(r"[أإآ]", "ا", s).replace("ة", "ه").replace("ى", "ي").strip()  # noqa: E731
            heard_base = heard.split(" (whisper")[0].strip()
            # مايك الكاميرا بيتكتم أثناء التشغيل (AEC) فبيوصل أول 200ms بس → القرار الأساسي على ارتفاع dB،
            # والكلمة من Whisper مكسب لو ظهرت (مايك خارجي / كاميرا من غير AEC)
            if rise >= 12 and heard_base and _n(d["word"]) in _n(heard_base):
                verdict = f"🔊 +{rise}dB «{heard_base[:12]}» ✓"
            elif rise >= 12:
                verdict = f"🔊 +{rise}dB"
            elif rise >= 6:
                verdict = f"🔉 +{rise}dB" + (f" «{heard_base[:10]}»" if heard_base else "")
            else:
                verdict = "🔇"
        else:
            verdict = "— (ما فيش مايك)"
        log(f"║ {d['key']} │ {d['method']:<16} │ {d['word']:<7} │ {ok} {str(d.get('transport') or ''):<6} │ {d['stage']:<9} │ {verdict:<21} ║")
    log("╚══════════════════════════════════════════════════════════════════════════════╝")
    log("🔊 = صوت طلع من السماعة والمايك التقطه (✓ = Whisper عرف الكلمة كمان) | 🔉 = صوت ضعيف | 🔇 = مفيش صوت")
    winners = [d for d in results if d["ok"] and d.get("mic_rise_db", 0) >= 12]
    if winners:
        log("\n✅ الطرق اللي طلّعت صوت فعليًا (المايك سجّله): " + ", ".join(f"{d['key']} ({d['method']})" for d in winners))
    elif all("mic_rise_db" not in d for d in results):
        proto = [d for d in results if d["ok"]]
        log("\n🔌 البروتوكول اكتمل للطرق: " + (", ".join(f"{d['key']} ({d['method']})" for d in proto) if proto else "ولا واحدة") +
            " — الصوت نفسه محتاج سماع/تسجيل مايك للتأكيد")
    else:
        log("\n❌ مفيش طريقة طلّعت صوت مسموع (لكن بص على مرحلة كل طريقة — اللي وصلت «stream» بروتوكول شغال)")


def main():
    ap = argparse.ArgumentParser(description="اختبار الكلام على سماعة الكاميرا — عدة طرق بكلمات مختلفة")
    ap.add_argument("--methods", default="1,2,3,4,5", help="أرقام الطرق (افتراضي كلها)")
    ap.add_argument("--check", action="store_true", help="فحص الوصول للكاميرا بس")
    ap.add_argument("--probe", action="store_true", help="عرض الـ SDP والتراكات المتاحة")
    ap.add_argument("--tone", action="store_true", help="نغمة بدل الكلام")
    ap.add_argument("--no-mic", action="store_true", help="من غير تسجيل المايك")
    ap.add_argument("--gain", type=float, default=1.6)
    ap.add_argument("--repeat", type=int, default=3, help="تكرار الكلمة")
    ap.add_argument("--preroll", type=float, default=1.0, help="ثواني تسجيل قبل الطريقة")
    ap.add_argument("--postroll", type=float, default=3.0, help="ثواني بعد الطريقة (latency RTSP)")
    ap.add_argument("--sdk-port", type=int, default=8000)
    ap.add_argument("--port", type=int, default=int(os.getenv("EZVIZ_RTSP_PORT", "554")), help="بورت RTSP (افتراضي 554)")
    ap.add_argument("--skip-check", action="store_true", help="تخطي فحص ARP/المنافذ (للتجربة على سيرفر وهمي)")
    args = ap.parse_args()

    host, code, serial = wt.camera_settings()
    bind = wt.lan_bind_ip(host)
    log(f"📷 الكاميرا {host}:{args.port} | الجهاز مربوط من {bind or '(من غير ربط)'}")
    if args.skip_check:
        notes = ["(الفحص متخطي)"]
        ok = True
    else:
        ok, notes = wt.check_camera(host, bind)
    for n in notes:
        log(f"   • {n}")
    if not ok:
        log("\n🛑 الكاميرا مش متاحة — شغّلها / وصّلها بالكهربا والشبكة وبعدين شغّل الاختبار تاني.")
        return 2
    if args.check:
        return 0
    if args.probe:
        sdp_report(host, code, bind)
        return 0

    keys = [k.strip() for k in args.methods.split(",") if k.strip() in METHODS]
    OUT.mkdir(exist_ok=True)
    results = []
    for k in keys:
        m = METHODS[k]
        try:
            if args.tone:
                wav = OUT / f"tone_{k}.wav"
                if not wav.exists():
                    import wave as _w
                    pcm = wt.tone_g711(2.5, 800 + 150 * int(k), 0.6, "pcmu")
                    # نحول G.711 لـ wav 16-bit (عشان تفضل نفس البايبلاين)
                    import struct as _s
                    with _w.open(str(wav), "wb") as w:
                        w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000)
                        w.writeframes(_s.pack(f"<{len(pcm)}h", *[int((~b & 0xFF) * 100) for b in pcm]))
            else:
                wav = GREETINGS / f"_talktest_{k}.wav"
                eng = synth_word(m["word"], wav, args.repeat, key=k)
                log(f"   🗣️ TTS «{m['word']}» → {wav.name} ({eng})")
            results.append(run_method(k, wav, args, host, code, bind))
        except Exception as e:  # noqa: BLE001
            log(f"   ✖ طريقة {k} فشلت: {type(e).__name__}: {e}")
            results.append(dict(key=k, method=m["name"], word=m["word"], ok=False, stage="setup", detail=str(e), transport="",
                                sent_seconds=0.0, payload_type=None))
        time.sleep(1.0)

    print_table(results)
    rep = REPORT
    rep.write_text(json.dumps({"host": host, "bind": bind, "time": time.strftime("%Y-%m-%d %H:%M:%S"), "results": results},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"\n📝 التقرير: {rep}")
    log(f"🎙️ تسجيلات المايك (raw s16le 16k mono): {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
