"""اختبار تنفيذ أوامر المخرّج من غير كاميرا ولا صوت: روبوت وحوار وهميين بيسجّلوا كل نداء.
شغّل: py test_director_exec.py"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("WAHA_DATA_DIR", str(Path(__file__).resolve().parent / "_testdata"))

from waha_director import Director  # noqa: E402


class Track:
    def __init__(self, tid, name, cx):
        self.id, self.name, self.cx = tid, name, cx


class Robot:
    """وهمي: وجوه ثابتة + تسجيل النداءات"""
    def __init__(self, faces):
        self.faces = faces            # [(id, name, cx)]
        self.calls = []
        self.focused = None
        self.registered = []
        self.engine = type("E", (), {"gallery": ["محمود", "وحيد"]})()   # الأسماء المسجلة

    def say(self, m): self.calls.append(("say", m))
    def look(self, d, dur, hold=None, max_seconds=None): self.calls.append(("look", d, round(dur, 2))); return True, dur
    def search_360(self): self.calls.append(("search_360",)); return True, 4.5, {"id": 1, "name": "محمود", "area": 0.1}
    def return_to_saved(self): self.calls.append(("return_to_saved",)); return True
    def calibrate_ptz(self): self.calls.append(("calibrate_ptz",)); return {"ok": True, "pan_min": -4.0, "pan_max": 4.0}
    def center(self): self.calls.append(("center",)); return True
    def faces_now(self): return [{"id": i, "name": n, "cx": x, "cy": 0.5, "area": 0.05} for i, n, x in self.faces]
    def track(self, tid): return next((Track(i, n, x) for i, n, x in self.faces if i == tid), None)
    def track_by_name(self, name): return next((Track(i, n, x) for i, n, x in self.faces if n == name), None)
    def focused_track(self): return self.track(self.focused[1]) if self.focused else None
    def focus(self, name, tid, release=False): self.focused = (name, tid); self.calls.append(("focus", name))
    def greet(self, name): self.calls.append(("greet", name)); return f"أهلاً يا {name}"
    def register_track(self, name, tid): self.registered.append(name); self.calls.append(("register", name)); return 4


class Talker:
    def __init__(self, partner):
        self.partner_name, self.partner_track = partner
        self.prev_partner = ("وحيد", 2) if partner[0] == "الضيف" else None
        self.history = []
        self.switched = None
        self.renamed = None
        self.answers = []
        self.heard = []
        self.spoken = []
    def _speak(self, t): self.spoken.append(t)
    def _listen(self, secs): self.heard.append(secs); return self.answers.pop(0) if self.answers else ""
    def _wait_greeting(self): pass
    def switch_partner(self, name, tid, new=False, situation=None): self.switched = (name, tid, new); self.prev_partner = (self.partner_name, self.partner_track)
    def rename_partner(self, name, tid): self.renamed = name; self.partner_name, self.partner_track = name, tid


def run(phrase, partner=("الضيف", 1), faces=((1, "", 0.3), (2, "وحيد", 0.8)), answers=()):
    robot = Robot(list(faces))
    talker = Talker(partner)
    talker.answers = list(answers)
    d = Director(robot, talker, log=lambda *a: None)
    r = d.handle(phrase)
    calls = [c for c in robot.calls if not (c[0] == "say" and ("🎯" in c[1] or c[1].startswith("🙋")))]
    print(f"{phrase!r:34} → {r.kind:10} | {calls} | سجل: {robot.registered} | حوال: {talker.switched} | قال: {talker.spoken}")
    return robot, talker, r


if __name__ == "__main__":
    run("بص يمين")
    run("بص شمال شوية")
    run("وراك")
    run("قدامك")
    run("دور عليا")
    run("ارجع لمكانك")
    run("اعرف حدود الكاميرا")
    run("ارجع في النص")
    run("بصلي", partner=("وحيد", 2), faces=((1, "محمود", 0.3), (2, "وحيد", 0.8)))
    run("بصلي", partner=("الضيف", 1), faces=((1, "", 0.3), (2, "وحيد", 0.8)))          # الصاحب مش متعرف → بيتسجل
    run("دا انا", partner=("الضيف", 1), faces=((1, "", 0.3), (2, "وحيد", 0.8)))          # da ana → تسجيل + rename
    run("دا وحيد", partner=("محمود", 1), faces=((1, "محمود", 0.3), (2, "", 0.8)), answers=("ايوه",))
    run("اللي على اليمين دا كريم", partner=("محمود", 1), faces=((1, "محمود", 0.3), (2, "", 0.8)), answers=("",))
    run("دا انا واللي على الشمال ده كريم", partner=("الضيف", 1), faces=((1, "", 0.3), (2, "", 0.8)), answers=("",))
    run("كلم وحيد", partner=("محمود", 1), faces=((1, "محمود", 0.3), (2, "وحيد", 0.8)))
    run("ارجع", partner=("وحيد", 2), faces=((1, "محمود", 0.3), (2, "وحيد", 0.8)))     # prev = وحيد نفسه → مش فاكر
    run("ارجع", partner=("وحيد", 2), faces=((1, "محمود", 0.3), (2, "وحيد", 0.8)))
    run("عايز محمود", partner=("وحيد", 2), faces=((1, "محمود", 0.3), (2, "وحيد", 0.8)), answers=("قول له يجي حالا",))
    run("تعرف تعمل ايه")
    run("اروح فين")
