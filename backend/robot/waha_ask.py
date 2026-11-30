"""سؤال الاسم بالصوت — WAHA_ROBOT
================================
وش غريب (مش في المكتبة) → «ما اسمك؟» بالصوت → تسجيل الإجابة من مايك الجهاز
→ Whisper محلي (large-v3-turbo، CPU int8) يفكّها → ناخد الاسم → نسجّل الوجه بيه → «أهلاً يا <الاسم>».

الميكروفون: مايك الجهاز الافتراضي (sounddevice). الموديل موجود في كاش HuggingFace بتاع Jarvis AR.

من السطر (اختبار):
  py waha_ask.py "اسمي محمود"          → تنظيف النص لاسم
  py waha_ask.py --hear 4              → اسمع 4 ثواني من المايك وافكّها بـ Whisper
  py waha_ask.py --tts "اسمي أحمد"     → ولّد جملة اختبار، فكّها بـ Whisper، واستخرج الاسم
"""
from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path

import numpy as np

from waha_tts import CACHE, synth, play

WHISPER_MODEL = os.getenv("WAHA_WHISPER", "small")   # small: سريع (~1-2 ث على CPU) | turbo: أدق بس ~8-15 ث
SAMPLE_RATE = 16000
ASK_LISTEN = float(os.getenv("ASK_LISTEN", "4.0"))     # مدة الاستماع للإجابة
ASK_RETRY = 2                                           # محاولات السؤال
ASK_MIN_HITS = 15                                       # فريمات ثبات الوجه الغريب قبل السؤال (~1 ث)
ASK_COOLDOWN = float(os.getenv("ASK_COOLDOWN", "300")) # ثواني قبل ما نسأل نفس الوش تاني
PROMPTS = ["ما اسمك؟", "مش سمعتك كويس، اسمك إيه؟"]
CONFIRM_PROMPT = "ده اسمك صح؟"                         # عام (من غير الاسم) عشان يتولّد مرة واحدة
CONFIRM_IDX = len(PROMPTS)                             # مكانه في قائمة الجولات الجاهزة
CONFIRM_LISTEN = 2.5                                   # مدة الاستماع للتأكيد
CONFIRM_RETRY = 2                                      # تصحيح الاسم مرتين على الأكثر
NO_ANSWER = "مفيش رد، هرجع أسأل تاني لما تبان"
YES_WORDS = {"ايوه", "ايوة", "نعم", "صح", "اكيد", "تمام", "بلى", "yes", "yeah", "yep", "ok", "okay", "correct", "right", "ua"}
NO_WORDS = {"لا", "مش", "مو", "غلط", "no", "nope", "wrong", "لسه"}

# أماكن كاش HuggingFace المحتملة (كاش Jarvis AR على C: + D:)
_CANDIDATES = [os.getenv("WHISPER_CACHE"),
               os.path.join(os.path.expanduser("~"), ".cache", "huggingface", "hub"),
               r"D:\AI-Models\huggingface"]

# كلمات بنشيلها من أول الإجابة
_PREFIXES = {"اسمي", "اسمى", "اسمني", "انا", "اننى", "هو", "هي", "يعني", "بقولك", "قولت", "قولة", "اهلا", "أهلا",
             "السلام", "عليكم", "ورحمه", "ورحمة", "الله", "يا", "باشا", "سيدي", "فندم", "بس", "كده",
             "my", "name", "is", "i", "am", "im", "iam", "its", "it", "s", "the", "uh", "um", "well"}
_HALLUCINATIONS = {"اشترك", "القناة", "قناة", "البرنامج", "شكرا", "شكراً", "thanks", "subscribe"}


def _norm(w: str) -> str:
    """توحيد الحروف (أ إ آ → ا، ة → ه، ى → ي) + تشكيل + تطويل"""
    w = re.sub(r"[\u064B-\u0652\u0640]", "", w)
    w = re.sub(r"[أإآ]", "ا", w)
    return w.replace("ة", "ه").replace("ى", "ي").strip().lower()


