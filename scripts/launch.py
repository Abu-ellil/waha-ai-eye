"""WAHA AI EYE — المشغّل الشامل (مصدر الملف الواحد اللي على سطح المكتب).

دبل-كليك على «WAHA AI EYE.bat» (اللي على سطح المكتب — نسخة مدموجة من الملف ده + سطر .bat) بيعمل:
  1) يفحص .venv ومتطلبات الروبوت، ويلاقي node.exe (مفيش Node نظامي على الجهاز — بنستخدم نسخة Hermes المدمجة)
  2) يقفل أي نسخة قديمة من WAHA (Core / Vite / Electron) من غير ما يلمس أي خدمة تانية
  3) يفتح نافذة «WAHA Core (Backend)» بالـ Python بتاع .venv
  4) يفتح الواجهة فورًا (Vite + Electron) — من غير ما يستنى الكاميرا والروبوت
  5) يشغّل بث الكاميرا ثم الروبوت (YuNet + SFace + PTZ + الحوار) والواجهة بتتلون لوحدها
  6) في النهاية: Enter يقفل النافذة، أو اكتب stop + Enter عشان توقف كل حاجة

ليه Python ومش .bat؟ لأن backend/app.py بيبلع خطأ استيراد الروبوت بصمت (app.py:66-77):
لو الـ Core اشتغل بـ Python من غير numpy/cv2/faster_whisper بيفضل شغال لكن /api/robot/* بترجع 404.
المشغّل بيضمن إن الـ Core دايمًا بيطلع من .venv وبيتأكد إن الروبوت اتسجّل فعلًا.

أوضاع التشغيل:
  (من غير أعلام)                   تشغيل كل حاجة
  --stop                           إيقاف كل حاجة
  --no-robot                       Core + كاميرا + واجهة من غير الروبوت
  --core                           (داخلي) تشغيل Core جوه نافذته — ما تناديش ده بنفسك

إعادة توليد الملف الواحد بعد أي تعديل هنا:  python scripts/make_single.py
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

# WAHA_ROOT بيتحط من سطر الـ .bat في النسخة المدموجة (اللي ممكن تعيش على سطح المكتب)
ROOT = Path(os.environ["WAHA_ROOT"]) if os.environ.get("WAHA_ROOT") else Path(__file__).resolve().parent.parent
SELF = Path(__file__).resolve()
SELF_IS_BAT = SELF.suffix.lower() == ".bat"   # النسخة المدموجة: بايثون محتاج -x عشان يتخطى سطر الـ .bat
VENV_PY = ROOT / ".venv" / "Scripts" / "python.exe"
LOG = ROOT / "data" / "launcher.log"
APP_NAME = "WAHA AI EYE"
DEFAULT_PORT = 8765
VITE_PORT = 5173


def read_env_file() -> dict:
    """قراءة .env المشروع (KEY=VALUE) من غير dotenv — عشان WAHA_PORT / WAHA_BIND_IP من صفحة الإعدادات."""
    env: dict[str, str] = {}
    try:
        for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
            m = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$", line)
            if not m:
                continue
            v = m.group(2)
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            env[m.group(1)] = v
    except Exception:
        pass
    return env


def _int(value, default: int) -> int:
    try:
        return int(str(value).strip())
    except Exception:
        return default


_ENV = read_env_file()
DEFAULT_PORT = _int(_ENV.get("WAHA_PORT"), DEFAULT_PORT)
BIND_IP = (_ENV.get("WAHA_BIND_IP") or "127.0.0.1").strip()
CREATE_NEW_CONSOLE = 0x00000010   # نافذة كونسول جديدة (للـ Core والواجهة)
CREATE_NO_WINDOW = 0x08000000    # من غير وميض نوافذ (للأوامر المساعدة)
CREATE_BREAKAWAY_FROM_JOB = 0x01000000  # يخرج من Job بتاع الطرفية/الـ IDE اللي شغّل المشغّل


def spawn_new_console(cmd: list[str], cwd: Path, env: dict | None = None) -> None:
    """نافذة كونسول جديدة مستقلة: لو المشغّل اتنادى من طرفية/IDE بيستخدم Job Object،
    قفل الطرفية ما يقتلش الـ Core والواجهة معاه. لو الـ Job مش بيسمح بالخروج نرجع للوضع العادي."""
    for flags in (CREATE_NEW_CONSOLE | CREATE_BREAKAWAY_FROM_JOB, CREATE_NEW_CONSOLE):
        try:
            subprocess.Popen(cmd, cwd=str(cwd), env=env, creationflags=flags)
            return
        except PermissionError:
            continue
    raise RuntimeError("تعذر فتح نافذة كونسول جديدة")


# الحد الأدنى اللي الروبوت محتاجه عشان app.py يسجّل راوتر /api/robot
ROBOT_DEPS = [
    ("numpy", "numpy"),
    ("cv2 (YuNet/SFace)", "cv2"),
    ("arabic_reshaper", "arabic_reshaper"),
    ("bidi", "bidi"),
    ("faster_whisper", "faster_whisper"),
    ("sounddevice", "sounddevice"),
]


# ---------------------------------------------------------------- console
def console_utf8() -> None:
    """خلّي نافذة cmd تفهم العربي (UTF-8) — من غير كده الكلام بيطلع رموز."""
    try:
        k = ctypes.windll.kernel32
        k.SetConsoleOutputCP(65001)
        k.SetConsoleCP(65001)
    except Exception:
        pass
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def set_title(text: str) -> None:
    try:
        ctypes.windll.kernel32.SetConsoleTitleW(text)
    except Exception:
        pass


def say(msg: str = "") -> None:
    print(msg, flush=True)
    try:  # لوج دائم — لو المستخدم قال «مش شغال» نقدر نشوف اللي حصل
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")
    except Exception:
        pass


def ok(msg: str) -> None:
    say(f"   [OK]   {msg}")


def warn(msg: str) -> None:
    say(f"   [ !! ] {msg}")


def bad(msg: str) -> None:
    say(f"   [XX]   {msg}")


def step(n: int, title: str) -> None:
    say()
    say(f" {n}) {title}")
    say(" " + "-" * 60)


def ask(prompt: str) -> str:
    say()
    try:
        return input(f" {prompt} ").strip().lower()
    except (EOFError, OSError):
        return ""


# ---------------------------------------------------------------- http
def http(method: str, url: str, body: dict | None = None, timeout: float = 5.0):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def try_http(method: str, url: str, **kw):
    try:
        return http(method, url, **kw)
    except (urllib.error.URLError, urllib.error.HTTPError, ConnectionError, OSError, ValueError) as exc:
        return {"_error": str(getattr(exc, "reason", exc))[:160]}


# ---------------------------------------------------------------- processes
def listener_pid(port: int) -> int | None:
    """PID بتاع العملية اللي سامعة على البورت ده (أو None)."""
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True,
                             creationflags=CREATE_NO_WINDOW).stdout
    except Exception:
        return None
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0].upper() == "TCP" and parts[3].upper() == "LISTENING" \
                and parts[1].endswith(f":{port}"):
            return int(parts[4])
    return None


def kill_tree(pid: int) -> None:
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                   creationflags=CREATE_NO_WINDOW)


def is_waha_core(port: int) -> bool:
    r = try_http("GET", f"http://127.0.0.1:{port}/api/health", timeout=2)
    return r.get("app") == APP_NAME and r.get("status") == "ok"


def kill_project_desktop() -> int:
    """اقتل Vite/Electron (node/electron) بتاع المشروع ده بس — بمطابقة مسار المشروع في CommandLine.
    مش بنلمس cmd.exe: ده ممكن يكون نافذة المشغّل نفسه (لو اتقفلت، المشغّل يموت معاه)."""
    ps = (
        "$n=0; Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -and "
        f"$_.CommandLine -like '*{ROOT}*' -and ($_.Name -in @('node.exe','electron.exe')) -and "
        f"$_.ProcessId -ne {os.getpid()} -and $_.ParentProcessId -ne {os.getpid()} "
        " } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; $n++ }; $n"
    )
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True,
                             text=True, timeout=30, creationflags=CREATE_NO_WINDOW).stdout.strip()
        return int(out.splitlines()[-1]) if out else 0
    except Exception:
        return 0


def wait_until(fn, timeout: float, interval: float = 1.0):
    """يرجع أول نتيجة truthy من fn أو None لو الوقت خلص."""
    deadline = time.time() + timeout
    while True:
        try:
            value = fn()
        except Exception:
            value = None
        if value:
            return value
        if time.time() >= deadline:
            return None
        time.sleep(interval)


def find_node() -> Path | None:
    """مجلد node.exe/npm.cmd: من PATH أولًا، وبعدين نسخة Node المدمجة مع Hermes.
    (على الجهاز ده مفيش Node نظامي — C:\\Program Files\\nodejs مش موجود — فدبل-كليك من Explorer
    كان بيفشل بـ «npm is not recognized» والواجهة مبتفتحش.)"""
    for name in ("node", "npm"):
        hit = shutil.which(name)
        if hit:
            return Path(hit).parent
    local = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
    best: tuple[tuple[int, ...], Path] | None = None
    for d in local.glob("hermes/tools/node-*"):
        if not (d / "node.exe").exists():
            continue
        nums = tuple(int(x) for x in re.findall(r"\d+", d.name)[:3])
        if best is None or nums > best[0]:
            best = (nums, d)
    return best[1] if best else None


# ---------------------------------------------------------------- core mode
def run_core(port: int) -> int:
    """نافذة الـ Backend: نفس app اللي بيشغّلها uvicorn، لكن بـ Python الصح."""
    console_utf8()
    set_title(f"WAHA Core (Backend) - port {port}")
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    print(f"WAHA Core — http://127.0.0.1:{port}", flush=True)
    print("اقفل النافذة دي عشان توقّف الخدمة. اللوج بتاع الروبوت هيظهر هنا تحت.", flush=True)
    print("-" * 64, flush=True)
    import uvicorn
    from backend.app import app  # noqa: E402  (محتاج ROOT في sys.path)

    code = 0
    try:
        uvicorn.run(app, host=BIND_IP, port=port, log_level="info")
    except KeyboardInterrupt:
        pass
    except Exception as exc:  # خلّي النافذة مفتوحة عشان الخطأ يبان
        print()
        print(f"WAHA Core وقع بخطأ: {exc}", flush=True)
        code = 1
        ask("اضغط Enter عشان تقفل النافذة دي ...")
    return code


# ---------------------------------------------------------------- checks
def check_venv() -> bool:
    if VENV_PY.exists():
        return True
    bad(f".venv مش موجود في {ROOT}")
    say("       شغّل مرة واحدة من مجلد المشروع:")
    say("         py -3.11 -m venv .venv")
    say("         .venv\\Scripts\\pip install -r backend\\requirements.txt -r backend\\requirements-robot.txt")
    return False


def check_robot_deps() -> bool:
    """بتتحقق من نفس الـ interpreter اللي هيشغّل الـ Core (لازم يكون .venv)."""
    code = "import importlib\n" + "\n".join(
        f"try:\n    importlib.import_module({mod!r})\nexcept Exception:\n    print({label!r})"
        for label, mod in ROBOT_DEPS)
    out = subprocess.run([str(VENV_PY), "-c", code], capture_output=True, text=True,
                         cwd=str(ROOT), creationflags=CREATE_NO_WINDOW).stdout
    missing = [line.strip() for line in out.splitlines() if line.strip()]
    if missing:
        bad("ناقص متطلبات الروبوت في .venv: " + "، ".join(missing))
        say("       .venv\\Scripts\\pip install -r backend\\requirements-robot.txt")
        return False
    return True


# ---------------------------------------------------------------- actions
def pick_port(preferred: int) -> tuple[int, str]:
    """يرجع بورت الـ Core: يقتل WAHA القديم، ويهرب لبورت تانية لو خدمة غريبة شاغلاها."""
    pid = listener_pid(preferred)
    if pid is None:
        return preferred, ""
    if is_waha_core(preferred):
        kill_tree(pid)
        wait_until(lambda: listener_pid(preferred) is None, 10)
        return preferred, f"لقيت WAHA Core قديم على {preferred} — اتقفل عشان يبدأ بنسخة نظيفة."
    warn(f"البورت {preferred} مشغول بخدمة تانية (مش WAHA) — هشغّل Core على {preferred + 1}.")
    return pick_port(preferred + 1)


def start_core(port: int) -> bool:
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "WAHA_ROOT": str(ROOT)}
    cmd = [str(VENV_PY)] + (["-x"] if SELF_IS_BAT else []) + [str(SELF), "--core", "--port", str(port)]
    spawn_new_console(cmd, ROOT, env)
    ok(f"نافذة «WAHA Core (Backend)» فتحت على http://127.0.0.1:{port}")
    say("       مستني الخدمة ترد ...")
    if not wait_until(lambda: is_waha_core(port) or None, 60, 1.0):
        bad("الـ Core ماردش خلال 60 ثانية — بص على نافذة «WAHA Core» هتلاقي الخطأ هناك.")
        return False
    ok("الـ Core شغال وراجع /api/health")
    return True


def start_desktop(port: int, node_dir: Path | None) -> bool:
    """افتح الواجهة فورًا. PATH بيتحط فيه مجلد node قبل ما ننادي npm."""
    if node_dir is None:
        bad("مفيش node.exe لا في PATH ولا في نسخة Hermes المدمجة (%LOCALAPPDATA%\\hermes\\tools\\node-*)")
        say("       ثبّت Node.js LTS من nodejs.org أو شغّل Hermes مرة عشان تتنزل نسخة Node بتاعته.")
        return False
    if listener_pid(VITE_PORT) is not None:
        warn(f"البورت {VITE_PORT} مشغول بخدمة تانية — الواجهة ممكن متفتحش صح. اقفل اللي شاغله وحاول تاني.")
    env = {**os.environ, "PYTHONUTF8": "1", "PATH": f"{node_dir};{os.environ.get('PATH', '')}"}
    if port != 8765:
        env["VITE_API_BASE"] = f"http://127.0.0.1:{port}"
    spawn_new_console(["cmd", "/k", f"title {APP_NAME} - Desktop && npm run dev"], ROOT, env)
    ok(f"نافذة «{APP_NAME} - Desktop» فتحت (Vite + Electron) — node: {node_dir}")
    say("       مستني Vite ...")
    if wait_until(lambda: listener_pid(VITE_PORT) or None, 90, 1.0):
        ok(f"الواجهة ارفعت على http://127.0.0.1:{VITE_PORT} — نافذة Electron هتظهر حالًا")
        return True
    bad("Vite ماردش خلال 90 ثانية — بص على نافذة الـ Desktop.")
    return False


def start_camera(port: int, wait_ui_first: bool = True) -> bool:
    base = f"http://127.0.0.1:{port}"
    # الواجهة بتنادي start-configured لوحدها أول ما تفتح — نستناها شوية عشان منزاحمش على بعض
    if wait_ui_first and wait_until(lambda: http("GET", f"{base}/api/camera/status").get("has_frame") or None, 25, 1.0):
        ok("الكاميرا اشتغلت من الواجهة — إطار وصل فعلاً (البث شغال)")
        return True
    if not http("GET", f"{base}/api/camera/status").get("running"):
        r = {}
        for attempt in range(1, 4):  # كاميرات EZVIZ كتير بترفض أول RTSP بعد خمول — نجرب 3 مرات
            r = try_http("POST", f"{base}/api/camera/start-configured", timeout=40)
            if "_error" not in r and r.get("ok"):
                break
            say(f"       محاولة {attempt}/3 فشلت: {r.get('message') or r.get('_error')}")
            time.sleep(3)
        if "_error" in r or not r.get("ok"):
            bad("الكاميرا مااتصلتش بعد 3 محاولات.")
            say("       اتأكد إن الكاميرا شغالة على الشبكة (ping EZVIZ_IP) وإن EZVIZ_IP / EZVIZ_CODE صح في .env")
            say("       لما الكاميرا ترجع: دوس «تشغيل البث» في الواجهة أو شغّل الملف تاني.")
            return False
        ok(r.get("message", "بث الكاميرا اشتغل"))
    if wait_until(lambda: http("GET", f"{base}/api/camera/status").get("has_frame") or None, 20, 0.5):
        ok("إطار من الكاميرا وصل فعلاً (البث شغال)")
        return True
    warn("البث فتح لكن لسه مفيش إطار — ممكن تكون الكاميرا بعيدة/بطيئة.")
    return False


def start_robot(port: int) -> bool:
    base = f"http://127.0.0.1:{port}"
    if not try_http("GET", f"{base}/api/config").get("robot_enabled"):
        bad("الـ Core شغال من غير وحدة الروبوت (robot_enabled=false) — بص على نافذة «WAHA Core»")
        say("       السبب غالبًا: متطلبات numpy/cv2/faster_whisper ناقصة في .venv (شوف الخطوة 1).")
        return False
    r = try_http("POST", f"{base}/api/robot/start", body={}, timeout=30)
    if "_error" in r:
        bad(f"الروبوت مش عايز يبدأ: {r['_error']}")
        return False
    say("       مستني موديلات الوجوه (YuNet + SFace) تحمّل ...")
    st = wait_until(lambda: (lambda s: s if s.get("engine_ready") else None)(
        try_http("GET", f"{base}/api/robot/status")), 90, 1.5)
    if not st:
        st = try_http("GET", f"{base}/api/robot/status")
        bad(f"الروبوت مش جاهز بعد 90 ثانية. error: {st.get('error') or '—'}")
        for line in st.get("logs", [])[-5:]:
            say(f"         | {line}")
        return False
    gallery = try_http("GET", f"{base}/api/robot/config").get("known_faces") or []
    seen = "، ".join(st.get("names") or [])
    ok(f"الروبوت شغال — الوجوه المسجلة ({len(gallery)}): {'، '.join(gallery) or 'مفيش'}"
       + (f" | شايف دلوقتي: {seen}" if seen else "")
       + f" | PTZ: {'نعم' if st.get('ptz') else 'لأ'} | الحوار: {'نعم' if st.get('talker') else 'لسه بيحمّل'}")
    if st.get("error"):
        warn(f"تنبيه من الروبوت: {st['error']}")
    for line in st.get("logs", [])[-3:]:
        say(f"         | {line}")
    return True


LLAMACPP_CANDIDATES = [r"D:\llama-prism-b12232-vulkan", r"D:\llama.cpp", r"D:\llama-stuff\llama-vulkan", r"D:\llama-stuff\llama-cuda"]


def start_llamacpp(port: int) -> bool:
    """تشغيل llama-server لو LLAMACPP_AUTOSTART=true وLLAMACPP_MODEL محدد — عبر الـ Core (نفس منطق صفحة الإعدادات)."""
    model = _ENV.get("LLAMACPP_MODEL", "").strip()
    if not model:
        warn("LLAMACPP_AUTOSTART=true بس LLAMACPP_MODEL فاضي — اتخطى")
        return False
    binp = _ENV.get("LLAMACPP_BIN", "").strip()
    if not (Path(binp).exists() if binp else any((Path(c) / "llama-server.exe").exists() for c in LLAMACPP_CANDIDATES)
            or list(Path(os.environ.get("LOCALAPPDATA", "")).glob("hermes/tools/llamacpp-*/llama-server.exe"))):
        bad("llama-server.exe مش موجود — حط LLAMACPP_BIN في .env أو نزّل llama.cpp (winget install ggml.llamacpp)")
        return False
    say("       مستني llama-server يحمّل الموديل (ممكن ياخد دقيقة+) ...")
    r = try_http("POST", f"http://127.0.0.1:{port}/api/models/server", body={"provider": "llamacpp", "action": "start"}, timeout=330)
    if r.get("_error") or not r.get("ok"):
        bad(f"llama.cpp مش عايز يبدأ: {r.get('_error') or r.get('message')}")
        return False
    ok(f"llama.cpp شغال — {r.get('message')}")
    return True


def stop_all(port: int) -> int:
    say()
    say(f" إيقاف {APP_NAME}")
    say(" " + "-" * 60)
    pid = listener_pid(port)
    if pid is not None and is_waha_core(port):
        try_http("POST", f"http://127.0.0.1:{port}/api/robot/stop", timeout=15)
        try_http("POST", f"http://127.0.0.1:{port}/api/camera/stop", timeout=15)
        # llama-server اللي احنا شغلّناه بس (بيتفحص اسم العملية في الـ Core) — مبيلمسش أي حاجة تانية
        if try_http("POST", f"http://127.0.0.1:{port}/api/models/server", body={"provider": "llamacpp", "action": "stop"}, timeout=20).get("stopped"):
            ok("llama.cpp اتوقف")
        kill_tree(pid)
        ok(f"WAHA Core (بورت {port}) اتوقف")
    else:
        say("   --    مفيش WAHA Core شغال")
    n = kill_project_desktop()
    ok(f"اتقفلت {n} عملية Vite/Electron بتاعة المشروع") if n else say("   --    مفيش واجهة شغالة")
    return 0


# ---------------------------------------------------------------- main
def main() -> int:
    console_utf8()
    set_title(f"{APP_NAME} - Launcher")
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--core", action="store_true", help="(داخلي) شغّل Core جوه النافذة دي")
    ap.add_argument("--stop", action="store_true", help="إيقاف كل حاجة")
    ap.add_argument("--no-robot", action="store_true", help="من غير الروبوت")
    ap.add_argument("--no-desktop", action="store_true", help="من غير الواجهة")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = ap.parse_args()

    if args.core:
        return run_core(args.port)
    if args.stop:
        stop_all(args.port)
        ask("اضغط Enter عشان تقفل النافذة دي ...")
        return 0

    say("=" * 64)
    say(f"   {APP_NAME} — المشغّل")
    say(f"   {ROOT}")
    say("=" * 64)

    step(1, "فحص البيئة (.venv + متطلبات الروبوت + node)")
    if not check_venv():
        ask("اضغط Enter عشان تقفل النافذة دي ...")
        return 1
    ok(f"Python: {VENV_PY}")
    robot_ok = check_robot_deps()
    if robot_ok:
        ok("كل متطلبات الروبوت موجودة (numpy، cv2، faster_whisper، sounddevice ...)")
    if args.no_robot:
        robot_ok = False
    node_dir = None if args.no_desktop else find_node()
    if not args.no_desktop:
        if node_dir:
            ok(f"node.exe: {node_dir}")
        else:
            bad("مفيش node.exe — الواجهة مش هتفتح من غيره (شوف الخطوة 4)")

    step(2, "تنظيف أي نسخة قديمة")
    n = kill_project_desktop()
    say(f"   --    {n} عملية Vite/Electron قديمة اتقفلت" if n else "   --    مفيش واجهة قديمة")
    port, note = pick_port(args.port)
    if note:
        say(f"   --    {note}")
    ok(f"هستخدم بورت {port} للـ Core")

    step(3, "تشغيل WAHA Core (النافذة اللي بعنوان «WAHA Core»)")
    if not start_core(port):
        ask("اضغط Enter عشان تقفل النافذة دي ...")
        return 1

    desktop_ok = None
    if not args.no_desktop:
        step(4, "فتح الواجهة فورًا (Electron)")
        desktop_ok = start_desktop(port, node_dir)

    step(5, "تشغيل بث الكاميرا (EZVIZ من .env)")
    cam_ok = start_camera(port, wait_ui_first=desktop_ok is True)

    robot_started = False
    step(6, "تشغيل الروبوت")
    if robot_ok:
        robot_started = start_robot(port)
    else:
        warn("اتتخطى (--no-robot أو المتطلبات ناقصة)")

    llama_ok = None
    if _ENV.get("LLAMACPP_AUTOSTART", "false").strip().lower() == "true":
        step(7, "تشغيل llama.cpp (LLAMACPP_AUTOSTART من .env)")
        llama_ok = start_llamacpp(port)

    say()
    say("=" * 64)
    mark = lambda v: "[OK]" if v else "[XX]"
    say(f"   {mark(True)} Core      http://127.0.0.1:{port}")
    if desktop_ok is not None:
        say(f"   {mark(desktop_ok)} الواجهة   {'مفتوحة' if desktop_ok else 'مش مفتوحة'}")
    say(f"   {mark(cam_ok)} الكاميرا   {'شغالة' if cam_ok else 'مش متصلة'}")
    say(f"   {mark(robot_started)} الروبوت    {'شغال' if robot_started else 'مش شغال'}")
    if llama_ok is not None:
        say(f"   {mark(llama_ok)} llama.cpp  {'شغال' if llama_ok else 'مش شغال'}")
    say("-" * 64)
    say("   اقفل النافذة دي براحتك — الخدمة شغالة في نافذة «WAHA Core».")
    say("   عشان توقف كل حاجة:        اكتب stop واضغط Enter    (أو اقفل نافذة WAHA Core)")
    say("=" * 64)
    if ask("Enter = قفل النافذة فقط   |   stop = إيقاف كل حاجة   →") == "stop":
        stop_all(port)
        ask("اضغط Enter عشان تقفل النافذة دي ...")
    return 0 if cam_ok else 2


if __name__ == "__main__":
    sys.exit(main())
