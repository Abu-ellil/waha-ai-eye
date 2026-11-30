"""المخرّج الصوتي — توجيه الروبوت بالكلام من غير ما يستنى الدماغ
================================================================
بيشتغل جوه خيط الحوار (waha_llm.Talker): أول ما الكلام يتفكّ، بيتفحص هنا قبل ما يروح
للموديل. لو أمر توجيه بيتنفّذ فورًا وبيرجّع handled=True فالحوار ما يبعتهوش للموديل.

الأوامر (عامية، بتتفهم بصيغ كتير):
  بص يمين / بص شمال / بص فوق / بص تحت [شوية|كمان|كتير]   → حركة PTZ + تعليق التتبع شوية
  ارجع في النص / بص قدام / في النص                        → رجوع للنص
  بصلي / بص عليا / تعالى هنا                               → تركيز على صاحب المعمل
  بص على وحيد / كلم وحيد / ارجع كلم وحيد / كمل مع وحيد    → تركيز عليه (+ تحويل الحوار)
  ارجع / كمل معاه / كمل مع الضيف                          → رجوع للشخص اللي كان بيكلمه
  دا انا / انا محمود                                      → التعريف بنفسه (الصاحب)
  دا وحيد / ده اسمه وحيد / اسمه وحيد / اسمي أحمد          → تأكيد + تسجيل سريع + تحية + حوار معاه
  دا انا واللي على اليمين دا وحيد                         → الاتنين مع بعض
  اللي على اليمين (بس)                                    → بص عليه
  (الضيف) عايز محمود / محمود فين / ممكن أشوف محمود         → يبص للصاحب ينقل الطلب، يسمع رده، يرجع للضيف
  تعرف تعمل إيه / الأوامر                                 → يقول الأوامر

من السطر:  py waha_director.py "بص يمين"   → يطبع الأمر المفهوم
"""
from __future__ import annotations

import re
import sys
from dataclasses import dataclass

import config as C
from waha_ask import _norm, clean_name

FILLERS = {"انت", "انته", "انتا", "انتو", "يا", "روبوت", "وحش", "لو", "سمحت", "سمحتي", "من", "فضلك",
           "فضلكم", "بعد", "اذنك", "رجاء", "بقي", "بقى", "طب", "طيب", "يعني", "ازيك", "عزيزي",
           "باشا", "فندم", "سيدي", "هو", "هيا", "يلا", "تحيه", "تحية", "اهلا", "السلام", "عليكم",
           "اعمل", "اعملي", "عشان", "علشان", "ياعم", "معلش", "آسف", "اسف", "رايك", "قول"}
LOOK_VERBS = {"بص", "ابص", "بصو", "بصي", "بصى", "شوف", "شو", "شوفي", "لف", "اتلف", "لفت", "حول", "حولي",
              "انظر", "نظر", "look", "turn", "بصيت", "شوفت", "بصوا", "شوفوا"}
TALK_VERBS = {"كلم", "اتكلم", "احكي", "احكى", "كمل", "كممل", "ارجع", "رجع", "روح", "هات", "نادي", "نادى",
              "ندي", "ندى", "نداء", "كلمه", "كلمو", "اتكلمو", "احكيو", "حكي", "احكيله", "كلامه", "كلامو"}
PREPS = {"على", "علي", "ع", "ل", "الى", "الي", "مع", "معا", "معاه", "ليه", "لحدي", "لحد", "في", "ناحيه",
         "ناحية", "جه", "جنب", "جوه", "برا", "قدام", "ورا", "قدامك", "بتاع", "بتاعت"}
AMOUNT = {"شويه": 0.6, "شوي": 0.6, "شوية": 0.6, "كمان": 1.0, "برضه": 1.0, "اكتر": 1.8, "اكن": 1.8,
          "كتير": 1.8, "كثير": 1.8, "قوي": 1.8, "كبير": 1.8}