def clean_name(text: str) -> str | None:
    """من «اسمي محمود» أو «أنا محمد أحمد» أو «my name is Sara» → الاسم (حتى كلمتين)، أو None"""
    if not text:
        return None
    t = re.sub(r"[^\w\s\u0600-\u06FF]", " ", text, flags=re.UNICODE)
    words = t.split()
    while words and _norm(words[0]) in _PREFIXES:
        words.pop(0)
    if not words:
        return None
    words = words[:2]
    if any(w.isdigit() or len(w) < 2 for w in words):
        return None
    if any(_norm(w) in _HALLUCINATIONS for w in words):
        return None
    return " ".join(words)


# ---------------------------------------------------------------------------
#  الصوت: تسجيل + تفكيك
# ---------------------------------------------------------------------------
def find_mic():
    """يرجع (sounddevice, رسالة) — أو (None, السبب)"""
    try:
        import sounddevice as sd  # noqa: WPS433
        devices = sd.query_devices()
        inputs = [(i, d) for i, d in enumerate(devices) if d["max_input_channels"] > 0]
        if not inputs:
            return None, "مفيش مايك على الجهاز"

        hostapis = sd.query_hostapis()

        # GM300 ظاهر كعدة واجهات. واجهة WDM-KS المباشرة كانت أقوى وأثبت
        # من MME الافتراضي، فنعيد توجيه المايك لها بدل الاعتماد على الجهاز الافتراضي.
        preferred = None
        for i, d in inputs:
            name = str(d["name"]).lower()
            hostapi = str(hostapis[d["hostapi"]]["name"]).lower()
            if "gm300" in name and "wdm-ks" in hostapi:
                preferred = i
                break
        if preferred is None:
            preferred = sd.default.device[0] if isinstance(sd.default.device, (tuple, list)) else sd.default.device
        if preferred is not None and preferred >= 0:
            try:
                sd.check_input_settings(device=preferred, channels=1, samplerate=SAMPLE_RATE)
                sd.default.device = (preferred, sd.default.device[1] if isinstance(sd.default.device, (tuple, list)) else None)
            except Exception:
                preferred = sd.default.device[0]

        print(f"🎙️ المايك المختار: {devices[preferred]['name']} (device {preferred})", flush=True)
        return sd, None
    except Exception as e:  # noqa: BLE001
        return None, f"sounddevice مش متاح ({e.__class__.__name__})"


_mic_err_ts = 0.0


_MIC_LOCK = threading.RLock()


def _record_unlocked(seconds: float, sd=None) -> np.ndarray | None:
    """نسخة record من غير قفل — الباب-public بيقفل عشان مايك واحد متفتحش مرتين"""
    global _mic_err_ts
    sd = sd or find_mic()[0]
    if sd is None:
        return None
    try:
        audio = sd.rec(int(seconds * SAMPLE_RATE), samplerate=SAMPLE_RATE, channels=1, dtype="float32")
        sd.wait()
        return audio[:, 0].copy()
    except Exception as e:  # noqa: BLE001
        now = time.time()
        if now - _mic_err_ts > 10:
            print(f"⚠️ تسجيل المايك فشل ({e.__class__.__name__}: {e})", flush=True)
            _mic_err_ts = now
        # الجهاز ممكن يكون محجوز من برنامج تاني (PortAudio -9996) → جرّب أي مايك تاني
        try:
            devices = sd.query_devices()
            cur = sd.default.device[0] if isinstance(sd.default.device, (tuple, list)) else sd.default.device
            cands = [i for i, d in enumerate(devices) if d["max_input_channels"] > 0 and i != cur]
            cands.sort(key=lambda i: 0 if "gm300" in str(devices[i]["name"]).lower() else 1)
            for idx in cands:
                try:
                    audio = sd.rec(int(seconds * SAMPLE_RATE), samplerate=SAMPLE_RATE, channels=1,
                                   dtype="float32", device=idx)
                    sd.wait()
                    sd.default.device = (idx, sd.default.device[1] if isinstance(sd.default.device, (tuple, list)) else None)
                    print(f"🎙️ المايك اتحوّل لجهاز {idx}: {devices[idx]['name']}", flush=True)
                    return audio[:, 0].copy()
                except Exception:  # noqa: BLE001
                    continue
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.15)      # كل المحاولات فشلت → خلّي الخيط يهدى شوية
        return None


