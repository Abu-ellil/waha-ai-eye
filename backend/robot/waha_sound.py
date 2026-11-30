"""
مسح اتجاه الصوت بكاميرا PTZ + ميكروفون واحد (مايك الكاميرا)
================================================================
مايك الكاميرا mono ومفيش فرق توقيت بين قنايتين → مفيش TDOA. الحل هنا إن الميك
بيركب على رأس الكاميرا: بنلفّ المحرك على زوايا مختلفة، وبنقيس مستوى الصوت في كل
زاوية بعد ما البث يهدى (RTSP متأخر ~1.5 ث)، وبنبني خريطة: زاوية → مستوى صوت.
لما يحصل حدث صوتي تاني، الكاميرا تلفّ مباشرة على الزاوية اللي في الخريطة أعلى صوت.

ده تقديري (بيفترض إن الصوت مستمر شوية وإن جسم الكاميرا بيعمل attenuation
للصوت من الخلف) — بس شغال بالعتاد الموجود من غير مايك إضافي.

الواجهة:
    scanner = SoundScanner(ptz, audio, gain_x=PTZ_GAIN_X, on_move=callback)
    scanner.tick(now, allow_search=(مفيش وجه), allow_move=(المحرك فاضي))
    scanner.note_manual_move(direction, duration)   # عشان حركات تتبع الوجه تعدّل الخريطة
    scanner.speaking_fn = lambda: الروبي verbally مشغول   # عشان مايلفّش على صوته هو
"""

import time

IDLE = "idle"
MOVING = "moving"
SAMPLING = "sampling"