RIGHT = {"يمين", "يميننا", "يمينك", "يمينكم", "يمينه", "يمينو", "right"}
LEFT = {"شمال", "شمالنا", "شمالك", "شمالكم", "شماله", "شمالو", "يسار", "يسارنا", "left"}
# «وراك / قدامك» = لفّة 180° (مش مجرد نظر لجانب). «قدام» لوحده لسه يعني «ارجع في النص».
TURN_180_WORDS = {"وراك", "وراي", "ورايا", "خلفك", "خلف", "back", "behind",
                  "قدامك", "قدامي", "امامك", "امام", "front", "forward"}
# «دور عليا» = لفّ 360° بالتصوير لحد ما يلاقي وجه (مش مجرد تركيز على وجه موجود)
SPIN_WORDS = {"دور عليا", "دور علي", "استدير عليا", "استدير علي", "دور حولين", "لف حولين",
              "دور على الصوت", "دور لحد ما تلاقي حد", "لف عليا", "لف ليا", "دور في الكادر"}
GO_BACK_WORDS = {"ارجع لمكانك", "رجع لمكانك", "رجع زي ما كنت", "ارجع زي ما كنت", "ارجع لآخر مكان",
                 "رجع لآخر مكان", "ارجع لآخر دوران", "رجع لآخر دوران", "ارجع للوضع اللي كان"}
CALIB_WORDS = {"اعرف حدود الكاميرا", "اعرف حدودك", "جرّب حدودك", "جرب حدودك", "اتعلّم حدود الكاميرا",
               "اتعلم حدود الكاميرا", "عايز تعرف حدودك"}
UP = {"فوق", "فوقاني", "up"}
DOWN = {"تحت", "تحتاني", "down"}
MINE = {"يميني", "يمينك", "شمالي", "شمالك", "يساري"}          # يمين المتكلم مش يمين الكادر
CENTER_WORDS = {"نص", "وسط", "center", "قدام", "قدامك", "قدامي"}
MARKERS = {"دا", "ده", "دي", "ذا", "دو", "اسمه", "اسمها", "اسمو", "اسمى", "بيسمى", "بيسموه", "اسم", "اسمة",
           "بيتسمى", "المسمى", "اسمهو"}
RELATIONS = {"اخويا", "اخوي", "اخو", "اخوه", "صاحبي", "صاحبى", "صاحب", "صاحبه", "زميلي", "زميلى", "زميل", "ابني",
             "ابن", "عمي", "خالي", "ماما", "بابا", "الاستاذ", "استاذ", "مستر", "مهندس", "دكتور", "مدام",
             "انسة", "بتاع", "الولد", "ولد", "الراجل", "راجل", "البنت", "بنت", "الواقف", "القاعد"}
STOP = {"اللي", "اللى", "الذي", "الذى", "مش", "عايز", "عايزه", "اريد", "ابغي", "بدي", "انا", "انى", "احنا",
        "هو", "هي", "في", "علي", "على", "بس", "كده", "كدا", "ليه", "ازاي", "ازي", "فين", "فيين", "مين", "لا",
        "ايوه", "ايوة", "اه", "اوك", "تمام", "خلاص", "كلام", "موضوع", "حاجة", "حاجه", "شغل", "صح", "غلط",
        "لازم", "مفيش", "فيه", "ده", "دا", "دي", "دلوقتي", "دلوقت", "النهارده", "بكرة", "بكره", "امبارح", "امس",
        "واحد", "واحده", "اثنين", "تلاته", "تلات", "كبير", "صغير", "شاب", "راجل", "ست", "ولد", "بنت", "حاج",
        "شكل", "كويس", "كويسه", "حلو", "جميل", "شبه", "زي", "مثل", "بتاع", "لعب", "جد", "هنا", "لسه", "برضه",
        "كفاية", "كفايه", "شكرا", "سلام", "باي", "هوروح", "روحت", "ماشي", "كمان", "دلوقتي"}