def record(seconds: float, sd=None) -> np.ndarray | None:
    """يسجّل من مايك الجهاز. قفل مشترك مع كل الخيوط عشان GM300 مايتفتحش مرتين."""
    with _MIC_LOCK:
        return _record_unlocked(seconds, sd)


_whisper = None
_whisper_lock = threading.Lock()


def _local_model_dir(model: str) -> str | None:
    """يجيب فولدر snapshot جاهز فيه model.bin من كاش C:/D: — كاش C: (ملفات مسطّحة من hf_hub القديم)
    بيتبعه hf_hub الجديد كـ «incomplete» فبنعدّي الـ download ونمشي للموديل مباشرة."""
    try:
        from faster_whisper.utils import _MODELS
        repo = _MODELS.get(model, model)
    except Exception:  # noqa: BLE001
        repo = model
    folder = "models--" + repo.replace("/", "--")
    for base in _CANDIDATES:
        if not base:
            continue
        root = Path(base, folder, "snapshots")
        if not root.is_dir():
            continue
        for snap in root.iterdir():
            if (snap / "model.bin").is_file() and (snap / "config.json").is_file():
                return str(snap)
    return None


def load_whisper():
    """يحمّل Whisper مرة واحدة (خلفية) — CPU int8 زي Jarvis AR، من الفولدر المحلي مباشرة (بدون HF Hub)"""
    global _whisper
    with _whisper_lock:
        if _whisper is None:
            os.environ.setdefault("HF_HUB_OFFLINE", "1")
            os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
            from faster_whisper import WhisperModel
            t0 = time.perf_counter()
            local = _local_model_dir(WHISPER_MODEL)
            if local:
                _whisper = WhisperModel(local, device="cpu", compute_type="int8")
                src = local
            else:   # مفيش كاش → حمّل من HF Hub (هياخد وقت أول مرة)
                _whisper = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8")
                src = f"تنزيل {WHISPER_MODEL}"
            print(f"🧠 Whisper {WHISPER_MODEL} جاهز ({time.perf_counter() - t0:.1f}s) — {src}", flush=True)
    return _whisper


def transcribe(audio: np.ndarray) -> str:
    """يرجّع النص — لغة تلقائية، greedy للسرعة، VAD عشان السكوت ميرجعش كلام خيالي"""
    model = load_whisper()
    segments, _ = model.transcribe(
        np.asarray(audio, dtype=np.float32), language=None,
        beam_size=1, best_of=1, condition_on_previous_text=False,
        no_speech_threshold=0.6, vad_filter=True,
    )
    return " ".join(s.text.strip() for s in segments).strip()


def wav_duration(path: Path) -> float:
    """مدة wav 22kHz 16-bit أحادي من حجم الملف"""
    return path.stat().st_size / (22050 * 2) if path.exists() else 1.0


