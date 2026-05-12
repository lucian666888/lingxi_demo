"""
有限认知 vs 全知叙事：按角色维护结构化 knowledge_state，并在每场结束后尝试结算更新。
Story Bible（世界真相）来自完整剧本文摘注入系统提示，与「角色当前已知」分层。
"""

from __future__ import annotations

import json
from typing import Any

from app.deepseek_settings_store import effective_llm_max_tokens_and_temperature
from app.llm_deepseek import call_deepseek_chat_with_creator_constraints, deepseek_configured, parse_llm_json


def empty_character_knowledge() -> dict[str, Any]:
    return {
        "seen": [],
        "heard": [],
        "inferred": [],
        "explicitly_unknown": [],
        "deducible": [],
        "last_settled_beat_index": None,
    }


def ensure_character_knowledge(session: Any, character_id: str) -> dict[str, Any]:
    if not isinstance(session.narrative_state, dict):
        session.narrative_state = {}
    kbc = session.narrative_state.setdefault("knowledge_by_character", {})
    cid = str(character_id or "")
    if cid not in kbc or not isinstance(kbc[cid], dict):
        kbc[cid] = empty_character_knowledge()
    row = kbc[cid]
    for key in ("seen", "heard", "inferred", "explicitly_unknown"):
        if key not in row or not isinstance(row[key], list):
            row[key] = []
    if "deducible" not in row or not isinstance(row["deducible"], list):
        row["deducible"] = []
    return row


def seed_knowledge_for_script_characters(session: Any) -> None:
    """上传推断角色后：为每个 id 建桶，并把 local_memory 写入 inferred（开局已知）。"""
    if not isinstance(session.narrative_state, dict):
        session.narrative_state = {}
    kbc = session.narrative_state.setdefault("knowledge_by_character", {})
    for c in session.script_characters or []:
        cid = str(c.get("id") or "")
        if not cid:
            continue
        row = ensure_character_knowledge(session, cid)
        mem = str(c.get("local_memory") or "").strip()
        if mem and not any("开局已知" in str(x) for x in row["inferred"]):
            row["inferred"].append(f"（剧本推断·开局已知）{mem[:400]}")


def build_story_bible_excerpt(session: Any, max_chars: int = 10000) -> str:
    """桶1：世界真相文摘——供模型全知叙事与埋线；勿直接塞进角色口吻。"""
    t = (session.script_source_text or "").strip()
    if t:
        if len(t) <= max_chars:
            return t
        half = max_chars // 2
        return t[:half] + "\n\n……（中略）……\n\n" + t[-half:]
    parts: list[str] = []
    for b in session.beats or []:
        parts.append(f"## {b.title}\n{b.body}")
    full = "\n\n".join(parts).strip()
    if len(full) <= max_chars:
        return full or "（尚无剧本文本）"
    half = max_chars // 2
    return full[:half] + "\n\n……（中略）……\n\n" + full[-half:]


def format_character_knowledge_for_prompt(session: Any, character_id: str) -> str:
    """桶2+3：格式化为系统提示中的「角色当前认知边界」。"""
    row = ensure_character_knowledge(session, character_id)
    lines = [
        "- 视角：下列仅整理「本角色」在剧情内可合理持有的信息；不得把其他角色在信道内的私密对话当作你已知晓的事实。",
        "- 已见：",
        *[f"  · {str(x).strip()}" for x in row["seen"][:24]],
        "- 已闻：",
        *[f"  · {str(x).strip()}" for x in row["heard"][:24]],
        "- 已推导：",
        *[f"  · {str(x).strip()}" for x in row["inferred"][:24]],
        "- 明确未知（不可当作事实说出口）：",
        *[f"  · {str(x).strip()}" for x in row["explicitly_unknown"][:16]],
        "- 可能将悟仍未拼上的碎片（deducible；对白中不得直接当成已确认事实）：",
    ]
    for d in row["deducible"][:12]:
        if not isinstance(d, dict):
            continue
        hyp = str(d.get("hypothesis") or "").strip()
        if not hyp:
            continue
        conf = d.get("confidence")
        pieces = d.get("from_pieces") if isinstance(d.get("from_pieces"), list) else []
        pc = "；".join(str(p).strip() for p in pieces[:4] if str(p).strip())
        lines.append(f"  · [{conf}] {hyp}" + (f"（依据：{pc}）" if pc else ""))
    if len(lines) <= 5:
        lines.append("  · （尚无结构化记录；仅依赖开局推断与下方已亲历剧情）")
    return "\n".join(lines)


