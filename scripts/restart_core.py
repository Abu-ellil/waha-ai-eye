"""مساعد إعادة تشغيل الـ Core — بيتشغّل منفصل (بدون نافذة) من POST /api/system/restart-core.

المهمة: يستنى الـ Core القديم يقفل → يفتح نافذة «WAHA Core» جديدة → يستنى /api/health →
يشغّل الكاميرا والروبوت لو كانوا شغالين قبل إعادة التشغيل. اللوج بيروح في data/launcher.log."""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOG = ROOT / "data" / "launcher.log"
LAUNCH = ROOT / "scripts" / "launch.py"
VENV_PY = ROOT / ".venv" / "Scripts" / "python.exe"
CREATE_NEW_CONSOLE = 0x00000010
CREATE_BREAKAWAY_FROM_JOB = 0x01000000


def log(msg: str) -> None:
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write(f"[restart_core {time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except Exception:
        pass


def alive(port: int) -> bool:
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2)
        return True
    except Exception:
        return False


def post(port: int, path: str, timeout: float = 90) -> bool:
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method="POST", data=b"{}", headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=timeout)
        return True
    except Exception as e:  # noqa: BLE001
        log(f"{path} فشل: {e}")
        return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--robot", action="store_true")
    ap.add_argument("--camera", action="store_true")
    a = ap.parse_args()
    log(f"بدأ (port={a.port}, robot={a.robot}, camera={a.camera})")

    # 1) نستنى الـ Core القديم يقفل (بيقفل خلال ثانية من الطلب)
    t0 = time.time()
    while alive(a.port) and time.time() - t0 < 20:
        time.sleep(0.5)
    time.sleep(0.8)

    # 2) نافذة Core جديدة — نفس اللي بيعملها المشغّل
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "WAHA_ROOT": str(ROOT)}
    py = VENV_PY if VENV_PY.exists() else Path(sys.executable)
    for flags in (CREATE_NEW_CONSOLE | CREATE_BREAKAWAY_FROM_JOB, CREATE_NEW_CONSOLE):
        try:
            subprocess.Popen([str(py), "-X", "utf8", str(LAUNCH), "--core", "--port", str(a.port)], cwd=str(ROOT), env=env, creationflags=flags)
            break
        except PermissionError:
            continue
    log("نافذة Core جديدة اتفتحت — مستني /api/health")

    # 3) الصحة
    t0 = time.time()
    while not alive(a.port) and time.time() - t0 < 90:
        time.sleep(1.0)
    if not alive(a.port):
        log("Core ماردش خلال 90 ثانية — بص على نافذة «WAHA Core»")
        return 1
    log("Core رد — صحّي")
    time.sleep(1.0)

    # 4) نرجّع الكاميرا والروبوت لو كانوا شغالين
    if a.camera:
        post(a.port, "/api/camera/start-configured", timeout=90)
    if a.robot:
        post(a.port, "/api/robot/start", timeout=120)
    log("خلص")
    return 0


if __name__ == "__main__":
    sys.exit(main())