class Asker:
    """بيسأل الوش الغريب عن اسمه، وياخد الإجابة صوتيًا، ويسجّله — كله في ثريد منفصل
    عشان حلقة الكاميرا ماتقفش. poll() بتتنادى من الحلقة الرئيسية كل فريم (غير معلّقة)."""

    def __init__(self, greeter, cam, engine, register_fn, listen=ASK_LISTEN, cooldown=ASK_COOLDOWN, force=False):
        self.greeter = greeter
        self.cam = cam
        self.engine = engine
        self.register_fn = register_fn
        self.listen = listen
        self.cooldown = cooldown
        self.force = force            # اختيار: اسأل حتى الوجوه المعروفة
        self.on_register = None       # callable(name, track_id) بعد التسجيل والتحية — بيفتح الحوار
        self.sd, self.reason = find_mic()
        self.available = self.sd is not None
        self.status = ""              # نص يظهر على الـ HUD
        self.last_ask: dict[int, float] = {}
        self.busy = False
        self.registered: list[tuple[str, float]] = []
        self.prompts: list[Path] = []
        threading.Thread(target=self._preload, daemon=True).start()

    def _preload(self):
        """يولّد الجمل مسبقًا ويحمّل Whisper في الخلفية عشان أول سؤال يبقى سريع"""
        try:
            for i, p in enumerate(PROMPTS + [CONFIRM_PROMPT]):
                wav = CACHE / f"_ask_{i}.wav"
                try:
                    if not wav.exists():
                        synth(p, wav)
                    if wav.exists():
                        self.prompts.append(wav)
                except Exception as e:  # noqa: BLE001
                    print(f"⚠️ توليد الجملة «{p}» فشل ({e.__class__.__name__})")
            try:
                if not (CACHE / "_noanswer.wav").exists():
                    synth(NO_ANSWER, CACHE / "_noanswer.wav")
            except Exception as e:  # noqa: BLE001
                print(f"⚠️ توليد جملة اللارد فشل ({e.__class__.__name__})")
            load_whisper()
        except Exception as e:  # noqa: BLE001
            self.reason = f"التحضير فشل ({e.__class__.__name__}: {e})"
            print("⚠️", self.reason)

    def poll(self, tracks, now: float):
        """لو فيه وش غريب ثابت ولسه ما سألناهوش → ابدأ سؤال في الخلفية"""
        if not self.available or self.busy or len(self.prompts) < len(PROMPTS):
            return
        for t in tracks:
            if t.missed or t.hits < ASK_MIN_HITS:
                continue
            if not self.force:
                if t.name or len(t.votes) < 3 or not all(v is None for v in t.votes):
                    continue
            if now - self.last_ask.get(t.id, -1e9) < self.cooldown:
                continue
            self.last_ask[t.id] = now
            self.busy = True
            threading.Thread(target=self._flow, args=(t,), daemon=True).start()
            return

    def _say(self, wav: Path, pause: float = 0.4):
        play(wav)
        time.sleep(wav_duration(wav) + pause)

    def _listen_text(self, seconds: float) -> str | None:
        """يسجّل من المايك ويرجّع النص ('' = سكوت، None = المايك مش شغال)"""
        audio = record(seconds, self.sd)
        if audio is None:
            return None
        if np.abs(audio).max() <= 0.01:
            return ""
        return transcribe(audio)

    def _confirm(self, name: str) -> str:
        """«ده اسمك صح؟» → 'yes' | 'no' | اسم مصحّح | '' (مفيش رد)"""
        wav = self.prompts[CONFIRM_IDX]
        self._say(wav)
        text = self._listen_text(CONFIRM_LISTEN)
        if not text:
            return ""
        t = _norm(text)
        print(f"🎤 التأكيد: «{text}»")
        if any(t == y or t.startswith(y + " ") for y in YES_WORDS):
            return "yes"
        if any(t == n or t.startswith(n + " ") for n in NO_WORDS):
            return "no"
        # صدى التيتي إس / كلام جانبي بيطلع «Nam.» مثلًا — مفيش تصحيح إلا لو قال صراحة «اسمي X» / «أنا X»
        if re.search(r"(اسمي|اسم|انا|أنا|my|name)", t):
            fixed = clean_name(text)
            return fixed if fixed and fixed != name else "no"
        return ""

    def _flow(self, track):
        pending: list[tuple[str, int]] = []
        try:
            name = None
            for attempt in range(ASK_RETRY):
                self.status = f"🎙️ {PROMPTS[attempt]} (بيسمع {self.listen:.0f} ث...)"
                self._say(self.prompts[attempt])
                text = self._listen_text(self.listen)
                if text is None:
                    self.status = "🎙️ المايك مش شغال"
                    return
                name = clean_name(text)
                print(f"🎤 سمعت: «{text}»" + (f"  →  الاسم: «{name}»" if name else "  →  مفيش اسم"))
                if not name:
                    continue
                # تأكيد الاسم بالصوت عشان مكتشفش غلط (موديل small بيغلط في الأسماء أحيانًا)
                for _ in range(CONFIRM_RETRY):
                    self.status = f"🎙️ ده اسمك صح؟ ({name})"
                    ans = self._confirm(name)
                    if ans == "yes":
                        break
                    if ans and ans != "no":
                        print(f"   ↳ تصحيح الاسم: «{name}» → «{ans}»")
                        name = ans
                        continue
                    name = None
                    break
                if name:
                    break
            if not name:
                self.status = f"🎙️ {NO_ANSWER}"
                self._say(CACHE / "_noanswer.wav", pause=1.0)
                return
            self.status = f"📝 تسجيل «{name}»..."
            print(f"📝 تسجيل الوجه باسم «{name}»...")
            saved = self.register_fn(name, self.cam, self.engine, win=None, out_dir=None)
            if saved:
                self.registered.append((name, time.time()))
                if self.greeter is not None:
                    self.greeter.greet(name)
                pending.append((name, track.id))      # الحوار بيتفتح بعد ما المايك يفضى (تحت)
                self.status = f"📝 اتعمل حساب لـ «{name}» ({saved} بصمة) — أهلاً بيه"
                time.sleep(3.0)
            else:
                self.status = f"📝 ماتحفظتش بصمة لـ «{name}»"
                time.sleep(3.0)
        except Exception as e:  # noqa: BLE001
            self.status = f"🎙️ خطأ: {e.__class__.__name__}"
            print(f"⚠️ سؤال الاسم فشل: {e.__class__.__name__}: {e}")
            time.sleep(2.0)
        finally:
            self.status = ""
            self.busy = False
            if pending and self.on_register is not None:
                self.on_register(*pending[0])


