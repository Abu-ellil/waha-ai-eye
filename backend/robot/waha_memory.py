"""
ذاكرة «معرفية» للروبوت — مش سجل محادثة
========================================
بتحفظ حاجة واحدة من 3 أنواع بس:
  facts   = معلومات عن الشخص (اسمه، بيحب إيه، وظيفته...)
  topics  = مواضيع اتكلمنا عليها (عناوين قصيرة، مش جمل حرفية)
  images  = وصف مختصر لصور/حاجات اتعرفنا عليها بالكاميرا

الكلام العابر (أهلاً، إزيك، تمام...) ما يتحفظش. الاستخراج بيحصل مرة واحدة في نهاية
الحوار عبر الموديل نفسه، وبعدين بندمج النتيجة هنا مع dedupe وحدود عدد.

الملف: chat_memory.json — atomic write عشان ما يتلفش لو البرنامج قفل فجأة.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

DB = Path(__file__).resolve().parent / "chat_memory.json"
MAX_FACTS = 40
MAX_TOPICS = 60
MAX_IMAGES = 30
_LOCK = threading.RLock()
_KEYS = ("facts", "topics", "images")


def _key(name: str) -> str:
    return (name or "الضيف").strip() or "الضيف"


def _load() -> dict:
    try:
        if DB.exists():
            data = json.loads(DB.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("people"), dict):
                return data
    except Exception:  # noqa: BLE001
        pass
    return {"people": {}}


def _save(data: dict):
    tmp = DB.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, DB)


def _clean(items, limit: int) -> list[str]:
    out = []
    for raw in items or []:
        s = " ".join(str(raw).split())[:220]
        if s and s not in out:
            out.append(s)
    return out[-limit:]


def person(name: str) -> dict:
    with _LOCK:
        p = _load()["people"].setdefault(_key(name), {k: [] for k in _KEYS})
        return {k: _clean(p.get(k), 100) for k in _KEYS}


def merge(name: str, data: dict) -> bool:
    """يدمج facts/topics/images ويشيل القديم المطابق. يرجّع True لو حصل تغيير."""
    if not isinstance(data, dict):
        return False
    key = _key(name)
    with _LOCK:
        db = _load()
        p = db["people"].setdefault(key, {k: [] for k in _KEYS})
        changed = False
        for k in _KEYS:
            old = _clean(p.get(k), 100)
            new = _clean(data.get(k), 100)
            merged = _clean(old + new, {"facts": MAX_FACTS, "topics": MAX_TOPICS, "images": MAX_IMAGES}[k])
            if merged != old:
                p[k] = merged
                changed = True
        # ترحيل: أي سجل قديم فيه turns اتشال من غير ما نحتفظ بالكلام الخفيف
        if "turns" in p:
            p.pop("turns", None)
            changed = True
        if changed:
            _save(db)
        return changed


def add_fact(name: str, text: str) -> bool:
    return merge(name, {"facts": [text]}) if text and text.strip() else False


def add_image(name: str, description: str) -> bool:
    if not description or not description.strip():
        return False
    return merge(name, {"images": [description.strip()[:220]]})


def context(name: str, max_chars: int = 1200) -> str:
    """نص قصير يتحقن في الـ system prompt — معلومات بس، مش transcript."""
    p = person(name)
    labels = {"facts": "معلومات عن الشخص", "topics": "مواضيع اتكلمنا فيها", "images": "صور/حاجات اتعرفنا عليها"}
    parts = []
    for k in _KEYS:
        if p.get(k):
            parts.append(f"{labels[k]}: " + "؛ ".join(p[k]))
    text = "\n".join(parts)
    return text[:max_chars]


def forget(name: str):
    with _LOCK:
        db = _load()
        db["people"].pop(_key(name), None)
        _save(db)


def stats(name: str) -> str:
    p = person(name)
    return " | ".join(f"{k}: {len(p.get(k, []))}" for k in _KEYS)


if __name__ == "__main__":
    import sys
    who = " ".join(sys.argv[2:]) or "محمود"
    if len(sys.argv) > 1 and sys.argv[1] == "clear":
        forget(who)
        print(f"✅ مسحت ذاكرة {who}")
    else:
        print(stats(who))
        print(context(who) or "مافيش ذاكرة محفوظة")
