from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

_STORE_LOCK = threading.Lock()
_RUNTIME_PATH = Path(__file__).resolve().parent.parent / "data" / "runtime_deepseek.json"

_LLM_PROFILES = ("clue_flow", "dialogue", "article_gen")
# 默认：temperature +「单次回复正文」希望覆盖的**最大汉字数**（不含你界面里写的换算说明）
_LLM_DEFAULTS: dict[str, dict[str, float | int]] = {
    "clue_flow": {"temperature": 0.5, "max_output_hanzi": 7000},
    "dialogue": {"temperature": 0.9, "max_output_hanzi": 750},
    "article_gen": {"temperature": 0.8, "max_output_hanzi": 9500},
}

# 汉字数 → API max_tokens：completion 里中文约 1.5～2 token/字，取 1.72；另加 headroom 覆盖标点/JSON
_COMPLETION_TOKENS_PER_HANZI = 1.72
_TOKEN_HEADROOM = 384
_MAX_GUARD_CHARS = 12000


def hanzi_output_cap_to_max_tokens(hanzi: int) -> int:
    """将「希望模型最多写出多少汉字」换算为 chat/completions 的 max_tokens。"""
    try:
        h = int(hanzi)
    except (TypeError, ValueError):
        h = 0
    if h <= 0:
        return 32
    raw = int(h * _COMPLETION_TOKENS_PER_HANZI + _TOKEN_HEADROOM)
    return max(32, min(131_072, raw))


def _default_path() -> Path:
    return _RUNTIME_PATH


def load_runtime_file() -> dict[str, Any]:
    p = _default_path()
    if not p.is_file():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {}
        return dict(raw)
    except (json.JSONDecodeError, OSError):
        return {}


def save_runtime_file(data: dict[str, Any]) -> None:
    p = _default_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    payload = json.dumps(data, ensure_ascii=False, indent=2, default=str)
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
    k = str(rt.get("deepseek_api_key", "") or "").strip()
    if k:
        return k, "runtime"
    return "", "none"


def get_api_base() -> tuple[str, str]:
    env_b = os.environ.get("DEEPSEEK_API_BASE", "").strip()
    if env_b:
        return env_b.rstrip("/"), "env"
    with _STORE_LOCK:
        rt = load_runtime_file()
    b = str(rt.get("deepseek_api_base", "") or "").strip()
    if b:
        return b.rstrip("/"), "runtime"
    return "https://api.deepseek.com", "default"


def get_model() -> tuple[str, str]:
    env_m = os.environ.get("DEEPSEEK_MODEL", "").strip()
    if env_m:
        return env_m, "env"
    with _STORE_LOCK:
        rt = load_runtime_file()
    m = str(rt.get("deepseek_model", "") or "").strip()
    if m:
        return m, "runtime"
    return "deepseek-chat", "default"


def _float_rt(rt: dict[str, Any], key: str, default: float) -> float:
    v = rt.get(key)
    if v is None or v == "":
        return default
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _int_rt(rt: dict[str, Any], key: str, default: int) -> int:
    v = rt.get(key)
    if v is None or v == "":
        return default
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


def _max_output_hanzi_from_runtime(rt: dict[str, Any], profile: str, default_hanzi: int) -> int:
    """读 max_output_hanzi；若无则尝试从旧版 llm_*_max_tokens 反推。"""
    key_h = f"llm_{profile}_max_output_hanzi"
    key_old = f"llm_{profile}_max_tokens"
    h = _int_rt(rt, key_h, -1)
    if h >= 32:
        return max(32, min(200_000, h))
    old_t = _int_rt(rt, key_old, 0)
    if old_t >= 32:
        approx = int(max(0, old_t - _TOKEN_HEADROOM) / _COMPLETION_TOKENS_PER_HANZI)
        return max(32, min(200_000, approx if approx > 0 else default_hanzi))
    return max(32, min(200_000, default_hanzi))