_KNOWLEDGE_SETTLE_SYSTEM = """你是「角色认知状态」结算助手。输入包含：
1）刚结束的一场戏正文（角色在场视角下能感知到的内容）
2）该角色当前的认知 JSON（seen/heard/inferred/explicitly_unknown/deducible）

任务：根据本场**正文里可被角色感知的信息**，更新认知清单。不要编造正文未出现的细节。
输出**单个 JSON**（不要 Markdown），格式严格如下：
{
  "add_seen": ["字符串"],
  "add_heard": ["字符串"],
  "add_inferred": ["字符串"],
  "add_explicitly_unknown": ["字符串"],
  "add_deductible": [{"hypothesis":"…","confidence":0.0,"from_pieces":["…"]}],
  "notes": "可选一句话说明"
}
数组均可为空；confidence 取 0～1；deducible 表示「信息已具备碎片但角色尚未在下文确认」的伏笔。
若本场没有任何新增，输出各 add_* 为空数组即可。"""


def _append_capped(lst: list[str], items: list[Any], *, cap: int = 36, max_len: int = 220) -> None:
    for it in items:
        s = str(it).strip()
        if not s:
            continue
        s = s[:max_len]
        if s in lst:
            continue
        lst.append(s)
        if len(lst) >= cap:
            break


def _merge_deducible(dst: list[dict[str, Any]], additions: list[Any]) -> None:
    seen_hyp: set[str] = set()
    for d in dst:
        if isinstance(d, dict) and d.get("hypothesis"):
            seen_hyp.add(str(d["hypothesis"]).strip())
    for it in additions:
        if not isinstance(it, dict):
            continue
        hyp = str(it.get("hypothesis") or "").strip()
        if not hyp or hyp in seen_hyp:
            continue
        try:
            conf = float(it.get("confidence", 0.5))
        except (TypeError, ValueError):
            conf = 0.5
        conf = max(0.0, min(1.0, conf))
        pieces = it.get("from_pieces")
        fp = [str(p).strip() for p in pieces if str(p).strip()][:6] if isinstance(pieces, list) else []
        dst.append({"hypothesis": hyp[:300], "confidence": round(conf, 2), "from_pieces": fp})
        seen_hyp.add(hyp)
        if len(dst) >= 16:
            break


def settle_character_knowledge_after_beat(
    session: Any,
    char: dict[str, Any] | None,
    *,
    character_id: str | None = None,
) -> None:
    """
    在场次顺序前进（beat_index 已指向新的一场）后调用。
    根据刚结束的上一场正文，更新选中角色的 knowledge_state。
    """
    cid = str(character_id or session.selected_character_id or "")
    if not char or not session.beats:
        return
    bi = int(session.beat_index)
    if bi <= 0:
        return
    settled_idx = bi - 1
    if settled_idx < 0 or settled_idx >= len(session.beats):
        return

    row = ensure_character_knowledge(session, cid)
    last = row.get("last_settled_beat_index")
    if last is not None and int(last) == settled_idx:
        return

    b = session.beats[settled_idx]
    st = {"audience_trusted": session.audience_trusted}
    from app.narrative_engine import render_beat_body

    body = render_beat_body(b.body, st).strip()
    scene_pack = f"《{b.title}》\n{body}"[:8000]

    if deepseek_configured():
        payload = {
            "character": char.get("name") or cid,
            "settled_beat_index": settled_idx,
            "scene": scene_pack,
            "current": {
                "seen": row["seen"][-12:],
                "heard": row["heard"][-12:],
                "inferred": row["inferred"][-12:],
                "explicitly_unknown": row["explicitly_unknown"][-8:],
                "deducible": row["deducible"][-6:],
            },
        }
        _te, _mt = effective_llm_max_tokens_and_temperature("article_gen", budget_max_tokens=1800)
        raw = call_deepseek_chat_with_creator_constraints(
            _KNOWLEDGE_SETTLE_SYSTEM,
            "请结算本场结束后角色认知更新，仅输出 JSON。\n\n" + json.dumps(payload, ensure_ascii=False),
            session,
            timeout=90.0,
            max_tokens=_mt,
            temperature=_te,
        )
        parsed = parse_llm_json(raw) if raw else None
        if isinstance(parsed, dict):
            _append_capped(row["seen"], parsed.get("add_seen") or [])
            _append_capped(row["heard"], parsed.get("add_heard") or [])
            _append_capped(row["inferred"], parsed.get("add_inferred") or [])
            _append_capped(row["explicitly_unknown"], parsed.get("add_explicitly_unknown") or [])
            _merge_deducible(row["deducible"], parsed.get("add_deductible") or [])
            row["last_settled_beat_index"] = settled_idx
            return

    # 无 API 或解析失败：极简摘要占位
    line = f"（第 {settled_idx + 1} 场）《{b.title}》中的经历与可见叙事。"
    _append_capped(row["seen"], [line])
    row["last_settled_beat_index"] = settled_idx
