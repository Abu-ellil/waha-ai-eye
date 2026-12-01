"""واجهة النماذج المستخدمة في فهم الملفات.

الرد الملتزم بالمصدر بيتولد من نفس مزوّد المحادثة المضبوط في .env (محلي أولًا،
وسحابي كـ fallback)، وقراءة الصور من مزوّد الرؤية. مفيش أي مفتاح بيتعرض في API.
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import threading
from pathlib import Path

import requests

from . import config as C
from . import verify

_NOT_CHAT = re.compile(r"embed|whisper|asr|nomic|rerank|tts|image-gen|qwenimage|draft", re.I)
_VISION_HINTS = ("gemma4v", "gemma4e", "vision", "-vl", "minicpm", "llava", "pixtral", "gemma3", "qwen2.5-vl")
_vision_lock = threading.Lock()
_vision_cache: str | None = None


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name, "") or default).strip()


def _local_base() -> str:
    return _env("LMSTUDIO_BASE_URL", "http://127.0.0.1:1234/v1").rstrip("/")


def _vision_base() -> str:
    base = _env("VISION_BASE_URL", "") or _local_base()
    return base.rstrip("/")


def _headers(key: str = "") -> dict[str, str]:
    return {"Authorization": "Bearer " + key} if key else {}


def _model_ids(base: str, key: str = "", timeout: float = 5.0) -> list[str]:
    try:
        r = requests.get(base + "/models", headers=_headers(key), timeout=timeout)
        r.raise_for_status()
        return [str(m.get("id", "")) for m in (r.json().get("data") or []) if m.get("id")]
    except Exception:  # noqa: BLE001
        return []


def _lms_json(args: list[str], timeout: int = 15):
    cli = _env("WAHA_LMS_CLI", str(Path.home() / ".lmstudio" / "bin" / "lms.exe"))
    if not Path(cli).is_file():
        return None
    try:
        r = __import__("subprocess").run([cli, *args], capture_output=True, text=True,
                                         timeout=timeout, encoding="utf-8", errors="replace")
        return json.loads(r.stdout or "[]")
    except Exception:  # noqa: BLE001
        return None


def _loaded_ids() -> list[str]:
    data = _lms_json(["ps", "--json"]) or []
    out = []
    for m in data:
        if not isinstance(m, dict):
            continue
        mid = str(m.get("identifier") or m.get("modelKey") or "")
        if mid and not _NOT_CHAT.search(mid):
            out.append((int(m.get("lastUsedTime") or 0), mid))
    return [mid for _, mid in sorted(out, reverse=True)]


def _text_model(ids: list[str]) -> str:
    if C.MODEL:
        return C.MODEL
    want = _env("LOCAL_MODEL")
    chat = [i for i in ids if not _NOT_CHAT.search(i)]
    if not chat:
        raise RuntimeError("مفيش موديل دردشة متاح في المزوّد المحلي.")
    if want:
        return want if want in ids else want
    loaded = [i for i in _loaded_ids() if i in chat]
    return loaded[0] if loaded else chat[0]


def _cloud() -> dict[str, str]:
    from backend.settings_api import cloud_config  # استيراد متأخر عشان مفيش دورة استيراد

    return cloud_config()


def _read_sse(r, on_sentence) -> str:
    """بثّ OpenAI-compatible: كل جملة تكتمل بتتندى لـ on_sentence فورًا. يرجّع النص كله."""
    full: list[str] = []
    rest = ""
    for line in r.iter_lines(decode_unicode=True):
        line = (line or "").strip()
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload == "[DONE]":
            break
        try:
            item = json.loads(payload)
        except ValueError:
            continue
        if isinstance(item, dict) and "error" in item:
            err = item["error"]
            msg = err.get("message", "") if isinstance(err, dict) else str(err)
            raise RuntimeError(f"LM Studio: {str(msg)[:200]}")
        choices = item.get("choices") or []
        if not choices:
            continue
        ch = choices[0]
        delta = (ch.get("delta") or {}).get("content") or ch.get("text") or ""
        if isinstance(delta, list):
            delta = "\n".join(x.get("text", "") for x in delta if isinstance(x, dict))
        if not delta:
            continue
        full.append(delta)
        rest += delta
        done, rest = verify.split_stream(rest)
        for s in done:
            on_sentence(s)
    if rest.strip():
        on_sentence(rest.strip())
    return "".join(full)


def _emit(text: str, on_sentence) -> None:
    """مزوّد مش بيدعم البثّ: قسّم النص الكامل جمل ونادِ on_sentence لكل واحدة."""
    done, rest = verify.split_stream(text or "")
    for s in done:
        on_sentence(s)
    if rest.strip():
        on_sentence(rest.strip())


def _chat_completions(base: str, key: str, model: str, messages: list[dict],
                      max_tokens: int, temperature: float, on_sentence=None) -> str:
    body = {"model": model, "messages": messages, "temperature": temperature,
            "max_tokens": max_tokens, "reasoning_effort": "none"}
    stream = on_sentence is not None
    if stream:
        body["stream"] = True

    def _send(b: dict):
        return requests.post(base + "/chat/completions", headers=_headers(key), json=b,
                             timeout=C.LLM_TIMEOUT, stream=stream)

    r = _send(body)
    if r.status_code == 400 and "reasoning_effort" in body:
        r.close()
        body.pop("reasoning_effort")
        r = _send(body)
    r.raise_for_status()
    if stream:
        try:
            with r:
                return _read_sse(r, on_sentence)
        except requests.exceptions.ChunkedEncodingError as exc:
            # قطع في آخر البثّ: اللي اتقال اتقال، والباقي نص نصه
            partial = "".join(getattr(on_sentence, "said", []) or [])
            if partial:
                return partial
            raise RuntimeError(f"انقطع البثّ من المزوّد: {exc}") from exc
    try:
        data = r.json()
    finally:
        r.close()
    choice = (data.get("choices") or [{}])[0]
    content = (choice.get("message") or {}).get("content", "")
    if isinstance(content, list):
        content = "\n".join(x.get("text", "") for x in content if isinstance(x, dict))
    return str(content or "").strip()


def _local_chat(messages: list[dict], max_tokens: int, on_sentence=None) -> tuple[str, str]:
    provider = _env("LOCAL_PROVIDER", "lmstudio").lower()
    if provider == "ollama":
        base = _env("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
        model = C.MODEL or _env("LOCAL_MODEL") or "llama3"
        r = requests.post(base + "/api/chat", json={"model": model, "stream": False,
                                                    "messages": messages, "options": {"temperature": 0}},
                          timeout=C.LLM_TIMEOUT)
        r.raise_for_status()
        text = str((r.json().get("message") or {}).get("content", "")).strip()
        if on_sentence:
            _emit(text, on_sentence)
        return text, f"ollama:{model}"
    if provider == "llamacpp":
        base = _env("LLAMACPP_BASE_URL", "http://127.0.0.1:8080/v1").rstrip("/")
        key = _env("LLAMACPP_API_KEY")
        model = C.MODEL or Path(_env("LLAMACPP_MODEL", "local-model")).stem or "local-model"
        return _chat_completions(base, key, model, messages, max_tokens, 0.0, on_sentence), f"llamacpp:{model}"
    base = _local_base()
    key = _env("LOCAL_API_KEY")
    if C.MODEL:
        # المستخدم اختار الموديل بنفسه (DOCS_MODEL) — من غير اكتشاف ولا اختيار بالنيابة
        return _chat_completions(base, key, C.MODEL, messages, max_tokens, 0.0, on_sentence), f"local:{C.MODEL}"
    ids = _model_ids(base, key)
    model = _text_model(ids)
    return _chat_completions(base, key, model, messages, max_tokens, 0.0, on_sentence), f"local:{model}"


def _cloud_chat(messages: list[dict], max_tokens: int, on_sentence=None) -> tuple[str, str]:
    cfg = _cloud()
    if not cfg["key"] or not cfg["base"]:
        raise RuntimeError("مزوّد سحابي غير مضبوط (المفتاح أو العنوان ناقص).")
    model = C.MODEL or cfg["model"]
    return (_chat_completions(cfg["base"], cfg["key"], model, messages, max_tokens, 0.0, on_sentence),
            f"{cfg['provider']}:{model}")


def text_chat(messages: list[dict], max_tokens: int = 900, on_sentence=None) -> tuple[str, str]:
    """رد نصي من المزوّد المضبوط. on_sentence(sentence) اختيارية: بتنادى بكل جملة أول ما تكتمل."""
    provider = C.PROVIDER
    errors: list[str] = []
    if provider in ("auto", "local", "hybrid"):
        try:
            return _local_chat(messages, max_tokens, on_sentence)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{type(exc).__name__}: {exc}")
            if provider == "local":
                raise
            if on_sentence and getattr(on_sentence, "said", None):
                # بثّ محلي بدأ وكمل جزء منه — مفيش إعادة سحابية بعد ما الكلام اتقال
                raise
    if provider in ("auto", "hybrid", "cloud"):
        try:
            return _cloud_chat(messages, max_tokens, on_sentence)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{type(exc).__name__}: {exc}")
    raise RuntimeError("; ".join(errors) or "مزوّد الذكاء الاصطناعي غير متاح.")


_JSON_ONLY = {"role": "system", "content": "الرد JSON صالح فقط بلا أي نص خارجه وبلا ترقيم markdown."}


def _parse_json(raw: str) -> dict | None:
    m = re.search(r"\{[\s\S]*\}", raw or "")
    if not m:
        return None
    txt = m.group(0)
    for candidate in (txt, re.sub(r",\s*([}\]])", r"\1", txt)):
        try:
            data = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    return None


def chat_json(messages: list[dict], max_tokens: int = 320) -> dict | None:
    """رد منظّم {..} من المزوّد (سؤال امتحان / تصحيح). None لو الرد مش JSON."""
    msgs = list(messages)
    if not msgs or msgs[0].get("role") != "system":
        msgs.insert(0, dict(_JSON_ONLY))
    raw, _ = text_chat(msgs, max_tokens=max_tokens)
    return _parse_json(raw)


def classify(prompt: str) -> bool | None:
    """سؤال بنعم/لا للمزوّد (تحسم جملة غامضة). None لو المزوّد فشل أو رد بغير شكل."""
    try:
        raw, _ = text_chat([{"role": "system", "content": "جاوب بكلمة واحدة فقط: نعم أو لا."},
                            {"role": "user", "content": prompt}], max_tokens=4)
    except Exception:  # noqa: BLE001
        return None
    r = (raw or "").strip()
    if re.search(r"نعم|^yes|\by\b", r, re.I):
        return True
    if re.search(r"\bلا\b|^no\b|\bn\b", r, re.I):
        return False
    return None


def _probe_vision(base: str, key: str, model: str) -> bool:
    """صورة حمراء صغيرة + سؤال عن اللون: الموديل اللي ما بيشوفش صور مبيجاوبش «أحمر»."""
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (32, 32), (220, 30, 30)).save(buf, format="PNG")
    url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    body = {"model": model, "temperature": 0, "max_tokens": 12,
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": "What color is the solid square? Answer with one word."},
                {"type": "image_url", "image_url": {"url": url}},
            ]}]}
    try:
        r = requests.post(base + "/chat/completions", headers=_headers(key), json=body, timeout=20)
        if not r.ok:
            return False
        content = (r.json().get("choices") or [{}])[0].get("message", {}).get("content", "")
        return bool(re.search(r"red|أحمر|احمر", str(content), re.I))
    except Exception:  # noqa: BLE001
        return False


def vision_model() -> str:
    global _vision_cache
    if C.VISION_MODEL:
        return C.VISION_MODEL
    if _vision_cache:
        return _vision_cache
    with _vision_lock:
        if _vision_cache:
            return _vision_cache
        if _env("VISION_PROVIDER", "lmstudio").lower() == "cloud":
            cfg = _cloud()
            _vision_cache = C.VISION_MODEL or cfg["model"]
            return _vision_cache
        base, key = _vision_base(), _env("VISION_API_KEY")
        ids = _model_ids(base, key)
        hints = [i for i in ids if any(h in i.lower() for h in _VISION_HINTS)]
        others = [i for i in ids if not _NOT_CHAT.search(i) and "embedding" not in i.lower()]
        for cand in list(dict.fromkeys(hints + others))[:6]:
            if _probe_vision(base, key, cand):
                _vision_cache = cand
                return cand
    raise RuntimeError("مفيش موديل رؤية شغال. اضبط VISION_MODEL أو DOCS_VISION_MODEL في .env.")


def vision_read(image_bytes: bytes, prompt: str) -> str:
    if _env("VISION_PROVIDER", "lmstudio").lower() == "cloud":
        cfg = _cloud()
        if not cfg["key"] or not cfg["base"]:
            raise RuntimeError("مزوّد الرؤية السحابي غير مضبوط.")
        base, key, model = cfg["base"], cfg["key"], C.VISION_MODEL or cfg["model"]
    else:
        base, key, model = _vision_base(), _env("VISION_API_KEY"), vision_model()
    url = "data:image/jpeg;base64," + base64.b64encode(image_bytes).decode("ascii")
    body = {"model": model, "temperature": 0, "max_tokens": 1600,
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": url}},
            ]}]}
    r = requests.post(base + "/chat/completions", headers=_headers(key), json=body,
                      timeout=C.VISION_TIMEOUT)
    r.raise_for_status()
    content = (r.json().get("choices") or [{}])[0].get("message", {}).get("content", "")
    if isinstance(content, list):
        content = "\n".join(x.get("text", "") for x in content if isinstance(x, dict))
    return str(content or "").strip()


def chat_models() -> list[str]:
    """موديلات الدردشة المتاحة محليًا (بعد استبعاد embed/asr/tts/صور) — لقائمة الاختيار في الواجهة."""
    ids = _model_ids(_local_base(), _env("LOCAL_API_KEY"))
    return [i for i in ids if not _NOT_CHAT.search(i)]


def status() -> dict:
    local_ids = _model_ids(_local_base(), _env("LOCAL_API_KEY"))
    try:
        auto_text = C.MODEL or (_text_model(local_ids) if local_ids else "")
    except RuntimeError:
        auto_text = ""
    out = {"provider": C.PROVIDER, "local_reachable": bool(local_ids),
           "text_model": auto_text, "model_locked": bool(C.MODEL),
           "models": [i for i in local_ids if not _NOT_CHAT.search(i)],
           "vision_model": C.VISION_MODEL or _vision_cache or "",
           "vision_ready": False}
    try:
        out["vision_model"] = vision_model()
        out["vision_ready"] = True
    except Exception:  # noqa: BLE001
        pass
    return out