class SoundScanner:
    def __init__(self, ptz, audio, gain_x=1.75, step_s=0.8, max_bins=3,
                 settle_s=1.7, sample_s=1.0, min_db=5.0, margin_db=0.0,
                 min_hits=1, speed=4, max_turn_s=10.0, map_ttl_s=180.0, on_move=None):
        self.ptz = ptz
        self.audio = audio
        self.available = ptz is not None and audio is not None and audio.available
        self.gain_x = gain_x
        self.step_s = step_s
        self.step_units = step_s / gain_x          # إزاحة المحرك لكل خانة (وحدات معايرة: 1 = نص الكادر)
        self.max_bins = max_bins
        self.settle_s = settle_s
        self.sample_s = sample_s
        self.min_db = min_db
        self.margin_db = margin_db
        self.min_hits = min_hits
        self.map_ttl_s = map_ttl_s
        self.now = time.time()
        self.speed = speed
        self.max_turn_s = max_turn_s
        self.on_move = on_move

        self.scores = {}        # bin -> متوسط dB فوق أرضية الضوضاء
        self.hits = {}          # bin -> عدد مرات القياس
        self.measured_at = {}   # bin -> آخر قياس (لإهمال الخريطة القديمة)
        self.pan = 0.0          # إجمالي حركةPan المتراكمة (وحدات معايرة)
        self.bin = 0            # أوضع الحالي = round(pan / step_units)
        self.mode = IDLE
        self.after = None       # "sweep" | "turn" — إيه اللي بنعمله بعد القياس
        self.goal = None
        self.sample_start = 0.0
        self.sample_end = 0.0
        self.sample_peak = -1e9
        self.queue = []
        self.sweep_sign = 1
        self.last_events = audio.events if audio is not None else 0
        self.status = "sound map empty"
        self.moves = 0
        self.speaking_fn = None
        self.best_bin = None

    # ------------------------------------------------------------------
    def note_manual_move(self, direction, duration):
        """تتبع الوجه حرّك المحرك — لازم نعرف عشان نعدّل عنوان الخريطة."""
        if direction == "RIGHT":
            self.pan += duration / self.gain_x
        elif direction == "LEFT":
            self.pan -= duration / self.gain_x
        else:
            return
        self.bin = round(self.pan / self.step_units)
        self.best_bin = self.best()

    # ------------------------------------------------------------------
    def best(self):
        cand = [(s, self.measured_at.get(b, 0.0), b) for b, s in self.scores.items()
                if self.hits.get(b, 0) >= self.min_hits and s >= self.min_db
                and self.now - self.measured_at.get(b, 0) <= self.map_ttl_s]
        if not cand:
            return None
        cand.sort(reverse=True)          # الأعلى صوتاً، ثم الأحدث قياساً
        if len(cand) >= 2 and cand[0][0] - cand[1][0] < self.margin_db:
            return None
        return cand[0][2]

    def _record(self, bin_idx, peak):
        if peak < self.min_db:
            # الزاوية دي ساكتة دلوقتي → امسح قياسها القديم عشان الخريطة ماتضلّش قديمة
            self.scores.pop(bin_idx, None)
            self.hits.pop(bin_idx, None)
            self.measured_at.pop(bin_idx, None)
            self.best_bin = self.best()
            return
        old = self.scores.get(bin_idx, 0.0)
        n = self.hits.get(bin_idx, 0)
        alpha = 0.5 if n < 3 else 0.3
        self.scores[bin_idx] = old + alpha * (peak - old) if n else peak
        self.hits[bin_idx] = n + 1
        self.measured_at[bin_idx] = self.now
        self.best_bin = self.best()

    @staticmethod
    def _fmt_bin(b):
        return f"{b:+d}" if b else "0"

    # ------------------------------------------------------------------
    def _start_move(self, target, now, after):
        delta = target - self.bin
        if delta == 0:
            self.mode = SAMPLING
            self.after = after
            self.goal = target
            self.sample_start = now
            self.sample_end = now + self.sample_s
            self.sample_peak = -1e9
            self.status = f"SOUND listen {self._fmt_bin(target)}"
            return True
        direction = "RIGHT" if delta > 0 else "LEFT"
        duration = min(abs(delta) * self.step_s, self.max_turn_s)
        if not self.ptz.move(direction, duration, self.speed):
            return False
        self.note_manual_move(direction, duration)
        self.mode = MOVING
        self.after = after
        self.goal = target
        self.sample_start = now + duration + self.settle_s
        self.sample_end = self.sample_start + self.sample_s
        self.sample_peak = -1e9
        self.moves += 1
        self.status = f"SOUND {'→' if after == 'turn' else 'scan'} {direction} {duration:.1f}s → {self._fmt_bin(target)}"
        if self.on_move is not None:
            self.on_move(duration)
        return True

    def _on_event(self, now, allow_move):
        best = self.best()
        if best is not None:
            self._start_move(best, now, "turn")
            return
        # خريطة غير كافية → مسح من الوضع الحالي للخارج (الصوت لسه بيحصل دلوقتي)
        offsets = [0]
        for k in range(1, self.max_bins + 1):
            offsets += ([k, -k] if self.sweep_sign > 0 else [-k, k])
        self.sweep_sign *= -1
        self.queue = [self.bin + o for o in offsets]
        self.status = f"SOUND learn map ({len(self.queue)} زوايا)"
        if self.queue:
            self._start_move(self.queue.pop(0), now, "sweep")

    # ------------------------------------------------------------------
    def tick(self, now, allow_search=True, allow_move=True):
        if not self.available or self.audio is None:
            return
        self.now = now
        # صوت الروبي نفسه مش مصدر خارجي
        speaking = self.speaking_fn() if self.speaking_fn is not None else False
        if not speaking and self.audio.events != self.last_events:
            self.last_events = self.audio.events
            if allow_search and self.mode == IDLE:
                self._on_event(now, allow_move)

        if speaking and self.mode != IDLE:
            # اتقطع المسح بسبب كلام الروبي → سيب الخريطة زي ما هي
            self.mode = IDLE
            self.queue = []
            self.status = "sound map paused (speaking)"

        if self.mode == MOVING:
            if now < self.sample_start:
                return
            self.mode = SAMPLING

        if self.mode == SAMPLING:
            if now < self.sample_end:
                lvl = self.audio.level_db - self.audio.noise_db
                if lvl > self.sample_peak:
                    self.sample_peak = lvl
                return
            # خلص القياس
            peak = self.sample_peak if self.sample_peak > -1e8 else 0.0
            self._record(self.bin, peak)
            after = self.after
            self.mode = IDLE
            self.after = None
            self.goal = None
            self.status = f"sound map {len(self.hits)}/{2 * self.max_bins + 1} bins"
            if after == "sweep":
                if self.queue and allow_move and not speaking:
                    self._start_move(self.queue.pop(0), now, "sweep")
                else:
                    best = self.best()
                    if best is not None and self.audio.event and not speaking:
                        self._start_move(best, now, "turn")
                    elif not self.queue:
                        self.status = "sound map ready" + (f" → bin {self._fmt_bin(best)}" if best is not None else "")
            elif after == "turn":
                self.status = f"at sound bin {self._fmt_bin(self.bin)}"

    # ------------------------------------------------------------------
    def summary(self):
        if not self.scores:
            return "empty"
        return " ".join(f"{self._fmt_bin(b)}:{s:.0f}dB/{self.hits.get(b, 0)}"
                        for b, s in sorted(self.scores.items()))
