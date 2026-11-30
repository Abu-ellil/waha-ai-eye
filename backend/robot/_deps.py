"""يضيف مجلد الوحدة إلى sys.path عشان الوحدات المنقولة تستورد بعضها بنفس أسمائها الأصلية."""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load_deps():
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))


load_deps()
