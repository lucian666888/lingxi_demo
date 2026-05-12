"""
基于原文（含 VARIANT 渲染）与观众对话 / 信任状态，由 DeepSeek 扩写或改写「当前场次展示正文」。
写入 narrative_state.beat_story_overlays，不直接改 script.txt；持久化随 session_state。
"""

from __future__ import annotations

import time
from typing import Any

from app.deepseek_settings_store import effective_llm_max_tokens_and_temperature
from app.knowledge_state import build_story_bible_excerpt
from app.llm_deepseek import call_deepseek_chat_with_creator_constraints, deepseek_configured, parse_llm_json
from app.narrative_engine import render_beat_body
from app.parser import Beat
from app.session_store import get_char_dict

_STORY_EXPAND_SYSTEM = """你是交互叙事的「场记扩写」：在**不推翻已发生事实**的前提下，根据给定原文与观众信道里的对话，为**当前这一场**产出新的叙事正文。

硬性规则：
1. 必须紧扣「已渲染正文」里的人物、地点、物件与矛盾；可写心理、环境、潜台词、时间流逝，但**禁止**凭空新增与全文脉络冲突的核心事件（例如突然多出未铺垫的凶手）。
2. 若观众对话已改变角色态度或信任，须在行文里**体现出来**（语气、抉择前的犹豫、对谁多信一分等）。
2b. **平行故事线语境**：观众常以「方案」介入（如指出有桥可少走等待、或反劝其等船而错失窗口）。在 replace 或续写中，允许事件链因该方案而**压缩或拉长关键时间**、**改变当场抉择与余波**，从而使**结局气质**较「无观众时的惯性发展」更温暖、更残酷或更暧昧均可；**不要为了形式上「回到剧本原结局」而强行收束**——但不得用一条扩写推翻前文已坐实的硬事实。
3. **append 模式**：只写「接续在原文之后的」若干段（约 400～900 字），不要重复粘贴原文。
4. **replace 模式**：输出**替换整场展示用**的完整正文（约与原文同量级或略长），仍须保留 {{VARIANT:trusted}} / {{VARIANT:not_trusted}} … {{ENDVARIANT}} 结构若输入里本来就有；若没有 VARIANT 则输出纯连续正文即可。
5. 禁止元叙述（「作为 AI」「以下扩写」）；禁止 Markdown 标题符号。
6. 只输出一行 JSON：{"mode":"append"|"replace","text":"……","rationale":"一句话说明与观众线的关系"}"""


def merge_beat_display_with_overlay(session: Any, beat: Beat) -> tuple[str, dict[str, Any]]:
    """VARIANT 渲染后的正文 + 可选 API 扩写层，用于 API 返回 current_beat.body。"""
    st = {"audience_trusted": getattr(session, "audience_trusted", None)}
    base = render_beat_body(beat.body, st)
    ns = getattr(session, "narrative_state", None)
    if not isinstance(ns, dict):
        return base, {}
    ov = ns.get("beat_story_overlays")
    if not isinstance(ov, dict):
        return base, {}
    row = ov.get(str(int(beat.index)))
    if not isinstance(row, dict):
        return base, {}
    text = str(row.get("text") or "").strip()
    if not text:
        return base, {}
    mode = str(row.get("mode") or "append").strip().lower()
    meta: dict[str, Any] = {
        "active": True,
        "mode": mode,
        "rationale": str(row.get("rationale") or "")[:200],
        "ts": int(row.get("ts") or 0),
    }
    if mode == "replace":
        return text, meta
    sep = "\n\n——\n\n【叙事分歧层（基于原文与观众对话的 API 续写）】\n\n"
    return base + sep + text, meta


def _transcript_tail(session: Any, limit: int = 18) -> str:
    tr = getattr(session, "transcript", None) or []
    if not isinstance(tr, list):
        return ""
    lines: list[str] = []
    for t in tr[-limit:]:
        if not isinstance(t, dict):
            continue
        role = "观众" if t.get("role") == "audience" else "角色"
        c = str(t.get("content") or "").strip()
        if c:
            lines.append(f"{role}：{c[:320]}")
    return "\n".join(lines) if lines else "（尚无对话）"


