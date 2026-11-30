"""يولّد الملف الواحد «WAHA AI EYE.bat» = سطر .bat + scripts/launch.py (بايثون بيتخطى السطر الأول بـ -x).

شغّله بعد أي تعديل في scripts/launch.py:   .venv\\Scripts\\python.exe scripts\\make_single.py
بينتج نفس الملف في موضعين: سطح المكتب (الدبل-كليك) ومجلد المشروع.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "scripts" / "launch.py"
VENV_PY = ROOT / ".venv" / "Scripts" / "python.exe"
NAME = "WAHA AI EYE.bat"


def build() -> str:
    if not VENV_PY.exists():
        sys.exit(f".venv مش موجود: {VENV_PY}")
    # سطر واحد: UTF-8 + مجلد المشروع + Python بتاع .venv، و-‎-x يخلّي بايثون يتخطى السطر ده نفسه
    line1 = (
        f'@echo off & chcp 65001 >nul & set "PYTHONUTF8=1" & set "WAHA_ROOT={ROOT}"'
        f' & cd /d "{ROOT}" & "{VENV_PY}" -x "%~f0" %* & if errorlevel 1 pause & goto :eof'
    )
    body = SRC.read_text(encoding="utf-8").replace("\r\n", "\n")
    return (line1 + "\n" + body).replace("\n", "\r\n")


def desktop_dir() -> Path:
    import ctypes
    buf = ctypes.create_unicode_buffer(260)
    ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buf)  # CSIDL_DESKTOP
    return Path(buf.value)


def main() -> int:
    content = build().encode("utf-8")
    targets = [desktop_dir() / NAME, ROOT / NAME]
    for t in targets:
        t.write_bytes(content)
        print(f"كتب {t}  ({len(content):,} بايت)")
    print("خلص — دبل-كليك على الملف اللي على سطح المكتب.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
