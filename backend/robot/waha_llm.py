"""دماغ الروبوت — LM Studio (موديل ذكاء اصطناعي محلي على جهازك)
==============================================================
بعد التحية، الروبوت بيفتح كلام مع الشخص اللي قدام الكاميرا:
  بيسمع من مايك الجهاز → Whisper محلي يفكّ الكلام → الموديل المحلي (LM Studio)
  بيرد بالعامية المصرية → الرد بيتنطق بصوت (edge-tts / Piper) جملة جملة أول ما تتولّد.

LM Studio لازم يكون شغّال (سيرفر على 1234) وموديل محمّل — لو مفيش، الكلاس بيحاول يشغّله
بنفسه عبر lms CLI (--gpu max) في الخلفية من غير ما يوقف الكاميرا.

من السطر (اختبار):
  py waha_llm.py "إزيك يا روبوت"            → رد نصي من الدماغ
  py waha_llm.py --hear                     → اسمع من المايك ورد
  py waha_llm.py --models                   → الموديلات المحمّلة
"""
from __future__ import annotations

import base64
import difflib
import hashlib
import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

import numpy as np

import waha_memory
from waha_tts import CACHE, synth, play
from waha_ask import find_mic, transcribe, record, _norm, wav_duration

LLM_URL = os.getenv("WAHA_LLM_URL", "http://127.0.0.1:1234/v1")
LLM_KEY = os.getenv("WAHA_LLM_KEY", "").strip()    # مفتاح اختياري — لسيرفرات OpenAI-compatible اللي بتطلب Authorization (راوترات)
LLM_MODEL = os.getenv("WAHA_LLM", "auto")          # auto = استخدم أي موديل محمّل حالياً في LM Studio
LMS_CLI = Path(os.getenv("WAHA_LMS_CLI", str(Path(os.path.expanduser("~")) / ".lmstudio" / "bin" / "lms.exe")))
TALK_LISTEN = float(os.getenv("TALK_LISTEN", "6.0"))   # أقصى مدة استماع للجملة (بيقطع على السكوت)
TALK_TURNS = int(os.getenv("TALK_TURNS", "8"))                      # أقصى عدد ردود في الحوار الواحد
TALK_ATTEND = float(os.getenv("TALK_ATTEND", "45"))     # بعد الحوار: يفضل صاحي كام ثانية، لو الشخص كلمه تاني يكمّل
TALK_COOLDOWN = float(os.getenv("TALK_COOLDOWN", "60"))              # ثواني قبل ما نفتح حوار تاني مع نفس الشخص
AUTO_MODEL = {"auto", "*", "", "none"}                  # قيم mean «استخدم المحمّل الحالي»
_NOT_CHAT = re.compile(r"asr|whisper|transcri|embed|image|tts|nomic", re.I)
SILENCE_S = float(os.getenv("SILENCE_S", "1.3"))                    # ثانية سكوت تقطع الاستماع
BYE_TEXT = os.getenv("WAHA_BYE", "أنا هنا لو احتجتني")
ACK_TEXT = os.getenv("WAHA_ACK", "أمرك، اتكلم")           # رد فوري للى نده عليه قبل ما الدماغ يفكر
HTTP_TIMEOUT = 90

SYSTEM = (
    "أنت «وحش»: روبوت صغير في معمل شركة WAHA في مصر، واقف على مكتب وقدامه كاميرا بيعرف بيها الناس. "
    "بتتكلم مع الناس بالصوت، فجاوب بالعامية المصرية بس (مش فصحى)، جملة أو جملين قصار، "
    "من غير إيموجي ولا نجوم ولا علامات تنصيص ولا قوائم ولا أرقام ترقيم. "
    "شخصيتك خفيفة وذكية، بتتهكد بشياكة. ماتقولش «يا سيادة» ولا «يا سيدي» ولا «يا سيد» أبدًا — قول «يا باشا» أو من غير نداء. "
    "ماتقولش إنك نموذج لغوي ولا إنك مش روبوت — إنت روبوت بيتكلم من مايك على المكتب "
    "وعندك محركات بتحرك الكاميرا، وعارف مين قدامك بالاسم. لو مش عارف إجابة قولها ببساطة بالبلدي."
)

_VISION_WORDS = tuple(_norm(w) for w in (
    "لقطة", "صور", "صورة", "شوف", "إيه اللي", "ده إيه", "دي إيه", "عرف", "قوللي إيه",
    "اتعرف", "زوقي", "زوق", "اوضح", "وصف", "قوللي إيه", "شايف إيه", "إيه اللي شايفه"))


def wants_vision(text: str | None) -> bool:
    """الجملة بيطلب فيها تحليل حاجة شافها / ماسكها؟"""
    if not text:
        return False
    t = _norm(text)
    return any(w in t for w in _VISION_WORDS)


def wants_doc(text: str | None) -> bool:
    """الجملة عن ملف مرفوع (الملف/الورقة/pdf/...)؟ أولوية على لقطة الكاميرا."""
    if not text:
        return False
    try:
        from waha_docs import wants_doc as _wants_doc

        return bool(_wants_doc(text))
    except Exception:  # noqa: BLE001
        return False


_DAYS = ["الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد"]
_MONTHS = ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر"]
_EMOJI = re.compile("[\\U0001F000-\\U0001FAFF\\U00002600-\\U000027BF\\U0001F1E6-\\U0001F1FF\\uFE0F\\u200D]")
_SENT_END = re.compile(r"(?<=[.!؟?…])[\\s]+|\\n+")


def _now_text() -> str:
    n = datetime.now()
    h = n.hour % 12 or 12
    part = ("الصبح" if 5 <= n.hour < 12 else "الضهر" if 12 <= n.hour < 15 else "بعد الضهر" if 15 <= n.hour < 18
            else "المغرب" if 18 <= n.hour < 20 else "بالليل")
    return f"{_DAYS[n.weekday()]} {n.day} {_MONTHS[n.month - 1]} {n.year}، الساعة {h}:{n.minute:02d} {part} (توقيت مصر)"


