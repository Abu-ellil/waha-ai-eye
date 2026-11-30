"""حالة دوران الكاميرا: آخر مسار + حدود المحرك المكتشفة بالتجربة.
==============================================================
الـ ACK من HCNetSDK معناه «الأمر اتبلغ» مش «المحرك تحرّك»، فبنجرب الدوران
يمين وشمال ونقارن الصورة عشان نعرف الحد الفعلي، ونحفظ النتيجة في ملف.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from . import config as C

PATH = C.ROBOT_DATA / "ptz_state.json"


def _empty() -> dict:
    return {"pan_s": 0.0, "last_direction": "RIGHT", "blocked": [],
            "pan_min": None, "pan_max": None, "calibrated": False,
            "updated_at": ""}


def load() -> dict:
    try:
        d = json.loads(PATH.read_text(encoding="utf-8"))
        out = _empty()
        out.update({
            "pan_s": float(d.get("pan_s", 0.0)),
            "last_direction": str(d.get("last_direction", "RIGHT")),
            "blocked": [x for x in d.get("blocked", []) if x in ("LEFT", "RIGHT", "UP", "DOWN")],
            "updated_at": d.get("updated_at", ""),
        })
        for k in ("pan_min", "pan_max"):
            v = d.get(k)
            out[k] = float(v) if v is not None else None
        out["calibrated"] = bool(out["pan_min"] is not None and out["pan_max"] is not None)
        return out
    except Exception:  # noqa: BLE001 — ملف مفقود أو تالف = نبدأ من الصفر
        return _empty()


def save(pan_s: float, last_direction: str, blocked, pan_min=None, pan_max=None) -> None:
    data = {
        "pan_s": round(float(pan_s), 3),
        "last_direction": last_direction,
        "blocked": sorted(set(blocked)),
        "pan_min": round(float(pan_min), 3) if pan_min is not None else None,
        "pan_max": round(float(pan_max), 3) if pan_max is not None else None,
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    tmp = PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, PATH)