CALL_OWNER = re.compile(
    r"عايز|ابغي|بدي|ممكن|فين|فيين|محتاج|قوله|قول|كلم|اتكلم|احكي|نادي|ناديه|نديه|في حاجه|اشوف|شوفه|شوفوه|"
    r"يساعدني|يساعد|يطلع|يجيب|يرد|عنده|معاه|تعالى يا|تعالي يا|ابعتله|ييجي|يجي|يجى|اوريه|وريه|"
    r"عرفني|عرفه|عايزاه|محتاجهو|مستنيه|مستني|مستناه|اقوله|اقول|احكيله|اوصلله|ابلغه|هات|جيبه|تعالى معايا|"
    r"تعالي معايا|عايزين|عايزينه|قولوله"
)
HELP_ASK = re.compile(r"تعرف تعمل|تعرفي تعملي|تعمل ايه|تعملي ايه|الاوامر|اوامرك|اوامر|commands|command|help|مساعده|مساعدة")
NO = ("لا", "مش", "مو", "غلط", "forget", "no", "nope", "لسه")
YES = ("ايوه", "ايوة", "نعم", "صح", "اكيد", "تمام", "بلى", "yes", "yeah", "yep", "ok", "okay", "اه")

_AR = re.compile(r"[\u0621-\u064A\u0660-\u0669a-zA-Z]+")     # حروف وأرقام بس (العلامات العربية زي «،» مش كلمات)
NEG = {"مش", "لا", "مفيش", "لسه", "بدون", "غير", "مو"}


def tokens(text: str) -> list[tuple[str, str]]:
    """[(كلمة منوّعة، كلمة أصلية)] من غير علامات وحشو — أ إ آ → ا، ة → ه، ى → ي"""
    out = []
    for raw in _AR.findall(text or ""):
        w = _norm(raw)
        if w and w not in FILLERS:
            out.append((w, raw))
    return out


def _strip(w: str, prefixes=("ال", "بال", "لل", "ولل", "وبال", "وال", "ل", "و", "ب")) -> str:
    for p in sorted(prefixes, key=len, reverse=True):
        if len(w) > len(p) + 1 and w.startswith(p):
            return w[len(p):]
    return w


@dataclass
class Command:
    kind: str = "none"                 # look | turn180 | spin | go_back | calibrate | center | look_at_me | look_at | talk_to | talk_prev | intro | intro_side | look_side | self | call_owner | help | none
    direction: str | None = None       # RIGHT / LEFT / UP / DOWN
    amount: float = 1.0                # مضاعف مدة الحركة
    side: str | None = None            # right / left في إحداثيات الكادر
    name: str | None = None
    self_first: bool = False           # «دا انا واللي على اليمين دا وحيد»
    rest: str = ""


def _is_verb(w: str, verbs: set[str]) -> bool:
    """بص / ابص / بصيت؛ كلم / اكلم / بكلم / يتكلم"""
    if w in verbs:
        return True
    return len(w) > 3 and w[0] in "ايتبن" and w[1:] in verbs


def _dir(word: str) -> str | None:
    w = _strip(word)
    if w in RIGHT:
        return "RIGHT"
    if w in LEFT:
        return "LEFT"
    if w in UP:
        return "UP"
    if w in DOWN:
        return "DOWN"
    return None


def _side(word: str, side_view: str = "image") -> str | None:
    """يمين/شمال من كلام المتكلم → جانب في صورة الكاميرا (right/left)"""
    w = _strip(word)
    base = None
    perspective = side_view
    if w in MINE:
        base = "right" if w.startswith("يمين") else "left"
        perspective = "user"          # «يميني» = يمين المتكلم مش يمين الكادر
    elif w in RIGHT:
        base = "right"
    elif w in LEFT:
        base = "left"
    if base is None:
        return None
    if perspective == "user":
        return "left" if base == "right" else "right"
    return base


def _clean_name(words: list[str], known: list[str] | None = None) -> str | None:
    """ياخد حتى كلمتين كاسم (بالكتابة الأصلية)، ويرفض الكلام العادي. لو قريب من اسم مسجّل → الكتابة المحفوظة"""
    words = list(words)
    while words and _norm(words[0]) in RELATIONS:
        words.pop(0)
    if not words or len(words) > 2:
        return None
    norms = [_norm(w) for w in words]
    if any(n in STOP for n in norms):
        return None
    if any(len(n) < 2 or n.isdigit() for n in norms):
        return None
    joined = " ".join(norms)
    if known:
        for k in known:
            if _norm(k) == joined or (len(norms) == 1 and _norm(k) == norms[0]):
                return k
    return " ".join(words)