def run_story_expand(session: Any, *, mode: str) -> dict[str, Any]:
    """
    对当前 beat_index 调用 DeepSeek，写入 beat_story_overlays[str(beat.index)]。
    mode: append | replace
    """
    mode = (mode or "append").strip().lower()
    if mode not in ("append", "replace"):
        mode = "append"
    if not deepseek_configured():
        return {"ok": False, "error": "未配置 DeepSeek API，无法扩写。请在页尾「高级」中填写密钥。"}
    beats = getattr(session, "beats", None) or []
    bi = int(getattr(session, "beat_index", 0) or 0)
    if not beats or bi < 0 or bi >= len(beats):
        return {"ok": False, "error": "无当前场次，无法扩写。"}
    beat = beats[bi]
    cid = str(getattr(session, "selected_character_id", "") or "")
    char = get_char_dict(session, cid) if cid else None
    st0: dict[str, Any] = {}
    if char:
        from app.trust_state import ensure_trust_state

        st0 = ensure_trust_state(session, cid, char)
    st = {"audience_trusted": getattr(session, "audience_trusted", None)}
    rendered = render_beat_body(beat.body, st)
    bible = build_story_bible_excerpt(session)
    tail = _transcript_tail(session)
    if st0:
        from app.trust_levels import trust_label
        from app.trust_narrative_tone import trust_level_from_state

        _tl = trust_level_from_state(st0)
        trust_line = f"信任度 {_tl}/5（{trust_label(_tl)}）"
    else:
        trust_line = "（信任刻度未载入）"
    user = (
        f"【扩写模式】{mode}\n\n"
        f"【场次标题】{beat.title}\n\n"
        f"【当前 VARIANT 渲染后的正文（须以此为锚）】\n{rendered[:9000]}\n\n"
        f"【Story Bible 纲要节选】\n{(bible or '（无）')[:4500]}\n\n"
        f"【最近信道对话】\n{tail}\n\n"
        f"【信任刻度】{trust_line}；VARIANT 综合位 audience_trusted = {session.audience_trusted}\n\n"
        "请严格按系统规则输出 JSON。"
    )
    _te, _mt = effective_llm_max_tokens_and_temperature("article_gen", budget_max_tokens=3200)
    raw = call_deepseek_chat_with_creator_constraints(
        _STORY_EXPAND_SYSTEM,
        user,
        session,
        timeout=120.0,
        max_tokens=_mt,
        temperature=_te,
    )
    parsed = parse_llm_json(raw) if raw else None
    if not isinstance(parsed, dict):
        return {"ok": False, "error": "模型未返回可解析 JSON，请稍后重试。"}
    text = str(parsed.get("text") or "").strip()
    if len(text) < 80:
        return {"ok": False, "error": "模型返回正文过短，已丢弃。可换「整段改写」或精简对话后再试。"}
    out_mode = str(parsed.get("mode") or mode).strip().lower()
    if out_mode not in ("append", "replace"):
        out_mode = mode
    rationale = str(parsed.get("rationale") or "").strip()[:400]
    if out_mode == "replace" and len(text) > 14000:
        text = text[:14000]
    if out_mode == "append" and len(text) > 8000:
        text = text[:8000]
    if not isinstance(session.narrative_state, dict):
        session.narrative_state = {}
    ns = session.narrative_state
    bucket = ns.setdefault("beat_story_overlays", {})
    if not isinstance(bucket, dict):
        ns["beat_story_overlays"] = {}
        bucket = ns["beat_story_overlays"]
    key = str(int(beat.index))
    bucket[key] = {
        "mode": out_mode,
        "text": text,
        "rationale": rationale,
        "ts": int(time.time()),
        "beat_index": int(beat.index),
    }
    return {
        "ok": True,
        "beat_index": int(beat.index),
        "mode": out_mode,
        "char_count": len(text),
        "rationale": rationale,
    }
