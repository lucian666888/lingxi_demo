from __future__ import annotations

import json
import os
import threading
from pathlib import Path

_STORE_LOCK = threading.Lock()
_RUNTIME_PATH = Path(__file__).resolve().parent.parent / "data" / "runtime_deepseek.json"


def _default_path() -> Path:
    return _RUNTIME_PATH


def load_runtime_file() -> dict[str, str]:
    p = _default_path()
    if not p.is_file():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {}
        return {str(k): str(v) for k, v in raw.items() if isinstance(v, str)}
    except (json.JSONDecodeError, OSError):
        return {}


def save_runtime_file(data: dict[str, str]) -> None:
    p = _default_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    with _STORE_LOCK:
        tmp.write_text(payload, encoding="utf-8")
        tmp.replace(p)


def mask_key_hint(key: str) -> str | None:
    k = (key or "").strip()
    if not k:
        return None
    if len(k) <= 8:
        return "********"
    return "…" + k[-4:]


def get_api_key() -> tuple[str, str]:
    """返回 (key, source)，source 为 env | runtime | none。"""
    env_k = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if env_k:
        return env_k, "env"
    with _STORE_LOCK:
        rt = load_runtime_file()
    k = rt.get("deepseek_api_key", "").strip()
    if k:
        return k, "runtime"
    return "", "none"


def get_api_base() -> tuple[str, str]:
    env_b = os.environ.get("DEEPSEEK_API_BASE", "").strip()
    if env_b:
        return env_b.rstrip("/"), "env"
    with _STORE_LOCK:
        rt = load_runtime_file()
    b = rt.get("deepseek_api_base", "").strip()
    if b:
        return b.rstrip("/"), "runtime"
    return "https://api.deepseek.com", "default"


def get_model() -> tuple[str, str]:
    env_m = os.environ.get("DEEPSEEK_MODEL", "").strip()
    if env_m:
        return env_m, "env"
    with _STORE_LOCK:
        rt = load_runtime_file()
    m = rt.get("deepseek_model", "").strip()
    if m:
        return m, "runtime"
    return "deepseek-chat", "default"


def public_settings_view() -> dict:
    """GET /api/settings/deepseek：不含完整密钥。"""
    key, key_src = get_api_key()
    base, _bs = get_api_base()
    model, _ms = get_model()
    rt = load_runtime_file()
    stored_base = rt.get("deepseek_api_base", "").strip()
    stored_model = rt.get("deepseek_model", "").strip()
    return {
        "configured": bool(key),
        "key_source": key_src,
        "key_hint": mask_key_hint(key),
        "stored_api_base": stored_base or "https://api.deepseek.com",
        "stored_model": stored_model or "deepseek-chat",
        "effective_api_base": base,
        "effective_model": model,
        "env_overrides": {
            "key": bool(os.environ.get("DEEPSEEK_API_KEY", "").strip()),
            "base": bool(os.environ.get("DEEPSEEK_API_BASE", "").strip()),
            "model": bool(os.environ.get("DEEPSEEK_MODEL", "").strip()),
        },
    }


def update_runtime_settings(
    *,
    api_key: str | None = None,
    clear_api_key: bool = False,
    api_base: str | None = None,
    model: str | None = None,
) -> dict[str, str]:
    """更新本地文件中的配置；未传入的字段保持不变。api_key=None 表示不改。"""
    with _STORE_LOCK:
        cur = load_runtime_file()
    if clear_api_key:
        cur.pop("deepseek_api_key", None)
    elif api_key is not None:
        k = api_key.strip()
        if k:
            cur["deepseek_api_key"] = k
    if api_base is not None:
        b = api_base.strip()
        if b:
            cur["deepseek_api_base"] = b.rstrip("/")
        else:
            cur.pop("deepseek_api_base", None)
    if model is not None:
        m = model.strip()
        if m:
            cur["deepseek_model"] = m
        else:
            cur.pop("deepseek_model", None)
    save_runtime_file(cur)
    return cur