def parse(text: str, known: list[str] | None = None, owner: str | None = None,
          side_view: str = "image") -> Command:
    """يرجّع الأمر المفهوم من الجملة (kind='none' لو مش أمر)"""
    pairs = tokens(text)
    if not pairs:
        return Command("none", rest=text or "")
    amount = 0.0
    for w, _ in pairs:
        if w in AMOUNT:
            amount = max(amount, AMOUNT[w])
    amount = amount or 1.0
    body = [(w, o) for w, o in pairs if w not in AMOUNT]
    bn = [w[1:] if len(w) > 3 and w.startswith("و") and w[1:] in {"اللي", "اللى", "علي", "على", "اليمين", "الشمال"} else w
          for w, _ in body]     # واللي → اللي
    bo = [o for _, o in body]
    t = " ".join(bn)
    owner_n = _norm(owner) if owner else None

    # --- «دور عليا»: لفّ 360° لحد ما يلاقي وجه ---
    if t in SPIN_WORDS:
        return Command("spin", rest=text)
    # --- «ارجع لمكانك»: رجوع لآخر مسار دوران معروف ---
    if t in GO_BACK_WORDS:
        return Command("go_back", rest=text)
    # --- «اعرف حدودك»: معايرة حدود المحرك ---
    if t in CALIB_WORDS:
        return Command("calibrate", rest=text)

    # --- «وراك» / «قدامك»: لفّة 180° (قبل قاعدة «قدام» = النص) ---
    if len(bn) <= 3:
        core = [w for w in bn if not _is_verb(w, LOOK_VERBS) and not _is_verb(w, {"دور", "استدير"})]
        if len(core) == 1 and core[0] in TURN_180_WORDS:
            return Command("turn180", direction="RIGHT", amount=amount, rest=text)

    # --- التعريف بالنفس: «دا انا» / «انا محمود» / «اسمي محمود» ---
    i = 0
    self_first = False
    if len(bn) >= 2 and bn[0] in MARKERS and bn[1] == "انا":
        self_first, i = True, 2
    elif len(bn) >= 2 and bn[0] in {"انا", "اسمي", "اسمى"} and owner_n and owner_n in bn[1:3]:
        self_first, i = True, 2
    rn, ro = bn[i:], bo[i:]

    # --- «اللي على اليمين دا وحيد» / «اللي على الشمال اسمه كريم» / «بص على اللي على اليمين» ---
    li = next((j for j, w in enumerate(bn) if w in {"اللي", "اللى", "الذي", "الذى"}), None)
    if li is not None and li + 2 < len(bn) and bn[li + 1] in PREPS and _side(bn[li + 2], side_view):
        side = _side(bn[li + 2], side_view)
        tail_o = [o for w, o in zip(bn[li + 3:], bo[li + 3:]) if w not in MARKERS]
        name = _clean_name(tail_o, known) if tail_o else None
        if name and not (owner_n and _norm(name) == owner_n):
            return Command("intro_side", side=side, name=name, self_first=self_first, rest=text)
        return Command("look_side", side=side, self_first=self_first, rest=text)
    if self_first:
        return Command("self", rest=text)

    # --- «دا وحيد» / «ده اسمه وحيد» / «اسمه وحيد» / «اسمي أحمد» ---
    if rn and (rn[0] in MARKERS or rn[0] in {"اسمي", "اسمى"}):
        rest = [(w, o) for w, o in zip(rn[1:], ro[1:]) if w not in MARKERS]
        side = next((_side(w, side_view) for w, _ in rest if _side(w, side_view)), None)
        rest_o = [o for w, o in rest if not _side(w, side_view)]
        name = _clean_name(rest_o, known) if rest_o else None
        if name and not (owner_n and _norm(name) == owner_n):
            return Command("intro", side=side, name=name, rest=text)
        if side:
            return Command("look_side", side=side, rest=text)

    # --- نداء الصاحب: «عايز محمود» / «محمود فين» / «قول لمحمود» ---
    if owner_n and any(owner_n in w for w in bn) and CALL_OWNER.search(t):
        return Command("call_owner", rest=text)

    # --- تعرف تعمل إيه ---
    if HELP_ASK.search(t):
        return Command("help", rest=text)

    # --- بصلي / تعالى هنا ---
    if t in {"بصلي", "بصلى", "بص ليا", "بص لي", "بص لى", "بص عليا", "بص هنا", "شوفلي", "شوف ليا", "تعالى",
             "تعالي", "تعالى هنا", "تعالي هنا", "ارجعلي", "ارجع ليا", "ارجع هنا", "بص على",
             "شوف هنا", "ابصلي", "ابص ليا"}:
        return Command("look_at_me", rest=text)

    # --- رجوع للحوار السابق: «ارجع» / «كمل معاه» / «كمل مع الضيف» ---
    bare = {"ارجع", "رجع", "كمل", "كمول", "ارجع ليه", "ارجع له", "كمل معاه", "كمل مع الضيف", "ارجع للضيف",
            "رجع للضيف", "رجع له", "كمل معاهو", "كملو معاه", "ارجع كلام", "ارجع للحديث", "كمل الكلام",
            "كممل الكلام", "ارجع للراجل", "ارجع للولد", "ارجع للبنت", "كمل معاه كلام", "ارجع بقى"}
    if t in bare:
        return Command("talk_prev", rest=text)

    # --- بص على وحيد / كلم وحيد / ارجع كلم وحيد / انا عايز اكلم وحيد ---
    if known:
        names_n = {_norm(k): k for k in known}
        hit_i = next((j for j, w in enumerate(bn) if w in names_n), None)
        if hit_i is not None:
            before = bn[:hit_i]
            verb = next((w for w in before if _is_verb(w, LOOK_VERBS | TALK_VERBS)), None)
            if verb and not any(w in NEG for w in before):
                return Command("talk_to" if _is_verb(verb, TALK_VERBS) else "look_at", name=names_n[bn[hit_i]], rest=text)

    # --- بص يمين / بص شمال / بص فوق / بص تحت / ارجع في النص ---
    verb_i = next((j for j, w in enumerate(bn) if w in LOOK_VERBS), None)
    dirs = [(j, _dir(w)) for j, w in enumerate(bn) if _dir(w)]
    if dirs and (verb_i is not None and verb_i < dirs[0][0] or len(bn) <= 2):
        return Command("look", direction=dirs[0][1], amount=amount, rest=text)
    centered = [_strip(w) in CENTER_WORDS for w in bn]
    if verb_i is not None and any(centered[verb_i + 1:]):
        return Command("center", rest=text)
    if verb_i is None and len(bn) <= 3 and any(centered) and not dirs:
        return Command("center", rest=text)
    if rn and rn[0] in {"ارجع", "رجع", "تعالى", "تعالي"} and any(centered):
        return Command("center", rest=text)
    return Command("none", rest=text or "")


