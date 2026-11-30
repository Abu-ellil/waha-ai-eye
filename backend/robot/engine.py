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
from . import ptz_state  # noqa: E402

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
        # حالة الدوران محفوظة على الديسك: الكاميرا ليها حد ميكانيكي ولازم نعرف نرجع عكس
        saved = ptz_state.load()
        self.net_pan = float(saved.get("pan_s", 0.0))
        self.last_spin_dir = saved.get("last_direction", "RIGHT")
        self.blocked_dirs = set(saved.get("blocked", []))
        self.pan_min = saved.get("pan_min")
        self.pan_max = saved.get("pan_max")
        self.calibrated = bool(saved.get("calibrated"))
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

    def gaze(self, direction: str, duration: float, hold: float = 0.0, reason: str = "أمر صوتي",
             max_seconds: float | None = None):
        """حركة يدوية مباشرة (يمين/شمال/فوق/تحت) مع تعليق التتبع التلقائي بعدها.
        بيرجّع (ok, المدة الفعلية). بيستنى المحرك لو مشغول لحد ثانيتين.
        max_seconds = حد أعلى مخصّص للفّة 180° (التتبع العادي محدود بـ PTZ_MAX_MOVE*2)."""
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
            self.scanner.goal = None
            # حدث الصوت اللي أدّى للأمر متحسبش مرّة تانية بعد ما الـ hold يخلص
            if self.scanner.audio is not None:
                self.scanner.last_events = self.scanner.audio.events
        cap = PTZ_MAX_MOVE * 2 if max_seconds is None else max_seconds
        duration = max(PTZ_MIN_MOVE / 2, min(cap, duration))
        if not self.ptz.move(direction, duration, PTZ_SPEED):
            return False, 0.0
        if self.scanner is not None:
            self.scanner.note_manual_move(direction, duration)
        sign = {"RIGHT": 1, "LEFT": -1}.get(direction, 0)
        self.net_pan += sign * duration
        self.last_spin_dir = direction
        self._clear_block(direction)
        self._persist_pan()
        self.predicted = None
        self.moves += 1
        now = time.time()
        self.status = f"{direction} {duration:.2f}s ({reason})"
        self._mark_settling(now, duration)
        self.hold(max(hold, duration + 0.4), reason)
        return True, duration

    # ---- حدود الدوران: نتتبّع آخر مسار ونعرف نرجع عكس ----
    def _persist_pan(self):
        ptz_state.save(self.net_pan, self.last_spin_dir, self.blocked_dirs,
                       self.pan_min, self.pan_max)

    @staticmethod
    def _frame_sig(frame_fn):
        try:
            frame, _ = frame_fn()
        except Exception:  # noqa: BLE001
            return None
        if frame is None:
            return None
        small = cv2.resize(frame, (160, 90), interpolation=cv2.INTER_AREA)
        return cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32)

    @staticmethod
    def _shift_px(before, after):
        """إزاحة الصورة أفقيًا + ثقة القياس (phase correlation — أثبت من فرق البكسل)."""
        try:
            win = cv2.createHanningWindow((before.shape[1], before.shape[0]), cv2.CV_32F)
            (dx, _dy), response = cv2.phaseCorrelate(before, after, win)
            return abs(float(dx)), float(response)
        except Exception:  # noqa: BLE001
            return 0.0, 0.0

    def _did_move(self, frame_fn, before):
        """الـ ACK معناه إن الأمر اتبلغ مش إن المحرك تحرّك — بنقارن إزاحة الصورة."""
        if frame_fn is None or before is None:
            return True
        after = self._frame_sig(frame_fn)
        if after is None:
            return True
        shift, response = self._shift_px(before, after)
        if response < 0.08:                 # قياس غير موثوق → نثق في الـ ACK
            return True
        if shift >= SPIN_STALL_PX:
            return True
        # إزاحة صفر مع فرق سطوع بسيط (ضوضاء/إضاءة) → كمان حركة حقيقية
        return float(np.abs(after - before).mean()) >= SPIN_STALL_DELTA

    @staticmethod
    def _opposite(d):
        return "LEFT" if d == "RIGHT" else "RIGHT"

    def _block_direction(self, d):
        self.blocked_dirs.add(d)
        self._persist_pan()
        log(f"⛔ PTZ وصل للحد في {d} — هيكمل عكس")

    def _clear_block(self, d):
        if d in self.blocked_dirs:
            self.blocked_dirs.discard(d)
            self._persist_pan()

    def _cancel_sound_scan(self):
        if self.scanner is None:
            return
        self.scanner.mode = "idle"
        self.scanner.queue = []
        self.scanner.after = None
        self.scanner.goal = None
        if self.scanner.audio is not None:
            self.scanner.last_events = self.scanner.audio.events

    def _at_limit(self, direction):
        if not self.calibrated:
            return False
        if direction == "RIGHT" and self.pan_max is not None:
            return self.net_pan >= self.pan_max - 0.05
        if direction == "LEFT" and self.pan_min is not None:
            return self.net_pan <= self.pan_min + 0.05
        return False

    def _probe_limit(self, direction, frame_fn, step, budget):
        """يلفّ في اتجاه لحد ما الصورة تثبت إن المحرك ما تحرّكش (وصل للحد)."""
        stalls = 0
        t0 = time.time()
        while time.time() - t0 < budget:
            t1 = time.time()
            while self.ptz.busy and time.time() - t1 < 2.0:
                time.sleep(0.05)
            if self.ptz.busy:
                break
            self.hold(step + SPIN_SETTLE_S + 0.8, "معايرة حدود PTZ")
            before = self._frame_sig(frame_fn) if frame_fn else None
            if not self.ptz.move(direction, step, PTZ_SPEED):
                break
            self._mark_settling(time.time(), step)
            time.sleep(step + max(0.0, SPIN_SETTLE_S))
            if not self._did_move(frame_fn, before):
                stalls += 1
                if stalls >= max(1, SPIN_STALL_HITS):
                    break
            else:
                stalls = 0
                self.net_pan += (1 if direction == "RIGHT" else -1) * step
                self.last_spin_dir = direction
                self._persist_pan()
        return self.net_pan

    def _move_towards(self, target, frame_fn, step, budget):
        """يرجع لموضع معروف بنفس منطق اكتشاف الحد."""
        t0 = time.time()
        stalls = 0
        while abs(self.net_pan - target) > step / 2 and time.time() - t0 < budget:
            direction = "LEFT" if self.net_pan > target else "RIGHT"
            if self._at_limit(direction):
                break
            t1 = time.time()
            while self.ptz.busy and time.time() - t1 < 2.0:
                time.sleep(0.05)
            if self.ptz.busy:
                break
            self.hold(step + SPIN_SETTLE_S + 0.8, "رجوع للموضع")
            before = self._frame_sig(frame_fn) if frame_fn else None
            if not self.ptz.move(direction, step, PTZ_SPEED):
                break
            self._mark_settling(time.time(), step)
            time.sleep(step + max(0.0, SPIN_SETTLE_S))
            if not self._did_move(frame_fn, before):
                stalls += 1
                if stalls >= max(1, SPIN_STALL_HITS):
                    break
            else:
                stalls = 0
                self.net_pan += (1 if direction == "RIGHT" else -1) * step
                self.last_spin_dir = direction
                self._persist_pan()

    def calibrate_limits(self, frame_fn=None, step=None, budget=None):
        """يجرب يمين وشمال عشان يعرف حدود المحرك الفعلية ويحفظها.
        بيرجّع (ok, min, max) بالثواني من نقطة الصفر."""
        if self.ptz is None:
            return False, None, None
        step = max(0.3, float(step or SPIN_STEP_S / 2))
        budget = max(step * 8, float(budget or SPIN_MAX_S))
        self._cancel_sound_scan()
        self.calibrated = False
        self.blocked_dirs = set()
        self._persist_pan()
        start = self.net_pan
        right = self._probe_limit("RIGHT", frame_fn, step, budget / 3)
        self._move_towards(start, frame_fn, step, budget / 4)
        left = self._probe_limit("LEFT", frame_fn, step, budget / 3)
        self.pan_min, self.pan_max = left, right
        self.calibrated = True
        self.blocked_dirs = set()
        self._move_towards((left + right) / 2, frame_fn, step, budget / 4)
        self._persist_pan()
        self.status = f"حدود PTZ: {left:.1f}..{right:.1f}ث"
        return True, left, right

    def search_360(self, faces_fn, frame_fn=None, direction=None):
        """يلفّ 360° على دفعات لحد ما يلاقي وجه؛ لو وصل لحد المحرك يعكس ويكمّل.
        بيرجّع (found, seconds, face)."""
        if self.ptz is None or faces_fn is None:
            return False, 0.0, None
        direction = direction or self.last_spin_dir
        if direction not in ("LEFT", "RIGHT"):
            direction = "RIGHT"
        if PTZ_INVERT_X:
            direction = self._opposite(direction)
        if direction in self.blocked_dirs or self._at_limit(direction):
            direction = self._opposite(direction)
        step = max(0.2, SPIN_STEP_S)
        settle = max(0.0, SPIN_SETTLE_S)
        budget = max(step * 2, SPIN_MAX_S)
        full = max(step, 2 * TURN_180_S)          # 360° بالثواني
        self._cancel_sound_scan()
        start = time.time()
        moved = 0.0
        stalls = 0
        while moved < full and time.time() - start < budget:
            t0 = time.time()
            while self.ptz.busy and time.time() - t0 < 2.0:
                time.sleep(0.05)
            if self.ptz.busy:
                break
            if self._at_limit(direction):          # حد معروف — عكس قبل ما نبعت أمر مستحيل
                direction = self._opposite(direction)
                self.last_spin_dir = direction
                self._persist_pan()
                continue
            self.hold(step + settle + 0.8, "بحث 360°")
            before = self._frame_sig(frame_fn) if frame_fn else None
            if not self.ptz.move(direction, step, PTZ_SPEED):
                self._block_direction(direction)
                direction = self._opposite(direction)
                self.last_spin_dir = direction
                stalls = 0
                continue
            self._mark_settling(time.time(), step)
            self.status = f"بحث 360° {moved:.1f}/{full:.1f}s ({direction})"
            time.sleep(step + settle)             # الحركة + تأخير بث RTSP
            try:
                faces = faces_fn() or []
            except Exception:                     # noqa: BLE001 — الكاميرا مش Condition للبحث
                faces = []
            if faces:
                face = max(faces, key=lambda f: f.get("area", 0.0))
                self.set_focus(face.get("name") or None, face.get("id"))
                self.last_spin_dir = direction
                self._persist_pan()
                self.release()
                self.hold(6.0, "لاقيت وجه")   # خلّي التتبع يلمّه شوية بدل ما المسح الصوتي يسرقه
                self.status = f"لاقيت وجه بعد {moved:.1f}s"
                return True, moved, face
            if not self._did_move(frame_fn, before):
                stalls += 1
                if stalls >= max(1, SPIN_STALL_HITS):
                    self._block_direction(direction)
                    direction = self._opposite(direction)
                    self.last_spin_dir = direction
                    stalls = 0
                continue                          # مفيش حركة فعلية → ماتحسبش في المسار
            stalls = 0
            moved += step
            self._clear_block(direction)
            self.net_pan += (1 if direction == "RIGHT" else -1) * step
            self.moves += 1
            self.last_spin_dir = direction
            self._persist_pan()
        self.release()
        self.status = "دورة كاملة — مفيش وجه"
        return False, moved, None

    def return_to_saved(self, frame_fn=None, target_s: float = 0.0):
        """يرجع لآخر مسار معروف (نقطة الصفر) بعكس الاتجاه — لو لقى حد بيقف."""
        if self.ptz is None:
            return False
        step = max(0.2, SPIN_STEP_S)
        settle = max(0.0, SPIN_SETTLE_S)
        start = time.time()
        stalls = 0
        self._cancel_sound_scan()
        while abs(self.net_pan - target_s) > step / 2 and time.time() - start < max(step * 2, SPIN_MAX_S):
            direction = "LEFT" if self.net_pan > target_s else "RIGHT"
            if PTZ_INVERT_X:
                direction = self._opposite(direction)
            if direction in self.blocked_dirs or self._at_limit(direction):
                log(f"⛔ مش قادر أرجع أكتر — {direction} وصل للحد")
                break
            t0 = time.time()
            while self.ptz.busy and time.time() - t0 < 2.0:
                time.sleep(0.05)
            if self.ptz.busy:
                break
            self.hold(step + settle + 0.8, "رجوع للمسار")
            before = self._frame_sig(frame_fn) if frame_fn else None
            if not self.ptz.move(direction, step, PTZ_SPEED):
                self._block_direction(direction)
                break
            self._mark_settling(time.time(), step)
            time.sleep(step + settle)
            if not self._did_move(frame_fn, before):
                stalls += 1
                if stalls >= max(1, SPIN_STALL_HITS):
                    self._block_direction(direction)
                    break
                continue
            stalls = 0
            self._clear_block(direction)
            self.net_pan += (1 if direction == "RIGHT" else -1) * step
            self.last_spin_dir = direction
            self._persist_pan()
        done = abs(self.net_pan - target_s) <= step / 2
        self.status = "رجعت لآخر مسار" if done else "مقدرتش أرجع للمسار"
        return done

    def center(self, hold: float = 2.0) -> bool:
        """يرجع بالكادر للنص باعكس صافي الحركة اليدوية (لو صفر → مفيش حركة)"""
        self.release()
        if self.ptz is None or not self.net_pan or abs(self.net_pan) <= 0.05:
            return self.ptz is not None
        direction = "LEFT" if self.net_pan > 0 else "RIGHT"
        ok, _ = self.gaze(direction, min(abs(self.net_pan), PTZ_MAX_MOVE * 2), hold, "رجوع للنص")
        if ok:
            self.net_pan = 0.0
            self._persist_pan()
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

    @staticmethod
    def _want(dx, dy):
        """الاتجاه والمدة المطلوبين لخطأ معيّن (من -1 لـ +1)."""
        if abs(dx) >= abs(dy):
            direction, err, gain = ("RIGHT" if dx > 0 else "LEFT"), abs(dx), PTZ_GAIN_X
        else:
            direction, err, gain = ("DOWN" if dy > 0 else "UP"), abs(dy), PTZ_GAIN_Y
        duration = min(PTZ_MAX_MOVE, max(PTZ_MIN_MOVE, err * gain))
        return direction, err, duration

    def _pulse(self, now, dx, dy, tag):
        direction, err, duration = self._want(dx, dy)
        gain = PTZ_GAIN_X if direction in ("LEFT", "RIGHT") else PTZ_GAIN_Y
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

