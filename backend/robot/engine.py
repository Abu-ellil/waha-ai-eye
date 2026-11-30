"""محرك الرؤية والتتبع — منقول من WAHA_ROBOT بنفس المعايرة والسلوك."""
from __future__ import annotations
import threading, time
from collections import deque
from pathlib import Path

import cv2
import numpy as np

from ._deps import load_deps
load_deps()
from .config import *  # noqa: F403
from waha_sound import SoundScanner  # noqa: E402

log = lambda msg: None

def boost_low_light(frame):
    """كاميرات USB الرخيصة بتطلع صورة غامقة جدًا في الضوء الضعيف فـ YuNet مش بيشوف وجه.
    بنمدد السطوع بمكسب تلقائي (أعلى 0.5% من البكسلات → 240) + جاما 0.8 لرفع الظلال، عبر LUT سريع."""
    gray = cv2.cvtColor(cv2.resize(frame, (160, 90), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    if float(gray.mean()) >= LOW_LIGHT_MEAN:
        return frame
    p995 = float(np.percentile(gray, 99.5)) + 1e-6
    gain = min(6.0, max(1.2, 240.0 / p995))
    key = round(gain, 2)
    if key not in _LUT_CACHE:
        xs = np.arange(256, dtype=np.float32) / 255.0
        _LUT_CACHE[key] = (255.0 * np.clip(xs * gain, 0.0, 1.0) ** 0.8).astype(np.uint8)
    return cv2.LUT(frame, _LUT_CACHE[key])


# =====================================================================
#  الكشف + التعرف (YuNet + SFace) + مكتبة الوجوه المعروفة
# =====================================================================
class FaceEngine:
    def __init__(self):
        self.det = cv2.FaceDetectorYN.create(
            str(DETECT_MODEL), "", (DETECT_WIDTH, DETECT_WIDTH // 2), DETECT_SCORE, 0.3, 5000
        )
        self.rec = cv2.FaceRecognizerSF.create(str(RECOG_MODEL), "")
        self._dnn_lock = threading.Lock()
        self.gallery = {}   # الاسم → متوسط بصمة الشخص (128,)
        self.counts = {}    # الاسم → عدد البصمات المحفوظة

    def detect(self, frame):
        """يرجع صفوف YuNet في إحداثيات الصورة الأصلية: x,y,w,h, 10 أبعاد للعلامات, الثقة"""
        h, w = frame.shape[:2]
        s = DETECT_WIDTH / w
        small = cv2.resize(frame, (DETECT_WIDTH, int(round(h * s))), interpolation=cv2.INTER_AREA)
        with self._dnn_lock:
            self.det.setInputSize((small.shape[1], small.shape[0]))
            _, faces = self.det.detect(small)
        if faces is None:
            return None
        faces = faces.copy()
        faces[:, :14] /= s
        return faces

    def embedding(self, frame, face_row):
        """بصمة SFace للوجه + الصورة المظبوطة (112x112)"""
        with self._dnn_lock:
            aligned = self.rec.alignCrop(frame, face_row)
            embedding = self.rec.feature(aligned).flatten().astype(np.float32)
        return embedding, aligned

    def load_gallery(self):
        gallery = {}
        counts = {}
        for person in sorted(p for p in FACES_DIR.iterdir() if p.is_dir()):
            embs = []
            for f in person.glob("*.npy"):
                e = np.load(f)
                if e is not None and e.size == 128:
                    embs.append(e)
            if embs:
                c = np.mean(embs, axis=0)
                c /= np.linalg.norm(c) + 1e-9
                gallery[person.name] = c
                counts[person.name] = len(embs)
        self.gallery = gallery
        self.counts = counts
        return len(self.gallery)

    def identify(self, emb):
        """يرجع (الاسم أو None, أعلى تشابه)"""
        if not self.gallery:
            return None, 0.0
        emb = emb / (np.linalg.norm(emb) + 1e-9)
        best_name, best_sim = None, -1.0
        for name, centroid in self.gallery.items():
            sim = float(emb @ centroid)
            if sim > best_sim:
                best_sim, best_name = sim, name
        return (best_name if best_sim >= MATCH_THRESHOLD else None), best_sim


# =====================================================================
#  التتبع: كل وجه بياخد ID ثابت طالما ظاهر في الفريمات
# =====================================================================
def iou(a, b):
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[0] + a[2], b[0] + b[2]), min(a[1] + a[3], b[1] + b[3])
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    union = a[2] * a[3] + b[2] * b[3] - inter
    return inter / (union + 1e-9)


class Track:
    _next_id = 1

    def __init__(self, row):
        self.id = Track._next_id
        Track._next_id += 1
        self.box = np.array(row[:4], dtype=float)
        self.row = row                  # صف YuNet الكامل (بالعلامات) — None لو الفريم ده مفيش كشف
        self.missed = 0
        self.hits = 1
        self.votes = deque(maxlen=VOTE_WINDOW)
        self.name = None
        self.sim = 0.0
        self.last_recog = -1e9

    def update(self, row):
        new = np.array(row[:4], dtype=float)
        self.box = (1 - TRACK_SMOOTH) * self.box + TRACK_SMOOTH * new    # تنعيم المربع
        self.row = row
        self.missed = 0
        self.hits += 1

    def mark_missed(self):
        self.missed += 1
        self.row = None

    def vote(self, name, sim):
        """الاسم محتاج أغلبية في آخر النتائج — صوت واحد ميكفيش"""
        self.votes.append(name)
        self.sim = sim
        counts = {}
        for n in self.votes:
            counts[n] = counts.get(n, 0) + 1
        best = max(counts, key=counts.get)
        self.name = best if (best is not None and counts[best] * 2 > len(self.votes)) else None

    def offset(self, w, h):
        """إزاحة مركز الوجه عن مركز الصورة (من -1 لـ +1) — إشارة Pan/Tilt الجاهزة"""
        cx, cy = self.box[0] + self.box[2] / 2, self.box[1] + self.box[3] / 2
        return (cx - w / 2) / (w / 2), (cy - h / 2) / (h / 2)


class Tracker:
    def __init__(self):
        self.tracks = []

    def update(self, rows):
        """rows = صفوف YuNet. يرجّع التراكس الحية (بما فيها اللي فاتها كشف في الفريم ده)"""
        pairs = []
        for ti, t in enumerate(self.tracks):
            for di, r in enumerate(rows):
                v = iou(t.box, r[:4])
                if v >= 0.25:
                    pairs.append((v, ti, di))
        pairs.sort(reverse=True)
        used_t, used_d = set(), set()
        for v, ti, di in pairs:
            if ti in used_t or di in used_d:
                continue
            self.tracks[ti].update(rows[di])
            used_t.add(ti)
            used_d.add(di)

        # لو مفيش تداخل: أقرب كشف للمركز (للحركة السريعة أو الكشف المتقطع)
        for ti, t in enumerate(self.tracks):
            if ti in used_t:
                continue
            tc = t.box[:2] + t.box[2:] / 2
            best, best_d = None, 0.8 * max(t.box[2], t.box[3])
            for di, r in enumerate(rows):
                if di in used_d:
                    continue
                d = float(np.linalg.norm(r[:2] + r[2:4] / 2 - tc))
                if d < best_d:
                    best, best_d = di, d
            if best is not None:
                t.update(rows[best])
                used_t.add(ti)
                used_d.add(best)

        for ti, t in enumerate(self.tracks):
            if ti not in used_t:
                t.mark_missed()
        self.tracks = [t for t in self.tracks if t.missed <= MAX_MISSED]

        for di, r in enumerate(rows):
            if di not in used_d:
                self.tracks.append(Track(r))
        return self.tracks


# =====================================================================
#  المتابعة: بيقرر حركة المحركات من التراكس + إشارة الصوت
# =====================================================================
def pick_target(tracks, focus_name=None, focus_track=None):
    """الهدف = الوجه المعروف الأكبر؛ لو مفيش معروف → أكبر وجه ظاهر.
    لو فيه تركيز مطلوب (اسم أو track من أمر صوتي) → الهدف هوه الأول"""
    visible = [t for t in tracks if not t.missed and t.hits >= FOLLOW_MIN_HITS]
    if not visible:
        return None
    if focus_track is not None:
        same = [t for t in visible if t.id == focus_track]
        if same:
            return same[0]
    if focus_name:
        same = [t for t in visible if t.name == focus_name]
        if same:
            return max(same, key=lambda t: t.box[2] * t.box[3])
    known = [t for t in visible if t.name]
    return max(known or visible, key=lambda t: t.box[2] * t.box[3])


class Follower:
    """بيقرر حركة المحركات من التراكس. البث متأخر ~1.5 ث عن الواقع، فبعد أي حركة بنقرر على
    المكان المتوقع (الإزاحة المعروفة من المعايرة) بدل ما نستنى البث، وبنصحح لما البث يورّي الحقيقة."""

    def __init__(self, ptz=None, audio=None, sound_scan=True):
        self.ptz = ptz
        self.audio = audio
        self.next_decision = 0.0
        self.last_seen = time.time()
        self.scan_dir = "RIGHT"
        self.scan_steps = 0
        self.moves = 0
        self.status = "waiting for a face"
        self.settling = False       # البث لسه بيورّي حركة قديمة
        self.predicted = None       # (dx, dy) المتوقعة بعد الحركة
        self.fresh_min = 0.0        # أقل وقت البث ممكن يورّي فيه المكان الجديد
        self.fresh_max = 0.0        # أقصى وقت نستناه قبل ما نعتبر البث fresh
        self.static_frames = 0
        self.scanner = None
        # أمر النظر الصوتي: تعليق التتبع التلقائي + تركيز على شخص/وجه معيّن
        self.hold_until = 0.0
        self.hold_reason = ""
        self.focus_name: str | None = None
        self.focus_track: int | None = None
        self.net_pan = 0.0            # صافي حركة الـ Pan اليدوية (ثواني) من آخر مرة كنا متمركزين على وجه
        if sound_scan and ptz is not None and audio is not None:
            self.scanner = SoundScanner(
                ptz, audio, gain_x=PTZ_GAIN_X, on_move=self._sound_move_settling)

    # ---- أوامر النظر (من المخرّج الصوتي) ----
    def holding(self, now=None) -> bool:
        return (now or time.time()) < self.hold_until

    def hold(self, seconds: float, reason: str = "أمر صوتي"):
        self.hold_until = max(self.hold_until, time.time() + seconds)
        self.hold_reason = reason

    def release(self):
        self.hold_until = 0.0
        self.hold_reason = ""

    def set_focus(self, name: str | None = None, track_id: int | None = None):
        self.focus_name = name
        self.focus_track = track_id

    def gaze(self, direction: str, duration: float, hold: float = 0.0, reason: str = "أمر صوتي"):
        """حركة يدوية مباشرة (يمين/شمال/فوق/تحت) مع تعليق التتبع التلقائي بعدها.
        بيرجّع (ok, المدة الفعلية). بيستنى المحرك لو مشغول لحد ثانيتين."""
        if self.ptz is None:
            return False, 0.0
        if direction not in ("RIGHT", "LEFT", "UP", "DOWN"):
            raise ValueError(direction)
        if direction in ("LEFT", "RIGHT") and PTZ_INVERT_X:
            direction = "LEFT" if direction == "RIGHT" else "RIGHT"
        if direction in ("UP", "DOWN") and PTZ_INVERT_Y:
            direction = "UP" if direction == "DOWN" else "DOWN"
        t_wait = time.time()
        while self.ptz.busy and time.time() - t_wait < 2.0:
            time.sleep(0.05)
        if self.ptz.busy:
            return False, 0.0
        if self.scanner is not None:        # اقطع أي مسح صوتي شغال
            self.scanner.mode = "idle"
            self.scanner.queue = []
            self.scanner.after = None
        duration = max(PTZ_MIN_MOVE / 2, min(PTZ_MAX_MOVE * 2, duration))
        if not self.ptz.move(direction, duration, PTZ_SPEED):
            return False, 0.0
        if self.scanner is not None:
            self.scanner.note_manual_move(direction, duration)
        sign = {"RIGHT": 1, "LEFT": -1}.get(direction, 0)
        self.net_pan += sign * duration
        self.predicted = None
        self.moves += 1
        now = time.time()
        self.status = f"{direction} {duration:.2f}s ({reason})"
        self._mark_settling(now, duration)
        self.hold(max(hold, duration + 0.4), reason)
        return True, duration

    def center(self, hold: float = 2.0) -> bool:
        """يرجع بالكادر للنص باعكس صافي الحركة اليدوية (لو صفر → مفيش حركة)"""
        self.release()
        if self.ptz is None or not self.net_pan or abs(self.net_pan) <= 0.05:
            return self.ptz is not None
        direction = "LEFT" if self.net_pan > 0 else "RIGHT"
        ok, _ = self.gaze(direction, min(abs(self.net_pan), PTZ_MAX_MOVE * 2), hold, "رجوع للنص")
        if ok:
            self.net_pan = 0.0
        return ok

    def _sound_move_settling(self, duration):
        """حركة ماسح الصوت: زي حركة تتبع الوجه، البث لسه بيورّي القديم."""
        now = time.time()
        self.settling = True
        self.static_frames = 0
        self.predicted = None
        self.next_decision = now + duration + PTZ_CMD_GAP
        self.fresh_min = now + duration + PTZ_SETTLE_MIN
        self.fresh_max = now + duration + PTZ_SETTLE_MAX

    def _fresh(self, now, frame_delta):
        """هل البث رجع يورّي المكان الجديد؟ (الصورة بقت ثابتة بعد أقل مدة انتظار)"""
        if not self.settling:
            return True
        if now >= self.fresh_max:
            self.settling = False
            return True
        if now >= self.fresh_min and frame_delta is not None:
            if frame_delta < STATIC_DELTA:
                self.static_frames += 1
                if self.static_frames >= 2:
                    self.settling = False
                    return True
            else:
                self.static_frames = 0
        return False

    def _mark_settling(self, now, duration):
        self.settling = True
        self.static_frames = 0
        self.next_decision = now + duration + PTZ_CMD_GAP   # لحد ما أمر القفل يوصل
        self.fresh_min = now + duration + PTZ_SETTLE_MIN
        self.fresh_max = now + duration + PTZ_SETTLE_MAX

    def _pulse(self, now, dx, dy, tag):
        if abs(dx) >= abs(dy):
            direction, err, gain = ("RIGHT" if dx > 0 else "LEFT"), abs(dx), PTZ_GAIN_X
        else:
            direction, err, gain = ("DOWN" if dy > 0 else "UP"), abs(dy), PTZ_GAIN_Y
        duration = min(PTZ_MAX_MOVE, max(PTZ_MIN_MOVE, err * gain))
        if not self.ptz.move(direction, duration, PTZ_SPEED):
            return False
        if self.scanner is not None:
            self.scanner.note_manual_move(direction, duration)
        shift = duration / gain   # الإزاحة المتوقعة (من المعايرة)
        if direction in ("LEFT", "RIGHT"):
            self.predicted = (dx + (-shift if dx > 0 else shift), dy)
        else:
            self.predicted = (dx, dy + (-shift if dy > 0 else shift))
        self.moves += 1
        self.status = f"{direction} {duration:.2f}s (err {err:.2f}) {tag}"
        self._mark_settling(now, duration)
        return True

    def update(self, tracks, w, h, frame_delta=None):
        now = time.time()
        if self.ptz is None:
            self.status = "ptz off"
            return
        if self.focus_track is not None and not any(
                t.id == self.focus_track and not t.missed for t in tracks):
            self.focus_track = None          # الوجه المتركز عليه مشي → ماتعلقش على رقم قديم
        holding = self.holding(now)
        target = pick_target(tracks, self.focus_name, self.focus_track)
        if self.scanner is not None:
            self.scanner.tick(
                now,
                allow_search=(not holding and target is None and now - self.last_seen > 0.5),
                allow_move=(not holding and not self.ptz.busy and now >= self.next_decision),
            )
            if not holding and (self.scanner.mode != "idle" or self.scanner.status.startswith("SOUND")):
                self.status = self.scanner.status
        if holding:
            if not self.ptz.busy and now >= self.next_decision:
                self.status = f"⏸ ثابت ({self.hold_reason})"
            return
        if self.ptz.busy or now < self.next_decision:
            return
        if not self._fresh(now, frame_delta):
            # البث لسه بيورّي الحركة القديمة: لو التوقع بيقول لسه بعيد → كمل على التوقع من غير انتظار
            if self.predicted is not None and max(abs(self.predicted[0]), abs(self.predicted[1])) > PTZ_DEADBAND:
                self._pulse(now, self.predicted[0], self.predicted[1], tag="#predicted")
            return
        self.predicted = None

        if target is not None:
            self.last_seen = now
            self.scan_steps = 0
            self.net_pan = 0.0             # تتبع وجه = مرجع النظر الجديد
            dx, dy = target.offset(w, h)
            if PTZ_INVERT_X:
                dx = -dx
            if PTZ_INVERT_Y:
                dy = -dy
            if abs(dx) < PTZ_DEADBAND and abs(dy) < PTZ_DEADBAND:
                who = f" {target.name}" if target.name else ""
                self.status = f"centered on #{target.id}{who}"
                return
            self._pulse(now, dx, dy, tag=f"#{target.id}")
            return

        # مفيش وجه: المسح الاتجاهي بيتولّى لو مفعّل؛ الدوران العشوائي بس fallback
        lost_for = now - self.last_seen
        if self.scanner is not None:
            if (lost_for > 0.5 and self.scanner.mode == "idle"
                    and not self.scanner.status.startswith("SOUND")):
                self.status = "no face (sound map)"
        elif self.audio is not None and self.audio.event and lost_for > 0.5:
            direction = self.scan_dir
            if self.ptz.move(direction, SCAN_MOVE, PTZ_SPEED):
                self.moves += 1
                self.status = f"SOUND scan {direction}"
                self.scan_steps += 1
                if self.scan_steps >= SCAN_STEPS_BEFORE_TURN:
                    self.scan_dir = "LEFT" if direction == "RIGHT" else "RIGHT"
                    self.scan_steps = 0
                self.predicted = None
                self._mark_settling(now, SCAN_MOVE)
        elif lost_for > 0.5:
            self.status = "no face" + (" (listening)" if self.audio is not None else "")