HELP_TEXT = ("أنا بفهم: بص يمين، بص شمال، بص فوق، بص تحت، وراك، قدامك، دور عليا (لف 360 لحد ما ألاقيك)، "
             "ارجع في النص، بصلي، بص على اسم، كلم اسم، "
             "دا فلان أو اللي على اليمين دا فلان عشان أسجله وأكلمه، ولو الضيف قال عايز محمود برجعلك.")


# ===========================================================================
#  التنفيذ: بيشتغل جوه خيط الحوار (المايك والصوت ملكه)
# ===========================================================================
@dataclass
class Result:
    handled: bool = False
    kind: str = ""


class Director:
    """بيفهم أوامر التوجيه وينفّذها فورًا: حركة الكاميرا، تركيز على شخص، تسجيل بالصوت، نقل الطلب للصاحب."""

    def __init__(self, robot, talker, log=print):
        self.robot = robot
        self.talker = talker
        self.log = log
        self.owner = C.OWNER_NAME
        self.last = ""
        self.last_said = ""

    # ---- أدوات ----
    def known(self) -> list[str]:
        eng = getattr(self.robot, "engine", None)
        return list(eng.gallery) if eng is not None else []

    def parse(self, text: str) -> Command:
        return parse(text, known=self.known(), owner=self.owner, side_view=C.SIDE_VIEW)

    def _say(self, text: str):
        self.last_said = text
        self.talker._speak(text)

    def _close_name(self, name: str) -> str | None:
        """لو الاسم الجديد قريب جدًا من اسم مسجّل → رجّع المسجّل (Whisper بيغلط في الحروف)"""
        import difflib
        m = difflib.get_close_matches(_norm(name), [_norm(k) for k in self.known()], n=1, cutoff=0.85)
        if m:
            return next(k for k in self.known() if _norm(k) == m[0])
        return None

    # ---- الواجهة ----
    def handle(self, text: str) -> Result:
        cmd = self.parse(text)
        if cmd.kind == "none":
            return Result(False, "none")
        if cmd.kind == "call_owner" and self.talker.partner_name == self.owner:
            return Result(False, "none")          # الصاحب نفسه بيتكلم عن نفسه
        if cmd.kind in ("intro", "intro_side") and cmd.name:
            fixed = self._close_name(cmd.name)
            if fixed and fixed != cmd.name:
                cmd.name = fixed
        self.last = f"{cmd.kind} {cmd.direction or cmd.side or ''} {cmd.name or ''}".strip()
        self.robot.say(f"🎯 أمر: {self.last}")
        try:
            getattr(self, "_" + cmd.kind)(cmd)
        except Exception as e:  # noqa: BLE001
            self.robot.say(f"⚠️ الأمر فشل ({e.__class__.__name__}: {e})")
        return Result(True, cmd.kind)

    # ---- الحركة ----
    def _look(self, cmd: Command):
        base = C.LOOK_STEP if cmd.direction in ("RIGHT", "LEFT") else C.LOOK_TILT
        ok, _ = self.robot.look(cmd.direction, base * cmd.amount, hold=C.LOOK_HOLD)
        self._say("تمام" if ok else "مش قادر أحرك الكاميرا")

    def _turn180(self, cmd: Command):
        # لفّة كاملة — لازم نتجاوز حدّ «أقصى مدة حركة» المخصّص للتتبع العادي
        duration = C.TURN_180_S * cmd.amount
        ok, _ = self.robot.look(cmd.direction, duration, hold=C.LOOK_HOLD, max_seconds=duration)
        self._say("لفّيت 180" if ok else "مش قادر ألفّ الكاميرا")

    def _spin(self, cmd: Command):
        found, _, face = self.robot.search_360()
        if not found:
            self._say("لفّيت دورة كاملة ومفيش حد قدّام")
            return
        name = (face or {}).get("name") or ""
        self._say(f"لاقيتك{' يا ' + name if name else ''}")

    def _go_back(self, cmd: Command):
        ok = self.robot.return_to_saved()
        self._say("رجعت لآخر مكان" if ok else "مش قادر أرجع أكتر — الكاميرا وصلت للحد")

    def _calibrate(self, cmd: Command):
        d = self.robot.calibrate_ptz()
        if d.get("ok"):
            self._say(f"عرفت حدود الكاميرا: من {d['pan_min']:.1f} لـ {d['pan_max']:.1f} ثانية")
        else:
            self._say("ماقدرتش أجرب الحدود دلوقتي")

    def _center(self, cmd: Command):
        if self.robot.faces_now():
            self.robot.focus(None, None, release=True)     # فيه وجه → التتبع يلمّه للنص
            self._say("رجعت في النص")
        else:
            ok = self.robot.center()
            self._say("رجعت في النص" if ok else "مش قادر")

    # ---- التركيز ----
    def _look_at_me(self, cmd: Command):
        t = self.robot.track_by_name(self.owner)
        if t is None:
            self._say(f"مش شايفك في الكادر يا {self.owner}")
            return
        self.robot.focus(self.owner, t.id, release=True)
        self._say("أمرك")

    def _look_at(self, cmd: Command):
        t = self.robot.track_by_name(cmd.name)
        if t is None:
            self._say(f"{cmd.name} مش في الكادر")
            return
        self.robot.focus(cmd.name, t.id, release=True)
        self._say("تمام")

    def _look_side(self, cmd: Command):
        if cmd.self_first:
            self._mark_self(silent=True)
        t = self._side_track(cmd.side)
        if t is None:
            self._say("مش شايف حد على الجنب ده")
            return
        self.robot.focus(t.name, t.id, release=True)
        self._say("تمام")

    def _talk_to(self, cmd: Command):
        t = self.robot.track_by_name(cmd.name)
        if t is None:
            self._say(f"{cmd.name} مش شايفه في الكادر")
            return
        self.robot.focus(cmd.name, t.id, release=True)
        if self.talker.partner_name == cmd.name:
            self._say("أمرك")
            return
        prev = self.talker.partner_name
        self.talker.switch_partner(cmd.name, t.id, new=False,
                                   situation=f"كنت بتكلم {prev} ورجعت تكلم {cmd.name} تاني. "
                                             "قول له إنك رجعتله بجملة قصيرة واسأله يكمّل.")
        self._say(f"رجعتلك يا {cmd.name}")

    def _talk_prev(self, cmd: Command):
        prev = self.talker.prev_partner
        if not prev or prev[0] in ("", "الضيف", self.talker.partner_name):
            self._say("مش فاكر مين كنت بكلمه")
            return
        name, tid = prev
        t = self.robot.track_by_name(name) or (self.robot.track(tid) if tid else None)
        if t is None:
            self._say(f"{name} مش في الكادر")
            return
        self.robot.focus(name, t.id, release=True)
        self.talker.switch_partner(name, t.id, new=False,
                                   situation=f"رجعت تكلم {name} تاني. قول له إنك رجعتله بجملة قصيرة واسأله يكمّل.")
        self._say(f"رجعتلك يا {name}")

    # ---- التعريف والتسجيل ----
    def _self(self, cmd: Command):
        t = self.robot.track_by_name(self.owner) or self._speaker_track(exclude_owner=True)
        if t is None:
            self._say(f"مش شايفك في الكادر يا {self.owner}")
            return
        known_before = t.name == self.owner
        saved = self._mark_self(silent=True)
        self.robot.focus(self.owner, t.id, release=True)
        if self.talker.partner_name != self.owner:
            self.talker.rename_partner(self.owner, t.id)     # نفس الحوار، بس بقينا عارفين مين
        if saved:
            self._say(f"اتسجلت عندي يا {self.owner}")
        elif known_before:
            self._say("عارفك")
        else:
            self._say(f"أهلاً يا {self.owner}")

    def _mark_self(self, silent: bool = False) -> int:
        """الوش الأقرب للمتكلم = الصاحب. لو مش متعرف عليه بالاسم → سجّله بسرعة باسمه."""
        t = self.robot.track_by_name(self.owner) or self._speaker_track(exclude_owner=True)
        if t is None or t.name == self.owner:
            return 0
        if t.name and t.name != self.owner:
            return 0                              # متعرف باسم تاني → مش هو
        saved = self.robot.register_track(self.owner, t.id)
        if saved and not silent:
            self.robot.say(f"🙋 {self.owner}: اتعرف عليك كصاحب المعمل ({saved} بصمة)")
        return saved

    def _intro(self, cmd: Command):
        t = self._side_track(cmd.side) if cmd.side else (
            self.robot.focused_track() or self._speaker_track(exclude_owner=True))
        if t is None:
            self._say("مش شايف الوجه اللي بتقول عليه")
            return
        self._introduce(cmd.name, t)

    def _intro_side(self, cmd: Command):
        if cmd.self_first:
            self._mark_self(silent=True)
        t = self._side_track(cmd.side)
        if t is None:
            self._say("مش شايف حد على الجنب ده")
            return
        self._introduce(cmd.name, t)

    def _introduce(self, name: str, t):
        known = self.known()
        if t.name and t.name != name and t.name in known:
            self._say(f"ده {t.name}، مش {name}")
            return
        if name not in known:
            ok, name = self._confirm(name)
            if not ok:
                return
            saved = self.robot.register_track(name, t.id)
            if not saved:
                self._say("مقدرتش أسجله، خليه يبص للكاميرا وجرب تاني")
                return
            new = True
        else:
            saved = self.robot.register_track(name, t.id) if t.name != name else 0
            new = False
        self.robot.say(f"🙋 {name}: " + (f"اتسجل ({saved} بصمة)" if saved else "معروف"))
        self.robot.focus(name, t.id, release=True)
        greeted = self.robot.greet(name)
        self.talker.switch_partner(name, t.id, new=new,
                                   situation=f"الشخص اللي قدامك في الكادر اسمه {name}، وصاحب المعمل {self.owner} "
                                             "عرّفك عليه دلوقتي. سلّم عليه بالاسم وافتح الكلام معاه بجملة قصيرة.")
        if greeted:
            self.talker._wait_greeting()
        else:
            self._say(f"أهلاً بيك يا {name}")

    def _confirm(self, name: str) -> tuple[bool, str]:
        """«أسجله باسم X؟» → نعم/سكوت = نفّذ، لأ = ألغِ، اسم جديد = صحّح"""
        self._say(f"أسجله باسم {name}؟")
        text = self.talker._listen(3.0)
        if not text:
            return True, name
        t = " ".join(w for w, _ in tokens(text))
        if any(t == n or t.startswith(n + " ") for n in NO):
            self._say("ماشي، مش هسجله")
            return False, name
        if any(t == y or t.startswith(y + " ") for y in YES):
            return True, name
        fixed = clean_name(text) if re.search(r"اسم|اسمو|اسمه|اسمها", t) else None
        if fixed and _norm(fixed) != _norm(name):
            self._say(f"ماشي، {fixed}")
            return True, fixed
        return True, name

    # ---- النداء على الصاحب ----
    def _call_owner(self, cmd: Command):
        guest = self.talker.partner_name
        o = self.robot.track_by_name(self.owner)
        if o is None:
            self._say(f"{self.owner} مش شايفه في الكادر دلوقتي، قوله لما ييجي")
            return
        g = self.robot.track_by_name(guest) if guest != "الضيف" else None
        if g is None and self.talker.partner_track is not None:
            g = self.robot.track(self.talker.partner_track)
        self.robot.focus(self.owner, o.id, release=True)
        self._say(f"يا {self.owner}، {guest} عايزك")
        reply = self.talker._listen(7.0)
        if g is not None:
            self.robot.focus(guest, g.id, release=True)
        if reply:
            self._say(f"يا {guest}، {self.owner} بيقول: {reply}")
            self.talker.history += [{"role": "user", "content": f"(طلبت {self.owner}: {cmd.rest})"},
                                    {"role": "assistant", "content": f"({self.owner} رد): {reply}"}]
        else:
            self._say(f"{self.owner} ماردش عليا، قوله بنفسك")

    def _help(self, cmd: Command):
        self._say(HELP_TEXT)

    # ---- اختيار الوجوه ----
    def _speaker_track(self, exclude_owner=False):
        """الوش الأقرب لمركز الكادر (والأكبر لو قريبين) = اللي بيتكلم غالبًا"""
        faces = self.robot.faces_now()
        if exclude_owner:
            faces = [f for f in faces if f["name"] != self.owner]
        if not faces:
            return None
        best = min(faces, key=lambda f: abs(f["cx"] - 0.5) + 0.6 * (1.0 - min(1.0, f["area"] * 6)))
        return self.robot.track(best["id"])

    def _side_track(self, side: str):
        """الشخص اللي على جنب معيّن من الكادر (غير الصاحب). لو مفيش على الجنب ده → الأبعد عن النص"""
        faces = self.robot.faces_now()
        others = [f for f in faces if f["name"] != self.owner]
        pool = others or faces
        if not pool:
            return None
        on = [f for f in pool if (f["cx"] > 0.5) == (side == "right")]
        if on:
            pick = (max if side == "right" else min)(on, key=lambda f: f["cx"])
        else:
            pick = max(pool, key=lambda f: abs(f["cx"] - 0.5))
        return self.robot.track(pick["id"])


if __name__ == "__main__":
    for q in sys.argv[1:]:
        print(f"{q!r:40} → {parse(q, known=['محمود', 'وحيد'], owner='محمود')}")