def get_llm_preset(profile: str) -> dict[str, float | int]:
    """temperature + max_output_hanzi（及换算后的 max_tokens 供展示）。"""
    if profile not in _LLM_PROFILES:
        profile = "dialogue"
    d = _LLM_DEFAULTS[profile]
    default_h = int(d["max_output_hanzi"])
    with _STORE_LOCK:
        rt = load_runtime_file()
    tk = f"llm_{profile}_temperature"
    t = _float_rt(rt, tk, float(d["temperature"]))
    h = _max_output_hanzi_from_runtime(rt, profile, default_h)
    t = max(0.0, min(2.0, t))
    h = max(32, min(200_000, h))
    mt_equiv = hanzi_output_cap_to_max_tokens(h)
    return {
        "temperature": t,
        "max_output_hanzi": h,
        "max_tokens_from_hanzi": mt_equiv,
    }


def effective_llm_max_tokens_and_temperature(
    profile: str,
    *,
    budget_max_tokens: int | None = None,
) -> tuple[float, int]:
    """
    返回 (temperature, max_tokens)。
    max_tokens 由「最大输出汉字」换算后，再与 budget_max_tokens（若有）取较小值。
    """
    p = get_llm_preset(profile)
    t = float(p["temperature"])
    cap = int(p["max_tokens_from_hanzi"])
    if budget_max_tokens is not None:
        cap = min(cap, int(budget_max_tokens))
    return t, max(32, cap)


def get_generation_guard_prompt() -> str:
    with _STORE_LOCK:
        rt = load_runtime_file()
    return str(rt.get("generation_guard_prompt", "") or "").strip()[:_MAX_GUARD_CHARS]


def public_settings_view() -> dict[str, Any]:
    """GET /api/settings/deepseek：不含完整密钥。"""
    key, key_src = get_api_key()
    base, _bs = get_api_base()
    model, _ms = get_model()
    rt = load_runtime_file()
    stored_base = str(rt.get("deepseek_api_base", "") or "").strip()
    stored_model = str(rt.get("deepseek_model", "") or "").strip()
    llm: dict[str, dict[str, float | int]] = {}
    for prof in _LLM_PROFILES:
        llm[prof] = get_llm_preset(prof)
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
        "llm_presets": llm,
        "generation_guard_prompt": str(rt.get("generation_guard_prompt", "") or "")[:_MAX_GUARD_CHARS],
        "llm_hanzi_to_token_note": (
            "单次 max_tokens ≈ int(最大输出汉字 × 1.72 + 384)；再与单次任务代码预算取较小值。"
        ),
    }


def update_runtime_settings(
    *,
    api_key: str | None = None,
    clear_api_key: bool = False,
    api_base: str | None = None,
    model: str | None = None,
    llm_clue_flow_temperature: float | None = None,
    llm_clue_flow_max_output_hanzi: int | None = None,
    llm_dialogue_temperature: float | None = None,
    llm_dialogue_max_output_hanzi: int | None = None,
    llm_article_gen_temperature: float | None = None,
    llm_article_gen_max_output_hanzi: int | None = None,
    generation_guard_prompt: str | None = None,
) -> dict[str, Any]:
    """更新本地文件；未传入的字段保持不变。写入汉字上限时移除同 profile 的旧 max_tokens 键。"""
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

    def _set_llm(prefix: str, t: float | None, hanzi: int | None) -> None:
        if t is not None:
            cur[f"llm_{prefix}_temperature"] = float(t)
        if hanzi is not None:
            cur[f"llm_{prefix}_max_output_hanzi"] = int(hanzi)
            cur.pop(f"llm_{prefix}_max_tokens", None)

    _set_llm("clue_flow", llm_clue_flow_temperature, llm_clue_flow_max_output_hanzi)
    _set_llm("dialogue", llm_dialogue_temperature, llm_dialogue_max_output_hanzi)
    _set_llm("article_gen", llm_article_gen_temperature, llm_article_gen_max_output_hanzi)

    if generation_guard_prompt is not None:
        g = generation_guard_prompt.strip()
        if g:
            cur["generation_guard_prompt"] = g[:_MAX_GUARD_CHARS]
        else:
            cur.pop("generation_guard_prompt", None)

    save_runtime_file(cur)
    return cur
