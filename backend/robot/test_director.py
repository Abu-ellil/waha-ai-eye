"""اختبارات فهم أوامر التوجيه — شغّل: py -m pytest test_director.py  (أو py test_director.py)"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("WAHA_DATA_DIR", str(Path(__file__).resolve().parent / "_testdata"))

from waha_director import parse  # noqa: E402

KNOWN = ["محمود", "وحيد"]
OWNER = "محمود"

# (الجملة, kind, direction|side|name)
CASES = [
    # نظر
    ("بص يمين", "look", "RIGHT"), ("بص شمال", "look", "LEFT"), ("بص يمين شوية", "look", "RIGHT"),
    ("بص شمال كمان", "look", "LEFT"), ("بص فوق", "look", "UP"), ("بص تحت شوية", "look", "DOWN"),
    ("بص على اليمين", "look", "RIGHT"), ("بص لليمين", "look", "RIGHT"), ("بص بالشمال", "look", "LEFT"),
    ("بص علي الشمال", "look", "LEFT"), ("شوف يمين", "look", "RIGHT"), ("لف يمين", "look", "RIGHT"),
    ("اتلف شمال", "look", "LEFT"), ("حول يمين", "look", "RIGHT"), ("يمين", "look", "RIGHT"),
    ("شمال شوية", "look", "LEFT"), ("بص يمين كتير", "look", "RIGHT"), ("عايز بص يمين", "look", "RIGHT"),
    ("لو سمحت بص يمين", "look", "RIGHT"), ("بص يمين يا وحش", "look", "RIGHT"), ("شوف شمال", "look", "LEFT"),
    ("ابص على الشمال", "look", "LEFT"), ("بص علي اليمين شوية", "look", "RIGHT"),
    # لفّة 180°
    ("دور عليا", "spin", None), ("لف عليا", "spin", None), ("دور حولين", "spin", None),
    ("ارجع لمكانك", "go_back", None), ("رجع زي ما كنت", "go_back", None),
    ("اعرف حدود الكاميرا", "calibrate", None), ("اعرف حدودك", "calibrate", None),
    ("وراك", "turn180", "RIGHT"), ("قدامك", "turn180", "RIGHT"), ("بص وراك", "turn180", "RIGHT"),
    ("لف قدامك", "turn180", "RIGHT"), ("دور وراك", "turn180", "RIGHT"), ("وراك يا روبوت", "turn180", "RIGHT"),
    # النص
    ("ارجع في النص", "center", None), ("بص قدام", "center", None), ("في النص", "center", None),
    ("رجع في النص", "center", None), ("بص في النص", "center", None), ("بص على النص", "center", None),
    # بصلي
    ("تعالى هنا", "look_at_me", None), ("بصلي", "look_at_me", None), ("بص عليا", "look_at_me", None),
    ("بص هنا", "look_at_me", None), ("ارجعلي", "look_at_me", None), ("تعالى", "look_at_me", None),
    ("ارجع هنا", "look_at_me", None),
    # أسماء
    ("بص على وحيد", "look_at", "وحيد"), ("بص على محمود", "look_at", "محمود"), ("شوف وحيد", "look_at", "وحيد"),
    ("كلم وحيد", "talk_to", "وحيد"), ("ارجع كلم وحيد", "talk_to", "وحيد"), ("كمل مع وحيد", "talk_to", "وحيد"),
    ("انا عايز اكلم وحيد", "talk_to", "وحيد"),
    # رجوع للحوار السابق
    ("ارجع", "talk_prev", None), ("كمل معاه", "talk_prev", None), ("كمل مع الضيف", "talk_prev", None),
    ("ارجع للضيف", "talk_prev", None),
    # التعريف
    ("دا انا", "self", None), ("انا محمود", "self", None), ("اسمي محمود", "self", None),
    ("دا وحيد", "intro", "وحيد"), ("ده اسمه وحيد", "intro", "وحيد"), ("اسمه كريم", "intro", "كريم"),
    ("اسمي أحمد", "intro", "أحمد"), ("دي سارة", "intro", "سارة"), ("دا اخويا كريم", "intro", "كريم"),
    ("اللي على اليمين دا وحيد", "intro_side", "right"), ("اللي على الشمال اسمه كريم", "intro_side", "left"),
    ("اللي على يميني دا وحيد", "intro_side", "left"), ("اللي على اليمين", "look_side", "right"),
    ("دا انا واللي على اليمين دا وحيد", "intro_side", "right"),
    ("دا انا واللي على الشمال ده كريم", "intro_side", "left"),
    # نداء الصاحب (من الضيف)
    ("عايز محمود", "call_owner", None), ("محمود فين", "call_owner", None), ("ممكن أشوف محمود", "call_owner", None),
    ("محتاج محمود", "call_owner", None), ("في حاجة لمحمود", "call_owner", None), ("قول لمحمود يجي", "call_owner", None),
    ("هو محمود فين", "call_owner", None), ("هات محمود", "call_owner", None), ("وحيد عايز محمود", "call_owner", None),
    # مساعدة
    ("تعرف تعمل ايه", "help", None), ("الاوامر", "help", None),
    # مش أوامر (كلام عادي)
    ("اروح فين", "none", None), ("محمود مش هنا", "none", None), ("بص يا وحش", "none", None),
    ("شوفلي حل", "none", None), ("بص عايز أقولك حاجة", "none", None), ("ده اللي بقولك عليه", "none", None),
    ("ده كلام", "none", None), ("دا مش كلام", "none", None), ("محمود قال كده", "none", None),
    ("وحيد بيغلط", "none", None), ("ازيك يا روبوت", "none", None),
    ("ده لعب", "none", None), ("محمود", "none", None), ("بص على اللي على اليمين", "look_side", "right"),
    ("بص، اللي على اليمين ده شكل كويس", "look_side", "right"), ("دي سارة", "intro", "سارة"),
]


def run() -> int:
    bad = 0
    for phrase, kind, extra in CASES:
        c = parse(phrase, known=KNOWN, owner=OWNER)
        got = c.direction or c.side or c.name
        if c.kind != kind or (extra is not None and got != extra):
            bad += 1
            print(f"❌ {phrase!r:42} → {c.kind} {got!r}   (المتوقع {kind} {extra!r})")
    print(f"\n{len(CASES) - bad}/{len(CASES)} نجحوا")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(run())