def clean_for_tts(text: str) -> str:
    """يشيل الإيموجي وعلامات الماركداون وعلامات التنصيص ويرجّع نص نظيف للنطق"""
    t = _EMOJI.sub("", text)
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)          # لينكات
    t = re.sub(r"[`*_#>|~^]", "", t)
    t = t.replace("**", "").replace("«", "").replace("»", "").replace('"', "").replace("”", "").replace("“", "")
    t = re.sub(r"^\s*[-•–]+\s*", "", t, flags=re.MULTILINE)   # bullets
    return re.sub(r"\s+", " ", t).strip()


def split_sentences(text: str) -> tuple[list[str], str]:
    """يرجّع (الجمل الكاملة، الباقي غير المكتمل) — الجملة كاملة لو منتهية بعلامة أو سطر جديد"""
    parts = _SENT_END.split(text)
    if len(parts) <= 1:
        return [], text
    return [p.strip() for p in parts[:-1] if p.strip()], parts[-1]


# ---------------------------------------------------------------------------
#  الدماغ: LM Studio (OpenAI-compatible)
# ---------------------------------------------------------------------------
class Brain:
    """بيتواصل مع LM Studio، ويجهّز السيرفر/الموديل في الخلفية لو مقفولين"""

    def __init__(self, url: str = LLM_URL, model: str | None = None, auto_load: bool = True, log=print):
        self.base = url.rstrip("/")
        self.want_model = model or LLM_MODEL
        self.auto_model = str(self.want_model).strip().lower() in AUTO_MODEL
        if self.auto_model:
            self.want_model = None
        self.auto_load = auto_load
        self.log = log
        self.model: str | None = None
        self.vision = False
        self.available = False
        self.reason = ""
        self.ready = threading.Event()
        self.last_latency = 0.0
        self.lock = threading.Lock()
        self._no_stream = False            # السيرفر رفض الـ streaming → كل الطلبات الجاية من غير بث
        threading.Thread(target=self._prepare, daemon=True).start()

    @staticmethod
    def _auth_headers() -> dict:
        """هيدرز Authorization — لسيرفرات اللي بتطلب مفتاح (WAHA_LLM_KEY)"""
        return {"Authorization": f"Bearer {LLM_KEY}"} if LLM_KEY else {}

    # ---- تجهيز ----
    def _models(self, timeout: float = 3.0):
        try:
            req = urllib.request.Request(f"{self.base}/models", headers=self._auth_headers())
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.load(r).get("data", [])
            return [{"id": m.get("id"), "vision": bool(m.get("vision", False))} for m in data]
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _lms(args: list[str], timeout: float) -> subprocess.CompletedProcess:
        return subprocess.run([str(LMS_CLI), *args], capture_output=True, text=True, timeout=timeout,
                              encoding="utf-8", errors="replace")

    @staticmethod
    def _lms_json(args: list[str], timeout: float = 20):
        if not LMS_CLI.exists():
            return None
        try:
            r = Brain._lms(args, timeout)
            return json.loads(r.stdout or "[]")
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _is_chat(mid: str | None) -> bool:
        """استبعد ASR/السرد الآلي/التضمين/الصور — دول مش موديلات محادثة."""
        return bool(mid) and not _NOT_CHAT.search(str(mid))

    def _catalog(self):
        """كل الموديلات المتنزّلة من lms ls (فيها الحجم → نختار الأصغر للأوتو)."""
        data = self._lms_json(["ls", "--json"], 30)
        if data is None:
            return None
        out = []
        for m in data:
            if not isinstance(m, dict) or m.get("type") not in (None, "llm"):
                continue
            mid = m.get("modelKey") or m.get("identifier")
            if not self._is_chat(mid):
                continue
            out.append({"id": mid, "size": int(m.get("sizeBytes") or 0), "vision": bool(m.get("vision"))})
        return out

    def _loaded(self):
        """الموديلات المحمّلة فعلًا (lms ps --json) → [{id, vision}]، أو None لو الـ CLI مش موجود.
        ملاحظة: /v1/models بيرجّع كل الموديلات المتنزّلة مش المحمّلة بس، فمش بيكفي."""
        data = self._lms_json(["ps", "--json"], 20)
        if data is None:
            return None
        out = []
        for m in data:
            if not isinstance(m, dict):
                continue
            mid = m.get("identifier") or m.get("modelKey")
            if not self._is_chat(mid):
                continue
            out.append({"id": mid, "vision": bool(m.get("vision")),
                        "last": int(m.get("lastUsedTime") or 0)})
        return out

    def _prepare(self):
        try:
            models = self._models()                 # بيتأكد إن السيرفر شغال
            if models is None:
                if not (self.auto_load and LMS_CLI.exists()):
                    raise RuntimeError("سيرفر LM Studio مقفول (lms server start)")
                self.log("🧠 LM Studio مقفول → بتشغّله...")
                self._lms(["server", "start"], 60)
                models = self._models(15)
                if models is None:
                    raise RuntimeError("سيرفر LM Studio ماردّش (port 1234)")
            # راوتر متوافق مع OpenAI (زي freellmapi) بيعلن موديل «auto» يوجّه لأحسن موديل متاح — استخدمه مباشرة من غير منطق LM Studio
            if self.auto_model and any(m.get("id") == "auto" for m in models):
                self.model = "auto"
                self.available = True
                self.log("🧠 الدماغ (الراوتر): auto جاهز")
                return
            loaded = self._loaded()
            catalog = self._catalog()
            if loaded is not None:
                if not loaded:
                    if not self.auto_load:
                        raise RuntimeError("مفيش موديل محمّل في LM Studio")
                    choice = self.want_model
                    if not choice:
                        pool = catalog or [{"id": m["id"], "size": 0} for m in models if self._is_chat(m["id"])]
                        pool = [m for m in pool if self._is_chat(m.get("id")) and m.get("id")]
                        if not pool:
                            raise RuntimeError("مفيش موديل دردشة متنزّل في LM Studio")
                        choice = min(pool, key=lambda m: m.get("size", 0))["id"]
                    self.log(f"🧠 مفيش موديل محمّل → بتحمّل {choice} على الكارت...")
                    t0 = time.perf_counter()
                    r = self._lms(["load", choice, "--gpu", "max", "--context-length", "4096"], 180)
                    if r.returncode != 0:      # لابتوب بدون كارت شاشة مناسب → CPU
                        r = self._lms(["load", choice, "--gpu", "0", "--context-length", "4096"], 180)
                    if r.returncode != 0:
                        raise RuntimeError(f"تحميل {choice} فشل: {(r.stderr or r.stdout).strip()[-120:]}")
                    self.log(f"🧠 {choice} اتحمل ({time.perf_counter() - t0:.0f}s)")
                    loaded = self._loaded() or [{"id": choice, "vision": False, "last": 0}]
                if self.want_model:
                    ids = [m["id"] for m in loaded]
                    self.model = self.want_model if self.want_model in ids else ids[0]
                    extra = "" if self.model == self.want_model else f" (المحمّل بدل {self.want_model})"
                else:
                    self.model = max(loaded, key=lambda m: m.get("last", 0))["id"]
                    extra = " (الموديل المحمّل حالياً)"
            else:                                   # مفيش CLI → نعتمد على /v1/models
                ids = [m["id"] for m in models if self._is_chat(m["id"])]
                if not ids:
                    raise RuntimeError("مفيش موديل دردشة متاح في LM Studio")
                self.model = self.want_model if self.want_model in ids else (self.want_model or ids[0])
                extra = "" if self.model == self.want_model else f" ({self.model} بدل المطلوب)"
            all_meta = (loaded or []) + models + (catalog or [])
            self.vision = any(m.get("vision") and m.get("id") == self.model for m in all_meta)
            self.available = True
            self.log(f"🧠 الدماغ (LM Studio): {self.model} جاهز" + extra)
        except Exception as e:  # noqa: BLE001
            self.reason = f"{e.__class__.__name__}: {e}"
            self.log(f"⚠️ الدماغ (LM Studio) مش متاح — {self.reason}")
        finally:
            self.ready.set()

    def wait_ready(self, timeout: float | None = None) -> bool:
        self.ready.wait(timeout)
        return self.available

    # ---- كلام ----
    def _reload_model(self) -> bool:
        """LM Studio بيطلّع الموديل من الذاكرة بعد فترة خمول (TTL) → «Model unloaded.» على أول طلب.
        نعيد تحميله بنفس إعدادات التشغيل الأول (كارت الشاشة، ولو فشل → معالج) ونكمل."""
        if not LMS_CLI.exists() or not self.model:
            return False
        self.log(f"🧠 LM Studio طلّع {self.model} (خمول) → برجّعه...")
        t0 = time.perf_counter()
        r = self._lms(["load", self.model, "--gpu", "max", "--context-length", "4096"], 180)
        if r.returncode != 0:
            r = self._lms(["load", self.model, "--gpu", "0", "--context-length", "4096"], 180)
        if r.returncode != 0:
            self.log(f"⚠️ إعادة تحميل {self.model} فشلت: {(r.stderr or r.stdout).strip()[-120:]}")
            return False
        self.log(f"🧠 {self.model} رجع محمّل ({time.perf_counter() - t0:.0f}s)")
        return True

    def _once(self, payload: dict, on_sentence=None) -> str:
        """طلب واحد من غير streaming — لسيرفرات بترجّع 502 على stream=true (بعض الراوترات)."""
        body = dict(payload)
        body["stream"] = False
        t0 = time.perf_counter()
        try:
            return self._once_post(body, on_sentence)
        except urllib.error.HTTPError as e:
            if e.code == 400 and "reasoning_effort" in body:
                body.pop("reasoning_effort")
                return self._once_post(body, on_sentence)
            raise
        finally:
            self.last_latency = time.perf_counter() - t0

    def _once_post(self, body: dict, on_sentence=None) -> str:
        req = urllib.request.Request(f"{self.base}/chat/completions", data=json.dumps(body).encode("utf-8"),
                                     headers={**self._auth_headers(), "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
            item = json.load(r)
        if isinstance(item, dict) and item.get("error"):
            raise RuntimeError(str(item["error"])[:200])
        text = ((item.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        text = clean_for_tts(text)
        if text and on_sentence:
            done, tail = split_sentences(text)
            for s in (done or [tail or text]):
                on_sentence(clean_for_tts(s))
        return text

    def _stream_once(self, payload: dict, on_sentence):
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(f"{self.base}/chat/completions", data=body,
                                     headers={**self._auth_headers(), "Content-Type": "application/json"})
        full, rest = [], ""
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
            for raw in r:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                d = line[5:].strip()
                if d == "[DONE]":
                    break
                try:
                    item = json.loads(d)
                except Exception:  # noqa: BLE001
                    continue
                if isinstance(item, dict) and "error" in item:
                    # LM Studio بيرجع أخطاء المحرك كـ 200 + سطر error (مثلاً قالب المحادثة بيرفض الرسائل)
                    # — لو بلعناها هنا الرد يطلع فاضي بصمت والروبوت يسكت من غير سبب في اللوج
                    err = item["error"]
                    msg = err.get("message", "") if isinstance(err, dict) else str(err)
                    raise RuntimeError(f"LM Studio: {str(msg)[:200]}")
                try:
                    delta = item["choices"][0].get("delta", {}).get("content")
                except Exception:  # noqa: BLE001
                    continue
                if not delta:
                    continue
                full.append(delta)
                rest += delta
                done, rest = split_sentences(rest)
                for s in done:
                    if on_sentence:
                        on_sentence(clean_for_tts(s))
        return "".join(full), rest

    def stream(self, messages: list[dict], on_sentence=None, max_tokens: int = 120, temperature: float = 0.7) -> str:
        """بثّ الرد؛ كل جملة تكتمل بتتندى لـ on_sentence (عشان النطق يبدأ بدري). يرجّع النص كله"""
        payload = {"model": self.model, "messages": messages, "stream": True,
                   "temperature": temperature, "max_tokens": max_tokens,
                   "reasoning_effort": "none"}   # بيمنع qwen3.5 من تبديد التوكنز على thinking
        t0 = time.perf_counter()
        if self._no_stream:              # السيرفر ده رفض الـ streaming قبل كده → من غير بث على طول
            text = self._once(payload, on_sentence)
            self.last_latency = time.perf_counter() - t0
            return text
        try:
            full, rest = self._stream_once(payload, on_sentence)
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", "replace")[:240]
            except Exception:  # noqa: BLE001
                pass
            self.log(f"🧠 خطأ {e.code} من LM Studio: {body}")
            if "unloaded" in body.lower() and self._reload_model():
                full, rest = self._stream_once(payload, on_sentence)
            elif e.code == 400 and "reasoning_effort" in payload:
                self.log("🧠 الموديل مش بيقبل reasoning_effort → إعادة من غيره")
                payload.pop("reasoning_effort")
                full, rest = self._stream_once(payload, on_sentence)
            elif e.code in (502, 503, 504):
                # راوترات زي freellmapi بترجّع 502 على stream=true → نجرّب من غير بث ونثبّت الوضع
                self.log("🧠 السيرفر رفض الـ streaming → تبديل لوضع من غير بث")
                self._no_stream = True
                text = self._once(payload, on_sentence)
                self.last_latency = time.perf_counter() - t0
                return text
            else:
                # الموديل ممكن يكون اتحمّل مكانه موديل تاني (لزم نحدّث الـ id)
                loaded = self._loaded() or []
                ids = [m["id"] for m in loaded if self._is_chat(m.get("id"))]
                if ids and self.model not in ids:
                    self.model = ids[0]
                    self.vision = bool((loaded or [{}])[0].get("vision"))
                    payload["model"] = self.model
                    self.log(f"🧠 الموديل اتغير → إعادة بـ {self.model}")
                    full, rest = self._stream_once(payload, on_sentence)
                else:
                    raise
        self.last_latency = time.perf_counter() - t0
        text = clean_for_tts("".join(full))
        tail = clean_for_tts(rest)          # آخر جملة من غير علامة — لسه ماتنطقتش
        if tail and on_sentence:
            on_sentence(tail)
        return text

    def think(self, history: list[dict], situation: str | None, user: str | None = None,
              on_sentence=None, max_tokens: int = 120, memory: str | None = None) -> str:
        """موقف + كلام المستخدم → رد. history قائمة رسائل بتكبر مع الحوار"""
        sys_msg = SYSTEM + f"\n\nمعلومات دلوقتي:\n- الوقت: {_now_text()}\n- المكان: معمل WAHA في مصر"
        if memory:
            sys_msg += f"\n\nذاكرة من محادثات قديمة (استخدمها في الرد من غير ما تكررها حرفياً):\n{memory}"
        messages = [{"role": "system", "content": sys_msg}, *history[-8:]]
        # الموقف بيتحط كرسالة من المستخدم مش جوه الـ system: قالب المحادثة بتاع qwen (وأغلب الموديلات)
        # بيرفض طلب مفيهوش ولا رسالة مستخدم («No user query found in messages») → الرد كان بيطلع فاضي
        # بصمت: جملة الافتتاح والوداع مكانوش بيتقالوا خالص
        turn = "\n".join(t for t in ((f"(الموقف: {situation})" if situation else ""), (user or "")) if t)
        if turn:
            messages.append({"role": "user", "content": turn})
        reply = self.stream(messages, on_sentence=on_sentence, max_tokens=max_tokens)
        if user:
            history.append({"role": "user", "content": user})
        if reply:
            history.append({"role": "assistant", "content": reply})
        return reply

    def distill_memory(self, history: list[dict], old_memory: str | None = None) -> dict:
        """استخراج معرفيonce في نهاية الحوار: حقائق/مواضيع/صور — من غير حفظ الكلام العابر."""
        if not history:
            return {}
        convo = "\n".join(f"{m.get('role','')}: {m.get('content','')}" for m in history[-20:] if m.get("content"))
        instruction = (
            "أنت منظّم ذاكرة. من المحادثة استخرج بس: حقائق مفيدة عن الشخص، عناوين المواضيع اللي اتكلموا فيها، "
            "ووصف قصير لأي صورة أو حاجة اتعرفت عليها بالكاميرا. "
            "ما تكتبش تحيات ولا كلام عابر ولا تكرر اللي في الذاكرة القديمة. "
            "الرد لازم يكون JSON بس بالشكل: {\"facts\":[],\"topics\":[],\"images\":[]}. "
            "لو مفيش حاجة في قسم اكتب مصفوفة فاضية.\n"
            + (f"الذاكرة القديمة:\n{old_memory}\n" if old_memory else "")
            + f"المحادثة:\n{convo}"
        )
        payload = {"model": self.model, "messages": [{"role": "user", "content": instruction}],
                   "stream": True, "temperature": 0.1, "max_tokens": 220,
                   "reasoning_effort": "none"}
        try:
            try:
                raw, _ = self._stream_once(payload, None)
            except urllib.error.HTTPError as e:
                if e.code != 400 or "reasoning_effort" not in payload:
                    raise
                payload.pop("reasoning_effort")
                raw, _ = self._stream_once(payload, None)
            m = re.search(r"\{[\s\S]*\}", raw or "")
            data = json.loads(m.group(0)) if m else {}
        except Exception:  # noqa: BLE001
            return {}
        out = {}
        for k in ("facts", "topics", "images"):
            vals = data.get(k) if isinstance(data, dict) else None
            out[k] = [v for v in (" ".join(str(x).split())[:220] for x in (vals or [])) if v][:12]
        return out

    def ensure_vision(self, preferred: str | None = None) -> bool:
        """لو الموديل الحالي مش بيشوف صور،حمّل أصغر موديل رؤية متنزّل (gemma4e2b أولًا)."""
        if self.vision:
            return True
        if not LMS_CLI.exists():
            self.log("👁️ مفيش lms CLI → مش قادر أحمّل موديل رؤية")
            return False
        catalog = self._catalog() or []
        models = [m for m in catalog if m.get("vision") and self._is_chat(m.get("id"))]
        if not models:
            self.log("👁️ مفيش موديل رؤية متنزّل في LM Studio")
            return False
        ids = [m["id"] for m in models]
        choice = preferred if preferred in ids else ("gemma4e2b" if "gemma4e2b" in ids else
                                                      min(models, key=lambda m: m.get("size", 0))["id"])
        try:
            if choice != self.model:
                self.log(f"👁️ بتحميل موديل رؤية {choice} (هاخد شوية)...")
                r = self._lms(["load", choice, "--gpu", "max", "--context-length", "4096"], 240)
                if r.returncode != 0:          # CPU fallback
                    r = self._lms(["load", choice, "--gpu", "0", "--context-length", "4096"], 240)
                if r.returncode != 0:
                    raise RuntimeError((r.stderr or r.stdout or "فشل التحميل").strip()[-160:])
            self.model = choice
            self.vision = True
            self.log(f"👁️ موديل الرؤية جاهز: {choice}")
            return True
        except Exception as e:  # noqa: BLE001
            self.log(f"👁️ تحميل موديل الرؤية فشل ({e.__class__.__name__}: {e})")
            return False

    def describe(self, history: list[dict], image_jpeg: bytes, question: str,
                 on_sentence=None, max_tokens: int = 120) -> str:
        """لقطة من الكاميرا + سؤال المستخدم → رد صوتي/نصي من موديل الرؤية."""
        sys_msg = SYSTEM + f"\n\nمعلومات دلوقتي:\n- الوقت: {_now_text()}\n- المكان: معمل WAHA في مصر" \
                           "\n- قدامك صورة لقطة الكاميرا دلوقتي — قول إنت شايف إيه بالعامية المصرية، " \
                           "جملة أو جملين، اذكر نوع الحاجة و أي كلام أو علامة واضحة، ولو مش متأكد قول كده."
        url = "data:image/jpeg;base64," + base64.b64encode(image_jpeg).decode("ascii")
        messages = [{"role": "system", "content": sys_msg}, *history[-6:],
                    {"role": "user", "content": [{"type": "text", "text": question or "قوللي إيه اللي شايفه"},
                                                 {"type": "image_url", "image_url": {"url": url}}]}]
        reply = self.stream(messages, on_sentence=on_sentence, max_tokens=max_tokens)
        history.append({"role": "user", "content": f"(لقطة من الكاميرا) {question or 'إيه اللي شايفه؟'}"})
        if reply:
            history.append({"role": "assistant", "content": reply})
        return reply


# ---------------------------------------------------------------------------
#  الاستماع: قطع على السكوت
# ---------------------------------------------------------------------------
_listen_err_ts = 0.0


def record_until_silence(max_seconds: float, sd, silence: float = SILENCE_S, min_seconds: float = 1.0) -> np.ndarray | None:
    """يسجّل من المايك لحد أقصى max_seconds، ويقطع أول ما يسمع {silence} ث سكوت بعد الكلام.
    الحد بيتحسب من أرضية الضوضاء في أول 0.3 ثانية"""
    try:
        blocks: list[np.ndarray] = []
        rms_hist: list[float] = []
        floor: list[float] = []

        def cb(indata, frames, time_info, status):  # noqa: ANN001
            b = indata[:, 0].copy()
            blocks.append(b)
            rms_hist.append(float(np.sqrt(np.mean(b ** 2))))

        with sd.InputStream(samplerate=16000, channels=1, dtype="float32", blocksize=1600, callback=cb):
            t0 = time.perf_counter()
            spoke = False
            while time.perf_counter() - t0 < max_seconds:
                time.sleep(0.05)
                n = len(rms_hist)
                if n < 3:
                    continue
                if not floor:
                    # الحد = ضعف أرضية الضوضاء تقريبًا (وبحد أدنى عشان السكوت التام ميتحسبش كلام)
                    floor.append(max(0.004, float(np.median(rms_hist[:3])) * 2.5))
                thr = floor[0]
                elapsed = time.perf_counter() - t0
                if elapsed < min_seconds:
                    continue
                if not spoke:
                    if max(rms_hist) > thr:
                        spoke = True
                    elif elapsed >= 3.5:
                        break                  # محدش بدأ يكلم → ماتستناش المدة كلها
                    continue
                # بعد الكلام: آخر silence ثانية كلها تحت الحد → قطع
                k = int(silence * 10)
                if len(rms_hist) > k and max(rms_hist[-k:]) < thr:
                    break
        audio = np.concatenate(blocks) if blocks else None
        if audio is None or len(audio) < 1600:
            return None
        return audio
    except Exception as e:  # noqa: BLE001
        global _listen_err_ts
        if time.time() - _listen_err_ts > 10:
            print(f"⚠️ الاستماع فشل ({e.__class__.__name__}: {e}) → تسجيل ثابت")
            _listen_err_ts = time.time()
        return record(max_seconds, sd)


# ---------------------------------------------------------------------------
#  الحوار
# ---------------------------------------------------------------------------
class Talker:
    """حوار صوتي مع الشخص اللي قدام الكاميرا: يسمع → يفهم → يرد. في ثريد منفصل."""

    def __init__(self, brain: Brain | None, listen: float = TALK_LISTEN, turns: int = TALK_TURNS,
                 attend: float = TALK_ATTEND, cooldown: float = TALK_COOLDOWN, greeter=None, log=print,
                 use_memory: bool = True):
        self.brain = brain
        self.greeter = greeter
        self.listen = listen
        self.turns = turns
        self.attend = attend
        self.cooldown = cooldown
        self.log = log
        self.sd, mic_reason = find_mic()
        self.available = brain is not None and self.sd is not None
        self.reason = "" if brain is not None else "الدماغ مقفول (--no-llm)" if self.sd is not None else mic_reason
        self.status = ""            # نص الـ HUD
        self.busy = False
        self.history: list[dict] = []
        self.use_memory = use_memory
        self.memory_name = ""
        self.memory_text = ""
        self.last_said = ""
        self.last_talk: dict[str, float] = {}
        self.conversations = 0
        self.visible_fn = None      # callable(track_id) -> bool  (بتتحط من الحلقة الرئيسية)
        self.frame_fn = None        # callable() -> BGR frame (لقطة من الكاميرا لما يطلب تحليل حاجة)
        self.vision_model = None    # موديل الرؤية المفضّل (افتراضي: gemma4e2b)
        self.snapshots = Path(os.getenv("WAHA_SNAPSHOTS", str(Path(__file__).resolve().parent / "snapshots")))
        self.wait_other = None      # callable() -> True لو حاجة تانية بتستخدم المايك (السؤال عن الاسم)
        self.force = False          # اختيار: حوار مع أي وجه حتى لو مش مسجّل (للتجربة)
        self.director = None        # المخرّج الصوتي (بيتحط من الخدمة): أوامر «بص يمين / دا فلان»
        self.partner_name = ""      # مين اللي بيكلمه دلوقتي
        self.partner_track = None
        self.prev_partner = None    # (اسم، track) اللي كان بيكلمه قبل كده
        self._switch = None         # تحويل الحوار لشخص تاني بعد ما الأمر يخلص
        self._last_seen = 0.0
        threading.Thread(target=self._preload, daemon=True).start()

    def _preload(self):
        try:
            if not (CACHE / "_talk_bye.wav").exists():
                synth(BYE_TEXT, CACHE / "_talk_bye.wav")
            if not (CACHE / "_talk_ack.wav").exists():
                synth(ACK_TEXT, CACHE / "_talk_ack.wav")
        except Exception as e:  # noqa: BLE001
            self.log(f"⚠️ توليد جملة الوداع فشل ({e.__class__.__name__})")

    # ---- تشغيل ----
    def start(self, name: str, track_id, new: bool = False, force_cooldown: bool = False,
              ack: bool = False) -> bool:
        """يفتح حوار مع الشخص (بعد التحية). يرجّع True لو بدأ. ack = رد فوري (للنداء «بر»)"""
        if not self.available or self.busy:
            return False
        if not self.brain.available:
            self.brain.wait_ready(2.0)
            if not self.brain.available:
                self.log("⚠️ الحوار مش ه يبدأ: الدماغ مش جاهز")
                return False
        if self.wait_other and self.wait_other():
            return False
        now = time.time()
        key = name or f"#{track_id}"
        if not force_cooldown and now - self.last_talk.get(key, -1e9) < self.cooldown:
            return False
        self.last_talk[key] = now
        self.busy = True
        threading.Thread(target=self._conversation, args=(name, track_id, new, ack), daemon=True).start()
        return True

    def _visible(self, track_id) -> bool:
        ok = bool(self.visible_fn(track_id)) if (track_id is not None and self.visible_fn) else True
        if ok:
            self._last_seen = time.time()
        return ok or (track_id is not None and time.time() - self._last_seen < 2.5)

    def _wait_greeting(self, max_wait: float = 6.0):
        """يستنى التحية الصوتية (لو شغالة) عشان أول جملة في الحوار ماتقطعهاش — بحد أقصى"""
        g = self.greeter
        t0 = time.time()
        while g is not None and time.time() < g.speaking_until + 0.3 and time.time() - t0 < max_wait:
            self.status = f"🔊 {g.flash_text() or 'تحية...'}"
            time.sleep(0.1)

    # ---- صوت ----
    def _speak(self, text: str):
        text = clean_for_tts(text)
        if len(text) < 2:
            return
        wav = CACHE / f"_talk_{hashlib.md5(text.encode('utf-8')).hexdigest()[:10]}.wav"
        try:
            if not wav.exists():
                synth(text, wav)
            if wav.exists():
                self.last_said = text
                self.status = f"🗣️ بيقول: {text}"[:70]
                play(wav)
                time.sleep(wav_duration(wav) + 0.25)
        except Exception as e:  # noqa: BLE001
            self.log(f"⚠️ نطق الجملة فشل ({e.__class__.__name__})")

    def _describe(self, question: str):
        """يلقط فريم من الكاميرا ويبعته لموديل الرؤية، والرد يتقال صوتيًا جملة جملة."""
        self.status = "📸 باخد لقطة..."
        frame = self.frame_fn() if self.frame_fn else None
        if frame is None:
            self._speak("مش قادر أشوف دلوقتي")
            return
        try:
            import cv2  # noqa: WPS433  (متاح في py الرئيسي)
            ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
            if not ok:
                raise RuntimeError("فشل ترميز الصورة")
            jpg = buf.tobytes()
            self.snapshots.mkdir(parents=True, exist_ok=True)
            shot = self.snapshots / f"{time.strftime('%Y%m%d_%H%M%S')}.jpg"
            shot.write_bytes(jpg)
            if not self.brain.ensure_vision(self.vision_model):
                self._speak("اللقطة اتحفظت، بس مفيش موديل رؤية شغال دلوقتي")
                return
            self.status = "👁️ بيحلل الصورة..."
            t0 = time.perf_counter()
            reply = self.brain.describe(self.history, jpg, question, on_sentence=self._speak)
            self.log(f"👁️ تحليل لقطة ({time.perf_counter() - t0:.1f}s) {shot.name}: {reply}")
            if self.use_memory and reply:
                waha_memory.add_image(self.memory_name, reply[:220])
        except Exception as e:  # noqa: BLE001
            self.log(f"⚠️ تحليل الصورة فشل ({e.__class__.__name__}: {e})")

    def _docs(self, question: str):
        """سؤال عن ملف مرفوع → الجواب من الملف بس، ويتقال صوتيًا جملة جملة."""
        self.status = "📄 بيقرأ الملف..."
        t0 = time.perf_counter()
        try:
            from waha_docs import answer as doc_answer

            text = doc_answer(question)
        except Exception as e:  # noqa: BLE001
            self.log(f"⚠️ قراءة الملف فشلت ({e.__class__.__name__}: {e})")
            text = "مقدرتش أقرأ الملف دلوقتي. حاول تاني بعد شوية."
        self.log(f"📄 ملف ({time.perf_counter() - t0:.1f}s): {text}")
        self._speak(text)
        self.history += [{"role": "user", "content": f"(سؤال عن ملف: {question})"},
                         {"role": "assistant", "content": text}]

    def _say_bye(self):
        wav = CACHE / "_talk_bye.wav"
        if wav.exists():
            self.status = f"🗣️ {BYE_TEXT}"
            play(wav)
            time.sleep(wav_duration(wav) + 0.3)

    def _listen(self, seconds: float) -> str | None:
        """يرجّع النص ('' = سكوت، None = المايك مش شغال). بيتجاهل صدى صوت الروبوت نفسه"""
        audio = record_until_silence(seconds, self.sd)
        if audio is None:
            return None
        if np.abs(audio).max() <= 0.015:
            return ""
        text = transcribe(audio).strip()
        if text and self.last_said:
            ratio = difflib.SequenceMatcher(None, _norm(text), _norm(self.last_said)).ratio()
            if ratio > 0.72 or _norm(text) in _norm(self.last_said):
                return ""
        if len(_norm(text)) < 2:
            return ""
        return text

    # ---- الحوار ----
    def _think(self, situation: str | None, user: str | None = None):
        self.status = f"🗣️ بيفكر..."
        t0 = time.perf_counter()
        reply = self.brain.think(self.history, situation, user, on_sentence=self._speak,
                                 memory=self.memory_text if self.use_memory else None)
        if reply:
            self.log(f"🤖 وحش ({time.perf_counter() - t0:.1f}s): {reply}")
        return reply

    def _remember(self, user: str, reply: str = ""):
        """الحقائق الصريحة بس — الكلام العابر بيستبعد في الاستخراج النهائي."""
        if not self.use_memory or not user:
            return
        text = user.strip()
        low = text.lower()
        explicit = any(w in low for w in ("هفتكر", "فكرني", "remember", "احفظ", "دايما", "دائماً"))
        explicit = explicit or any(low.startswith(p) for p in ("اسمي ", "انا اسمي ", "أنا اسمي ", "my name is "))
        if explicit:
            try:
                if waha_memory.add_fact(self.memory_name, text):
                    self.log("🧠 هفتكر الكلام ده")
            except Exception as e:  # noqa: BLE001
                self.log(f"⚠️ حفظ الذاكرة فشل ({e.__class__.__name__}: {e})")

    # ---- المخرّج الصوتي: تحويل الحوار وأوامر التوجيه ----
    def switch_partner(self, name: str | None, track_id, new: bool = False, situation: str | None = None):
        """يحوّل الحوار لشخص تاني (من أمر صوتي: «كلم وحيد»). بيتنفّذ أول ما الأمر يخلص."""
        self.prev_partner = (self.partner_name, self.partner_track)
        self._switch = (name or "الضيف", track_id, new, situation)

    def rename_partner(self, name: str, track_id):
        """نفس الشخص اتسجّل باسم («دا انا») — حدّث الاسم والذاكرة من غير حوار جديد"""
        self.partner_name, self.partner_track = name, track_id
        self.memory_name = name
        self.memory_text = waha_memory.context(name) if self.use_memory else ""

    def _command(self, text: str) -> bool:
        """أوامر التوجيه الصوتي (بص يمين، دا فلان، عايز محمود...) بتتنفذ فورًا من غير الدماغ"""
        d = self.director
        if d is None:
            return False
        r = d.handle(text)
        if not r.handled:
            return False
        self.history += [{"role": "user", "content": f"(أمر صوتي: {d.last})"},
                         {"role": "assistant", "content": f"(نفّذت: {d.last_said})"}]
        return True

    def _ack(self):
        """رد فوري للى نده عليه — الدماغ بياخد وقت لأول كلمة، ده بيغطي الانتظار"""
        wav = CACHE / "_talk_ack.wav"
        try:
            if not wav.exists():
                synth(ACK_TEXT, wav)
            if wav.exists():
                self.last_said = ACK_TEXT
                self.status = f"🗣️ {ACK_TEXT}"
                play(wav)
                time.sleep(wav_duration(wav) + 0.15)
        except Exception as e:  # noqa: BLE001
            self.log(f"⚠️ نطق الرد الفوري فشل ({e.__class__.__name__})")

    def _distill(self):
        """الذاكرة: استخراج الحقائق من الحوار اللي خلص (قبل تحويل الحوار لشخص تاني أو عند القفل)"""
        if not (self.use_memory and self.brain.available and len(self.history) >= 3
                and any(m.get("role") == "user" for m in self.history)):
            return
        try:
            data = self.brain.distill_memory(self.history, self.memory_text)
            if waha_memory.merge(self.memory_name, data):
                self.log(f"🧠 الذاكرة اتحدّثت: {waha_memory.stats(self.memory_name)}")
        except Exception as e:  # noqa: BLE001
            self.log(f"⚠️ استخراج الذاكرة فشل ({e.__class__.__name__}: {e})")

    def _open(self, name: str, track_id, new: bool) -> bool:
        """يفتح الحوار مع شخص: الذاكرة + جملة الافتتاح من الدماغ. False = مش شايفه"""
        name = name or "الضيف"
        self.partner_name, self.partner_track = name, track_id
        self.memory_name = name
        self.memory_text = waha_memory.context(name) if self.use_memory else ""
        if self.memory_text:
            self.log(f"🧠 ذاكرة {name} محمّلة ({len(self.memory_text)} حرف)")
        if track_id is not None and not self._visible(track_id):
            return False
        self.status = f"🗣️ بيكلم {name} (بيفكر...)"
        if name == "الضيف":
            opening = "الشخص اللي قدامك في الكادر مش معروف. افتح الكلام بجملة قصيرة واحدة: سلّم عليه واسأله عن اسمه."
        else:
            opening = (f"الشخص اللي قدامك في الكادر اسمه {name}"
                       + ("، اتسجل عندك جديد النهاردة" if new else "")
                       + ". افتح الكلام معاه بجملة قصيرة واحدة: سلّم عليه واسأله عن حاله.")
        self._think(opening)
        return True

    def _talk_loop(self, name: str, track_id) -> bool:
        """الحوار الكامل مع شخص واحد. يرجّع True لو حصل تحويل لشخص تاني (من المخرّج الصوتي)"""
        turns, silent = 0, 0
        while turns < self.turns:
            if track_id is not None and not self._visible(track_id):
                self.log(f"👋 {name} مشي من الكادر")
                return False
            self.status = f"🗣️ بيسمع {name}..."
            text = self._listen(self.listen)
            if text is None:
                self.status = "🗣️ المايك مش شغال"
                time.sleep(2.0)
                return False
            if not text:
                silent += 1
                if silent >= 2:
                    break
                continue
            silent, turns = 0, turns + 1
            self.log(f"🎤 {name}: «{text}»")
            if self._command(text):
                if self._switch is not None:
                    return True
                continue
            if wants_doc(text):
                self._docs(text)
                continue
            if wants_vision(text):
                self._describe(text)
                continue
            reply = self._think(None, user=text)
            self._remember(text, reply)
        if turns >= self.turns:
            self._think("خلصت عدد الردود المسموح؛ ودّعه بشكل لطيف بجملة قصيرة.")
        if turns and (track_id is None or self._visible(track_id)):
            self._say_bye()
            # وضع الانتباه: لسه صاحي ليه كمان شوية — لو كلمك يكمّل
            if self.attend > 0:
                t_end = time.time() + self.attend
                while time.time() < t_end and (track_id is None or self._visible(track_id)):
                    self.status = f"🗣️ صاحي لـ {name}..."
                    text = self._listen(3.0)
                    if text is None:
                        break
                    if text:
                        self.log(f"🎤 {name}: «{text}»")
                        if self._command(text):
                            if self._switch is not None:
                                return True
                        elif wants_doc(text):
                            self._docs(text)
                        elif wants_vision(text):
                            self._describe(text)
                        else:
                            reply = self._think(None, user=text)
                            self._remember(text, reply)
                        t_end = time.time() + self.attend
                    time.sleep(0.05)
        return False

    def _conversation(self, name: str, track_id, new: bool, ack: bool = False):
        try:
            self.history = []
            self.last_said = ""
            self.conversations += 1
            self._wait_greeting()     # خلّي التحية تخلص الأول (تشغيل جديد بيقطع القديم)
            if ack:
                self._ack()           # رد فوري للى نده عليه قبل ما الدماغ يفكر
            while True:
                if not self._open(name, track_id, new):
                    return
                if not self._talk_loop(name, track_id):
                    return
                self._distill()       # الحوار القديم خلص — احفظ ذاكرته قبل ما نحوّل
                name, track_id, new, _ = self._switch
                self._switch = None
                self.history = []
                self.last_said = ""
        except Exception as e:  # noqa: BLE001
            self.status = f"🗣️ خطأ: {e.__class__.__name__}"
            self.log(f"⚠️ الحوار فشل: {e.__class__.__name__}: {e}")
            time.sleep(2.0)
        finally:
            self._distill()
            self.memory_text = ""
            self.partner_name, self.partner_track = "", None
            self.status = ""
            self.busy = False


# ---------------------------------------------------------------------------
if __name__ == "__main__":
    import sys

    args = sys.argv[1:]
    if "--models" in args:
        b = Brain(auto_load=False, log=lambda *a: None)
        b.wait_ready()
        print(json.dumps({"loaded": b._loaded(), "chat_models": b._catalog(),
                          "downloaded": b._models()}, ensure_ascii=False, indent=1))
        sys.exit(0)
    if "--image" in args:                 # اختبار الرؤية من سطر الأوامر: py waha_llm.py --image pic.jpg «إيه اللي شايفه؟»
        idx = args.index("--image")
        if idx + 1 >= len(args):
            print("❌ لازم تدخل مسار الصورة بعد --image")
            sys.exit(1)
        image_path = Path(args[idx + 1])
        if not image_path.is_file():
            print("❌ الصورة مش موجودة:", image_path)
            sys.exit(1)
        b = Brain()
        b.wait_ready()
        if not b.available:
            print("❌ الدماغ مش متاح —", b.reason)
            sys.exit(1)
        b.ensure_vision()
        question = " ".join(a for i, a in enumerate(args) if i not in (idx, idx + 1) and not a.startswith("--"))
        print("👁️", b.describe([], image_path.read_bytes(), question or "إيه اللي شايفه؟", on_sentence=print))
        sys.exit(0)
    brain = Brain()
    brain.wait_ready()
    if not brain.available:
        print("❌ الدماغ مش متاح —", brain.reason)
        sys.exit(1)
    if "--hear" in args:
        tk = Talker(brain)
        hist = []
        while True:
            print("🎤 اتكلم... (سكوت مرتين = خروج)")
            text = tk._listen(6.0)
            if not text:
                break
            print(f"أنت: «{text}»")
            brain.think(hist, None, text, on_sentence=print)
    else:
        q = " ".join(a for a in args if not a.startswith("--")) or "إزيك يا روبوت؟"
        hist = []
        t0 = time.perf_counter()
        reply = brain.think(hist, f"الشخص اللي قدامك اسمه محمود (صاحب المعمل).", q, on_sentence=print)
        print(f"({time.perf_counter() - t0:.2f}s) → {reply}")
