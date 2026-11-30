"""خدمة الروبوت داخل AI EYE: تعرف وجوه + تتبع PTZ + صوت + «بر» + تحليل صور.
بتقرأ نفس إطار الكاميرا المشترك بتاع الواجهة، فمفيش اتصال RTSP تاني ولا تضارب بث.
"""
from __future__ import annotations

import base64
import os
import shutil
import threading
import time
from collections import deque

import cv2
import numpy as np

from . import config as C
from ._deps import load_deps
from .engine import FaceEngine, Tracker, Follower, pick_target

load_deps()
from waha_ask import Asker                  # noqa: E402
from waha_audio import AudioMonitor         # noqa: E402
from waha_director import Director          # noqa: E402
from waha_llm import Brain, Talker, wants_doc  # noqa: E402
from waha_ptz import make_ptz, PTZ_AVAILABLE  # noqa: E402
from waha_tts import Greeter, play, synth   # noqa: E402
from waha_wake import WakeWord              # noqa: E402


class RobotService:
    def __init__(self, frame_provider, event_sink=None, log=print):
        self.frame_provider = frame_provider      # () -> JPEG bytes | None
        self.event_sink = event_sink              # (type, description, source) -> None
        self.log = log
        self.running = False
        self._thread: threading.Thread | None = None
        self.logs: deque[str] = deque(maxlen=120)
        self.engine: FaceEngine | None = None
        self.tracker: Tracker | None = None
        self.follower: Follower | None = None
        self.ptz = None
        self.audio = None
        self.greeter = None
        self.asker = None
        self.talker = None
        self.director = None
        self.wake = None
        self.brain = None
        self.names: list[str] = []
        self.last_say = ""
        self.error = ""
        self._seq = 0
        self._prev_small = None
        self._registering = False
        self._speaker = None
        self.searching = False             # لفّة 360° شغّالة — المايك مبيعتدش بحديث تاني

    def say(self, msg: str):
        self.logs.append(f"{time.strftime('%H:%M:%S')} {msg}")
        self.log(msg)

    def _on_speech(self, text: str):
        """كلام بيتسمع من غير ما يكون فيه حوار شغال: نفّذ الأمر لو مفهوم،
        ولو مفيش وجه قدّام → لفّ 360° لحد ما نلاقي المتكلّم."""
        if self.director is None or self.searching:
            return
        r = self.director.handle(text)
        if r.handled:
            return
        if wants_doc(text):
            try:
                from waha_docs import answer as doc_answer

                self.speak(doc_answer(text))
            except Exception as e:  # noqa: BLE001
                self.say(f"⚠️ قراءة الملف فشلت: {e.__class__.__name__}")
            return
        if C.VOICE_SPIN and not self.faces_now():
            self.say(f"👂 سمعت كلام — بدوّر 360°...")
            self.director.handle("دور عليا")

    def latest(self):
        """نفس واجهة كاميرا WAHA_ROBOT — بيستخدمها تسجيل الاسم والتحليل."""
        jpg = self.frame_provider()
        if not jpg:
            return None, self._seq
        try:
            frame = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)
        except Exception:
            return None, self._seq
        self._seq += 1
        return frame, self._seq

    # ---- دورة الحياة ----
    def start(self, opts: dict | None = None) -> dict:
        if self.running:
            return self.status()
        opts = opts or {}
        self.running = True
        self.error = ""
        self._thread = threading.Thread(target=self._runner, args=(opts,), daemon=True, name="waha-robot")
        self._thread.start()
        return self.status()

    def stop(self) -> dict:
        self.running = False
        if self.wake is not None:
            self.wake.stop()
        if self.follower is not None and self.follower.ptz is not None:
            try: self.follower.ptz.stop()
            except Exception: pass
        if self.audio is not None:
            try: self.audio.stop()
            except Exception: pass
        if self._speaker is not None:
            try: self._speaker.close()
            except Exception: pass
        self.say("🛑 اتحولت الروبوت")
        return self.status()

    def _runner(self, opts: dict):
        try:
            self.engine = FaceEngine()
            n = self.engine.load_gallery()
            self.tracker = Tracker()
            self.ptz = make_ptz(C.CAMERA_IP, C.VERIFY_CODE, C.CAMERA_SERIAL, C.CAMERA_CMD_PORT) if (C.ROBOT_PTZ and PTZ_AVAILABLE and opts.get("ptz", True)) else None
            self.audio = AudioMonitor(C.RTSP_URL)
            if not self.audio.available:
                self.say("⚠️ مايك الكاميرا: ffmpeg مش موجود")
            self.follower = Follower(self.ptz, self.audio, sound_scan=bool(C.ROBOT_SOUND_SCAN))
            self.greeter = Greeter()
            self.asker = Asker(self.greeter, self, self.engine, register_fn=self._register_fn,
                               force=bool(opts.get("ask_force", False)))
            self.asker.on_register = lambda name, tid: (self.talker and self.talker.start(name, tid, new=True))
            if C.ROBOT_LLM:
                self.brain = Brain(model=os.getenv("LOCAL_MODEL") or "auto", log=self.say)
                try: self.brain.wait_ready(30)
                except Exception: pass
                self.talker = Talker(self.brain, greeter=self.greeter, log=self.say)
                self.talker.frame_fn = self.latest
                self.talker.force = bool(opts.get("talk_force", False))
                self.director = Director(self, self.talker, log=self.say)
                self.talker.director = self.director
            if C.ROBOT_WAKE and self.talker is not None:
                self.wake = WakeWord(on_trigger=lambda name: self.talker.start(name, None, new=False, force_cooldown=True, ack=True),
                                     name_fn=self._visible_name,
                                     busy_fn=lambda: (self.asker is not None and self.asker.busy)
                                                     or (self.talker is not None and self.talker.busy)
                                                     or self.searching
                                                     or (self.greeter is not None and time.time() < self.greeter.speaking_until),
                                     on_speech=self._on_speech if C.VOICE_SPIN else None,
                                     log=self.say)
                self.wake.start()
            if C.ROBOT_SPEAKER != "pc":
                try:
                    import waha_speaker
                    sp = waha_speaker.CameraSpeaker(C.CAMERA_IP, C.USERNAME, C.VERIFY_CODE, C.CAMERA_CMD_PORT,
                                                    codec="auto", rtsp_port=C.EZVIZ_RTSP_PORT,
                                                    backend=C.ROBOT_TALK_BACKEND, log=self.say)
                    if sp.start(15):
                        self._speaker = sp
                        waha_speaker.set_camera_speaker(sp)
                        self.say(f"🔊 سماعة الكاميرا: شغال ({sp.mode}) — الصوت هيطلع من الكاميرا")
                except Exception as e:
                    self.say(f"⚠️ سماعة الكاميرا: {e.__class__.__name__} — الصوت من الجهاز")
            self.say(f"✅ الروبوت شغال — {n} شخص مسجّل | PTZ: {'شغال' if self.ptz else 'مطفي'} | بر: {'شغالة' if self.wake else 'مطفية'}")
            self._loop()
        except Exception as e:  # noqa: BLE001
            self.error = f"{e.__class__.__name__}: {e}"
            self.say("⚠️ فشل تشغيل الروبوت: " + self.error)
        finally:
            self.running = False

    def _visible_name(self):
        if self.tracker is None:
            return None
        return next((t.name for t in self.tracker.tracks if t.name and not t.missed), None)

    def _loop(self):
        period = 1.0 / max(1.0, C.ROBOT_FPS)
        while self.running:
            t0 = time.time()
            frame, _ = self.latest()
            if frame is None:
                time.sleep(0.2)
                continue
            h, w = frame.shape[:2]
            rows = self.engine.detect(frame)
            tracks = self.tracker.update(list(rows) if rows is not None else [])
            small = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (64, 36), interpolation=cv2.INTER_AREA)
            delta = 0.0 if self._prev_small is None else float(np.mean(np.abs(small.astype(np.float32) - self._prev_small)))
            self._prev_small = small.astype(np.float32)

            now = time.time()
            for t in tracks:
                if t.row is not None and now - t.last_recog >= C.RECOGNIZE_INTERVAL:
                    emb, _ = self.engine.embedding(frame, t.row)
                    name, sim = self.engine.identify(emb)
                    t.vote(name, sim)
                    t.last_recog = now
            self.follower.update(tracks, w, h, delta)
            self.names = [t.name for t in tracks if t.name and not t.missed]

            for t in tracks:
                if t.name and t.hits >= C.GREET_MIN_HITS:
                    msg = self.greeter.greet(t.name)
                    if msg:
                        self.last_say = msg
                        self._event("face_recognized", f"تعرف على {t.name}", "robot")
                        if self.talker is not None and not self.talker.busy:
                            self.talker.start(t.name, t.id)
            if self.asker is not None and not (self.talker is not None and self.talker.busy):
                self.asker.poll(tracks, now)
            time.sleep(max(0.005, period - (time.time() - t0)))

    def _event(self, kind: str, description: str, source: str = "robot"):
        if self.event_sink is not None:
            try: self.event_sink(kind, description, source)
            except Exception: pass

    # ---- أوامر ----
    def _register_fn(self, name, cam, engine, win=None, out_dir=None):
        return self.register(name, seconds=5)

    def register(self, name: str, seconds: float = 5.0) -> int:
        """يحفظ بصمات من إطار الكاميرا الحالي (للتسجيل من الواجهة من غير نافذة)."""
        if not name or self._registering:
            return 0
        self._registering = True
        saved = 0
        try:
            folder = C.FACES_DIR / name
            folder.mkdir(parents=True, exist_ok=True)
            end = time.time() + seconds
            last = 0.0
            while saved < C.REGISTER_COUNT and time.time() < end and self.running:
                frame, _ = self.latest()
                if frame is None:
                    time.sleep(0.1); continue
                rows = self.engine.detect(frame)
                if rows is None or not len(rows) or time.time() - last < C.REGISTER_GAP:
                    time.sleep(0.08); continue
                row = max(rows, key=lambda r: r[2] * r[3])
                emb, aligned = self.engine.embedding(frame, row)
                idx = saved + 1
                np.save(folder / f"{idx:03d}.npy", emb)
                ok_jpg, enc = cv2.imencode(".jpg", aligned)
                if ok_jpg:
                    enc.tofile(str(folder / f"{idx:03d}.jpg"))   # cv2.imwrite لا يتعامل مع مسارات عربية
                saved += 1
                last = time.time()
                time.sleep(C.REGISTER_GAP)
            if saved:
                self.engine.load_gallery()
                self._event("face_registered", f"اتسجّل {name} ({saved} بصمة)", "robot")
                self.say(f"✅ اتحفظت {saved} بصمة لـ {name}")
            return saved
        finally:
            self._registering = False

    def speak(self, text: str) -> str:
        """ينطق نص مكتوب فورًا من مخرج الروبوت المضبوط."""
        if not text.strip():
            return ""
        try:
            wav = synth(text[:600], C.GREETINGS_DIR / "_api_speak.wav")
            play(C.GREETINGS_DIR / "_api_speak.wav")
            self.last_say = text
            return wav or "local"
        except Exception as e:  # noqa: BLE001
            self.say(f"⚠️ نطق فشل: {e.__class__.__name__}")
            return ""

    def faces(self) -> list[dict]:
        """قائمة الوجوه المسجلة + أول صورة لكل وجه (للواجهة)."""
        out = []
        for d in sorted(C.FACES_DIR.iterdir()):
            if not d.is_dir():
                continue
            jpgs = sorted(d.glob("*.jpg"))
            b64 = ""
            if jpgs:
                try:
                    b64 = base64.b64encode(jpgs[0].read_bytes()).decode("ascii")
                except Exception:
                    b64 = ""
            out.append({"name": d.name, "samples": len(list(d.glob("*.npy"))), "image_base64": b64})
        return out

    def delete_face(self, name: str) -> bool:
        d = C.FACES_DIR / name
        if not d.is_dir():
            return False
        shutil.rmtree(d)
        if self.engine is not None:
            self.engine.load_gallery()
        self._event("face_deleted", f"اتمسح {name}", "robot")
        self.say(f"🗑️ اتمسح {name}")
        return True

    def analyze(self, question: str = "إيه اللي شايفه؟") -> str:
        """يلقط إطار الكاميرا ويبعتله لموديل الرؤية، وينطق الرد."""
        if self.brain is None:
            return "الحوار مش جاهز — شغّل الروبوت أولًا."
        try:
            if hasattr(self.brain, "ensure_vision") and not self.brain.ensure_vision():
                return "موديل الرؤية مش متاح في LM Studio."
        except Exception:
            pass
        frame, _ = self.latest()
        if frame is None:
            return "مفيش إطار من الكاميرا."
        ok, enc = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
        if not ok:
            return "تعذر ترميز اللقطة."
        try:
            reply = self.brain.describe([], enc.tobytes(), question)
        except Exception as e:  # noqa: BLE001
            return f"التحليل فشل: {e.__class__.__name__}"
        if reply:
            self.last_say = reply
            try:
                wav = synth(reply, C.GREETINGS_DIR / "_api_analyze.wav")
                play(C.GREETINGS_DIR / "_api_analyze.wav")
            except Exception:
                pass
            self._event("vision_analysis", reply[:160], "robot")
        return reply or "مفيش رد من موديل الرؤية."

    # ---- واجهة المخرّج الصوتي (بيتنادى من خيط الحوار أو من /api/robot/direct) ----
    def look(self, direction: str, duration: float, hold: float | None = None,
             max_seconds: float | None = None) -> tuple[bool, float]:
        """حركة نظر يدوية (RIGHT/LEFT/UP/DOWN) مع تعليق التتبع التلقائي بعدها"""
        if self.follower is None:
            return False, 0.0
        ok, d = self.follower.gaze(direction, duration, C.LOOK_HOLD if hold is None else hold,
                                   max_seconds=max_seconds)
        if ok:
            self._event("gaze", f"بص {direction} ({d:.1f}ث)", "director")
        return ok, d

    def search_360(self) -> tuple[bool, float, dict | None]:
        """يلفّ دورة كاملة لحد ما يلاقي وجه — بيرجّع (found, seconds, face)"""
        if self.follower is None:
            return False, 0.0, None
        self.searching = True
        try:
            found, seconds, face = self.follower.search_360(self.faces_now, frame_fn=self.latest)
            if found:
                self._event("spin", f"لاقيت وجه بعد {seconds:.1f}ث", "director")
            return found, seconds, face
        finally:
            self.searching = False

    def calibrate_ptz(self) -> dict:
        """يجرب يمين وشمال عشان يتعلّم حدود المحرك ويحفظها."""
        if self.follower is None or self.ptz is None:
            return {"ok": False, "message": "PTZ مش متاح"}
        self.searching = True
        try:
            ok, lo, hi = self.follower.calibrate_limits(frame_fn=self.latest)
        finally:
            self.searching = False
        if not ok:
            return {"ok": False, "message": "المعايرة فشلت"}
        self.say(f"📐 حدود PTZ اتحفظت: {lo:.1f}..{hi:.1f}ث")
        return {"ok": True, "pan_min": lo, "pan_max": hi}

    def return_to_saved(self) -> bool:
        """يرجع لآخر مسار دوران معروف بعكس الاتجاه."""
        if self.follower is None:
            return False
        self.searching = True
        try:
            return self.follower.return_to_saved(frame_fn=self.latest)
        finally:
            self.searching = False

    def center(self, hold: float = 2.0) -> bool:
        if self.follower is None:
            return False
        ok = self.follower.center(hold)
        if ok:
            self._event("gaze", "رجع في النص", "director")
        return ok

    def faces_now(self) -> list[dict]:
        """الوجوه اللي في الكادر دلوقتي: id, name, cx, cy (0..1), area (نسبة من الكادر)"""
        if self.tracker is None:
            return []
        out = []
        for t in self.tracker.tracks:
            if t.missed or t.hits < 3:
                continue
            frame, _ = self.latest()
            h, w = frame.shape[:2] if frame is not None else (720, 1280)
            out.append({"id": t.id, "name": t.name or "", "cx": (t.box[0] + t.box[2] / 2) / w,
                        "cy": (t.box[1] + t.box[3] / 2) / h, "area": (t.box[2] * t.box[3]) / (w * h)})
        return out

    def track(self, track_id):
        if track_id is None or self.tracker is None:
            return None
        return next((t for t in self.tracker.tracks if t.id == track_id and not t.missed), None)

    def track_by_name(self, name: str):
        """التراك الحي اللي اسمه name (أكبر وجه لو أكتر من واحد)"""
        if self.tracker is None or not name:
            return None
        same = [t for t in self.tracker.tracks if t.name == name and not t.missed and t.hits >= 3]
        return max(same, key=lambda t: t.box[2] * t.box[3]) if same else None

    def focused_track(self):
        f = self.follower
        if f is None:
            return None
        return self.track(f.focus_track) or self.track_by_name(f.focus_name or "")

    def focus(self, name: str | None, track_id, release: bool = False):
        """تركيز التتبع على شخص (التتبع يلمّه في النص). release = شيل التركيز القديم الأول"""
        if self.follower is None:
            return
        if release:
            self.follower.release()
        self.follower.set_focus(name, track_id)
        self._event("focus", f"تركيز على {name or '#' + str(track_id)}", "director")

    def greet(self, name: str) -> str:
        """تحية صوتية بالاسم (لو مش في فترة الهدوء). يرجّع النص أو ''"""
        if self.greeter is None or not name:
            return ""
        msg = self.greeter.greet(name)
        if msg:
            self.last_say = msg
            self._event("face_recognized", f"تعرف على {name}", "robot")
        return msg or ""

    def register_track(self, name: str, track_id: int, count: int | None = None) -> int:
        """تسجيل سريع بالصوت: بصمات من وجه متتبَّع في الكادر (مش أكبر وجه) باسم جديد.
        بيحدّث اسم التراك فورًا عشان التتبع والتحية يشتغلوا من غير انتظار التصويت."""
        if not name or self._registering or self.engine is None:
            return 0
        t = self.track(track_id)
        if t is None:
            return 0
        self._registering = True
        saved = 0
        try:
            folder = C.FACES_DIR / name
            existing = len(list(folder.glob("*.npy"))) if folder.is_dir() else 0
            folder.mkdir(parents=True, exist_ok=True)
            count = count or C.FAST_REGISTER_COUNT
            t0 = time.time()
            while saved < count and time.time() - t0 < 6.0 and self.running:
                t = self.track(track_id)
                frame, _ = self.latest()
                if t is None or t.row is None or frame is None:
                    time.sleep(0.1)
                    continue
                emb, aligned = self.engine.embedding(frame, t.row)
                idx = existing + saved + 1
                np.save(folder / f"{idx:03d}.npy", emb)
                ok_jpg, enc = cv2.imencode(".jpg", aligned)
                if ok_jpg:
                    enc.tofile(str(folder / f"{idx:03d}.jpg"))
                saved += 1
                time.sleep(C.FAST_REGISTER_GAP)
            if saved:
                self.engine.load_gallery()
                t = self.track(track_id)
                if t is not None:                 # الاسم فورًا بدل ما نستنى أغلبية التصويت
                    t.votes.clear()
                    t.vote(name, 1.0)
                self._event("face_registered", f"اتسجّل {name} ({saved} بصمة)", "robot")
            return saved
        finally:
            self._registering = False

    def status(self) -> dict:
        return {
            "running": self.running,
            "engine_ready": self.engine is not None,
            "known_faces": len(self.engine.gallery) if self.engine else 0,
            "names": list(dict.fromkeys(self.names)),
            "ptz": bool(self.ptz),
            "ptz_errors": getattr(self.ptz, "errors", 0),
            "ptz_error": getattr(self.ptz, "error", ""),
            "ptz_pan_s": getattr(self.follower, "net_pan", 0.0) if self.follower else 0.0,
            "ptz_calibrated": bool(getattr(self.follower, "calibrated", False)) if self.follower else False,
            "ptz_min": getattr(self.follower, "pan_min", None) if self.follower else None,
            "ptz_max": getattr(self.follower, "pan_max", None) if self.follower else None,
            "wake": bool(self.wake and self.wake.running),
            "talker": bool(self.talker and self.talker.available),
            "talker_busy": bool(self.talker and self.talker.busy),
            "partner": self.talker.partner_name if self.talker else "",
            "director": self.director is not None,
            "command": self.director.last if self.director else "",
            "follower": self.follower.status if self.follower else "",
            "last_say": self.last_say,
            "error": self.error,
            "logs": list(self.logs)[-20:],
        }