if __name__ == "__main__":
    import sys

    def _log(msg):
        print(msg, flush=True)

    # استبدال log الرئيسي بـ print (لأننا standalone)
    args = sys.argv[1:]
    if args and not args[0].startswith("--"):
        print(f"«{args[0]}» → «{clean_name(' '.join(args))}»")
        for sample in ["اسمي سارة", "أنا محمد أحمد", "انا اسمى كريم", "my name is John", "اشترك في القناة", ""]:
            print(f"  {sample!r:28} → {clean_name(sample)!r}")
        sys.exit(0)
    if "--hear" in args:
        secs = float(args[args.index("--hear") + 1]) if len(args) > args.index("--hear") + 1 else 4.0
        sd, reason = find_mic()
        print(f"🎤 سمع {secs:.0f} ثواني من المايك... اتكلم دلوقتي" if sd else f"❌ {reason}")
        t0 = time.perf_counter()
        audio = record(secs, sd)
        print(f"   مستوى الصوت: {np.abs(audio).max():.3f}  ({time.perf_counter() - t0:.1f}s)")
        t0 = time.perf_counter()
        text = transcribe(audio)
        print(f"🧠 Whisper: «{text}» → «{clean_name(text)}»  ({time.perf_counter() - t0:.1f}s)")
    if "--tts" in args:
        sentence = " ".join(args[args.index("--tts") + 1:]) or "اسمي أحمد"
        wav = CACHE / "_ask_test.wav"
        print("توليد:", synth(sentence, wav))
        import wave
        with wave.open(str(wav), "rb") as wf:
            audio = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
            if wf.getframerate() != SAMPLE_RATE:
                audio = np.interp(np.linspace(0, len(audio) - 1, int(len(audio) * SAMPLE_RATE / wf.getframerate())),
                                  np.arange(len(audio)), audio).astype(np.float32)
        t0 = time.perf_counter()
        text = transcribe(audio)
        print(f"🧠 Whisper: «{text}» → «{clean_name(text)}»  ({time.perf_counter() - t0:.1f}s)")
