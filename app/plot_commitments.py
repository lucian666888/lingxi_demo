"""
未落笔约定（L2）与「锚点后修订」：对白层与成稿后文之间的逻辑桥。
"""

from __future__ import annotations

import re
import time
import uuid
from typing import Any

from app.narrative_engine import merged_beats_to_script_text
from app.parser import Beat

PLOT_COMMITMENTS_KEY = "plot_commitments"
REVISION_ANCHOR_BEAT_KEY = "revision_anchor_beat"


def _ns(session: Any) -> dict[str, Any]:
    if not isinstance(getattr(session, "narrative_state", None), dict):
        session.narrative_state = {}
    return session.narrative_state


def get_commitments(session: Any) -> list[dict[str, Any]]:
    ns = _ns(session)
    c = ns.get(PLOT_COMMITMENTS_KEY)
    if not isinstance(c, list):
        return []
    return [x for x in c if isinstance(x, dict)]


def pending_commitments_for_character(session: Any, character_id: str) -> list[dict[str, Any]]:
    cid = str(character_id or "").strip()
    out: list[dict[str, Any]] = []
    for row in get_commitments(session):
        if row.get("applied"):
            continue
        rc = str(row.get("character_id") or "").strip()
        if not rc or rc == cid:
            out.append(row)
    return out


def format_commitments_for_dialogue(session: Any, character_id: str) -> str:
    rows = pending_commitments_for_character(session, character_id)
    if not rows:
        return ""
    lines: list[str] = []
    for r in rows[:12]:
        t = str(r.get("text") or "").strip()
        if not t:
            continue
        lines.append(f"- {t[:400]}{'…' if len(t) > 400 else ''}")
    if not lines:
        return ""
    return (
        "\n【未落笔之约定（已通过信道成立，成稿后文可能尚未改写；你的对白与态度须与此一致，"
        "不得假装从未发生；若与当前场次字面描写有出入，以约定为准解释你的认知与行动）】\n"
        + "\n".join(lines)
    )


def new_commitment_id() -> str:
    return "pc_" + uuid.uuid4().hex[:10]


def add_commitment(session: Any, text: str, character_id: str | None) -> dict[str, Any]:
    ns = _ns(session)
    raw = (text or "").strip()
    if not raw:
        raise ValueError("约定内容不能为空")
    if len(raw) > 2000:
        raise ValueError("约定内容过长")
    lst = ns.setdefault(PLOT_COMMITMENTS_KEY, [])
    if not isinstance(lst, list):
        lst = []
        ns[PLOT_COMMITMENTS_KEY] = lst
    cid = str(character_id or "").strip() or str(getattr(session, "selected_character_id", "") or "").strip()
    row = {
        "id": new_commitment_id(),
        "text": raw,
        "beat_index": int(getattr(session, "beat_index", 0) or 0),
        "character_id": cid,
        "created_ts": int(time.time()),
        "applied": False,
    }
    lst.append(row)
    return row


def delete_commitment(session: Any, commitment_id: str) -> bool:
    cid = str(commitment_id or "").strip()
    if not cid:
        return False
    ns = _ns(session)
    lst = ns.get(PLOT_COMMITMENTS_KEY)
    if not isinstance(lst, list):
        return False
    before = len(lst)
    ns[PLOT_COMMITMENTS_KEY] = [x for x in lst if isinstance(x, dict) and str(x.get("id")) != cid]
    return len(ns[PLOT_COMMITMENTS_KEY]) < before


def set_revision_anchor(session: Any, beat_index: int | None) -> int | None:
    """None 表示清除显式锚点，修订时使用当前 beat_index。"""
    ns = _ns(session)
    if beat_index is None:
        ns.pop(REVISION_ANCHOR_BEAT_KEY, None)
        return None
    bi = int(beat_index)
    total = len(getattr(session, "beats", []) or [])
    if total <= 0:
        raise ValueError("尚无场次")
    if bi < 0 or bi >= total:
        raise ValueError("锚点场次索引超出范围")
    ns[REVISION_ANCHOR_BEAT_KEY] = bi
    return bi


def get_explicit_revision_anchor(session: Any) -> int | None:
    ns = _ns(session)
    v = ns.get(REVISION_ANCHOR_BEAT_KEY)
    if v is None:
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def get_revision_anchor_or_current(session: Any) -> int:
    ns = _ns(session)
    total = len(getattr(session, "beats", []) or [])
    if total <= 0:
        return 0
    v = ns.get(REVISION_ANCHOR_BEAT_KEY)
    if v is None:
        try:
            return max(0, min(int(getattr(session, "beat_index", 0) or 0), total - 1))
        except (TypeError, ValueError):
            return 0
    try:
        return max(0, min(int(v), total - 1))
    except (TypeError, ValueError):
        return max(0, min(int(getattr(session, "beat_index", 0) or 0), total - 1))


def beats_to_script_text(beats: list[Beat]) -> str:
    parts: list[str] = []
    for b in beats:
        title = (b.title or "").strip() or f"第 {b.index + 1} 场"
        body = (b.body or "").strip()
        parts.append(f"## {title}\n\n{body}".strip())
    return "\n\n---\n\n".join(parts)


def format_transcript_for_revise(session: Any, limit: int = 56) -> str:
    tr = getattr(session, "transcript", []) or []
    lines: list[str] = []
    for t in tr[-limit:]:
        if not isinstance(t, dict):
            continue
        role = "观众" if t.get("role") == "audience" else "角色"
        c = str(t.get("content") or "").strip()
        if c:
            lines.append(f"{role}：{c[:600]}")
    return "\n".join(lines) if lines else ""


def format_transcript_for_revise_slice(session: Any, start: int, end: int) -> str:
    """transcript[start:end] 格式化为修订用摘录（用于「自上次并稿以来」的新对话）。"""
    tr = getattr(session, "transcript", []) or []
    try:
        lo = max(0, int(start))
        hi = max(lo, int(end))
    except (TypeError, ValueError):
        return ""
    lines: list[str] = []
    for t in tr[lo:hi]:
        if not isinstance(t, dict):
            continue
        role = "观众" if t.get("role") == "audience" else "角色"
        c = str(t.get("content") or "").strip()
        if c:
            lines.append(f"{role}：{c[:600]}")
    return "\n".join(lines) if lines else ""


def mark_commitments_applied(session: Any) -> None:
    ns = _ns(session)
    lst = ns.get(PLOT_COMMITMENTS_KEY)
    if not isinstance(lst, list):
        return
    ts = int(time.time())
    for row in lst:
        if not isinstance(row, dict):
            continue
        if row.get("applied"):
            continue
        row["applied"] = True
        row["applied_ts"] = ts


def revise_script_after_anchor(
    session: Any,
    anchor_beat_index: int | None,
    *,
    dialogue_digest: str = "",
    storyline_batch_merge: bool = False,
) -> dict[str, Any]:
    """
    用 DeepSeek 重写「锚点场之后」的正文；锚点及之前原文一字不改拼接回去。
    成功后标记未落笔约定为已落实，并清空 beat_story_overlays（避免旧层盖住新文）。
    """
    from app.llm_deepseek import call_deepseek_chat, deepseek_configured
    from app.parser import parse_script
    from app.session_store import reload_session_script_from_text
    from app.story_flow_pages import refresh_story_flow_pages

    if not deepseek_configured():
        return {"ok": False, "error": "未配置 DeepSeek API，无法执行锚点后修订。"}
    beats = getattr(session, "beats", None) or []
    if not beats:
        return {"ok": False, "error": "当前无场次"}

    revise_all_from_first_beat = anchor_beat_index == -1
    if revise_all_from_first_beat:
        locked: list[Beat] = []
        tail = list(beats)
        locked_text = ""
    else:
        anchor = int(anchor_beat_index) if anchor_beat_index is not None else get_revision_anchor_or_current(session)
        anchor = max(0, min(anchor, len(beats) - 1))
        if anchor >= len(beats) - 1:
            return {"ok": False, "error": "锚点已是最后一场：没有「后文」可修订。请将锚点设在更早的场次。"}
        locked = beats[: anchor + 1]
        tail = beats[anchor + 1 :]
        locked_text = merged_beats_to_script_text(session, locked)
    tail_text = merged_beats_to_script_text(session, tail)
    tail_budget = 14_000
    tail_trunc_note = (
        "\n\n（以下因长度已截断；输出仍须覆盖自第一场直至终场的完整修订稿。）"
        if revise_all_from_first_beat
        else "\n\n（以下尾部已截断供模型参考；输出须包含自「锚点后第一场」起直至故事结束的完整修订稿。）"
    )
    tail_for_prompt = tail_text if len(tail_text) <= tail_budget else tail_text[:tail_budget] + tail_trunc_note

    pend = [r for r in get_commitments(session) if not r.get("applied")]
    c_lines = []
    for r in pend[:20]:
        t = str(r.get("text") or "").strip()
        if t:
            c_lines.append(f"- {t[:500]}")
    c_block = "\n".join(c_lines) if c_lines else "（暂无未落笔约定；仅按前文与对话逻辑理顺后文）"

    dia = (dialogue_digest or "").strip()
    batch_tail = ""
    if storyline_batch_merge and dia:
        batch_tail = (
            "\n【合并模式·事件链】若提供了【信道对话摘录】，其中为「自上次并稿以来」新增轮次；成稿中应已体现更早信道内容，请勿重复堆砌。"
            "在锁定前文已坐实的事实之内，允许后文**改写因果顺序、关键抉择与结局走向**，使叙事与信道一致；"
            "不要为了回到原剧本惯性结局而强行收束。"
        )
    if revise_all_from_first_beat:
        lock_desc = "无（观众首次开口在第 1 场：从第一场起全文均可依对话重写，但仍须保持分场结构与 ## 标题行；不要为改而改、不要堆砌与对话无关的全新支线）。"
        out_rule2 = (
            "2. **只输出**自第一场起直至终场的**完整**剧本文本（每场 ## 标题；场之间单独一行 ---）；"
            "不要 JSON、不要用 Markdown 代码块包裹、不要任何前言后记。\n"
            "3. 输出须覆盖全部场次，不得只交片段。"
        )
        anchor_label = "（从第一场起待改，无锁定段）"
    else:
        lock_desc = "不得改写；仅用于衔接参考"
        out_rule2 = (
            "2. **只输出**锚点之后、从「下一场」起的完整剧本文本（第一场必须以 ## 开头）；"
            "不要输出锁定段、不要 JSON、不要用 Markdown 代码块包裹、不要任何前言后记。\n"
            "3. 正文从锚点后第一场写起，直至故事结束；不得重复输出锚点及以前的场次。"
        )
        anchor_label = f"{anchor}（第 {anchor + 1} 场及以前锁定）"

    sys_p = (
        "你是长篇剧本编辑，处于「编辑室全知」视角：你同时看到锁定前文与待改后文。"
        "锁定段用的是「观众左侧所见」的合并展示稿（含 VARIANT 与必要时的扩写层），须与玩家阅读体验一致。\n"
        "你的任务是只重写【待改后文】，使其与【锁定前文】情节衔接，并落实【未落笔约定】"
        + ("；若提供了【信道对话摘录】，须让后文体现对话里已成立的事实与抉择。" if dia else "")
        + "。\n"
        "硬性规则：\n"
        "1. 用中文；场与场之间单独一行 ---；每场标题行首 ## 。\n"
        + out_rule2
        + batch_tail
    )
    user_p = (
        f"【锚点场次索引（含）】{anchor_label}\n\n"
        f"【锁定前文（{lock_desc}）】\n{(locked_text[:12000] if locked_text else '（无）')}\n\n"
        f"【待改后文（当前成稿；请重写以落实约定）】\n{tail_for_prompt}\n\n"
        f"【未落笔约定】\n{c_block}\n"
    )
    if dia:
        user_p += f"\n【信道对话摘录】\n{dia[:14000]}\n"
    raw = call_deepseek_chat(sys_p, user_p, timeout=240.0, max_tokens=min(16384, max(4096, len(tail_text) // 2 + 2048)), temperature=0.35)
    if not raw:
        return {"ok": False, "error": "模型未返回内容"}
    tail_new = _strip_md_fence(raw)
    if not tail_new or not tail_new.strip():
        return {"ok": False, "error": "模型返回的修订稿为空"}
    try:
        parse_script(tail_new)
    except ValueError as e:
        return {"ok": False, "error": f"修订稿无法通过场次解析：{e}"}

    if revise_all_from_first_beat:
        full_script = tail_new.strip()
    else:
        full_script = locked_text.rstrip() + "\n\n---\n\n" + tail_new.strip()
    try:
        parse_script(full_script)
    except ValueError as e:
        return {"ok": False, "error": f"合并稿无法通过场次解析：{e}"}

    session.script_source_text = full_script
    reload_session_script_from_text(session, full_script)
    ns = _ns(session)
    ns["beat_story_overlays"] = {}
    ns["flow_dialogue_branches"] = []
    mark_commitments_applied(session)
    refresh_story_flow_pages(session, use_llm=deepseek_configured())
    from app.narrative_tree_infer import apply_narrative_tree_to_session

    apply_narrative_tree_to_session(session, use_llm=deepseek_configured())
    return {
        "ok": True,
        "anchor_beat_index": -1 if revise_all_from_first_beat else anchor,
        "tail_chars": len(tail_new),
        "full_chars": len(full_script),
        "narrative_tree_refreshed": True,
    }


def sync_dialogue_to_script_and_tree(session: Any, anchor_beat_index: int | None) -> dict[str, Any]:
    """把信道对话摘录并入修订提示（未落笔约定仍由 revise 内单独块提供），重写锚点后正文并刷新剧情树。"""
    digest = format_transcript_for_revise(session).strip()
    return revise_script_after_anchor(session, anchor_beat_index, dialogue_digest=digest)


def revision_anchor_for_current_read(session: Any) -> int | None:
    """
    按当前阅读场次决定「锁定到哪一场」（含）。
    若已在最后一场，则以前一场为锚点，避免「无后文可修订」。
    仅一场剧本时返回 None，走整场重写。
    """
    beats = getattr(session, "beats", None) or []
    n = len(beats)
    if n <= 0:
        return None
    if n == 1:
        return None
    try:
        bi = int(getattr(session, "beat_index", 0) or 0)
    except (TypeError, ValueError):
        bi = 0
    bi = max(0, min(bi, n - 1))
    if bi >= n - 1:
        return n - 2
    return bi


def revise_full_merged_script_with_dialogue(
    session: Any,
    *,
    dialogue_digest: str | None = None,
    storyline_batch_merge: bool = False,
    dialogue_soft_start_chunk: int | None = None,
) -> dict[str, Any]:
    """整场合并稿 + 对话（及未落笔约定）→ 重写完整剧本；用于单场剧本等无法用锚点后修订的情况。"""
    from app.llm_deepseek import call_deepseek_chat, deepseek_configured
    from app.narrative_tree_infer import apply_narrative_tree_to_session
    from app.parser import parse_script
    from app.session_store import reload_session_script_from_text
    from app.story_flow_pages import refresh_story_flow_pages

    if not deepseek_configured():
        return {"ok": False, "error": "未配置 DeepSeek"}
    beats = getattr(session, "beats", None) or []
    if not beats:
        return {"ok": False, "error": "当前无场次"}
    body = merged_beats_to_script_text(session, beats)
    digest = (dialogue_digest if dialogue_digest is not None else format_transcript_for_revise(session)).strip()
    pend = [r for r in get_commitments(session) if not r.get("applied")]
    c_lines = [f"- {str(r.get('text') or '').strip()[:500]}" for r in pend[:20] if str(r.get("text") or "").strip()]
    c_block = "\n".join(c_lines) if c_lines else "（暂无未落笔约定）"
    batch_note = ""
    if storyline_batch_merge and digest:
        batch_note = (
            "【合并模式·事件链】信道摘录可能仅含「自上次并稿以来」新增轮次；成稿中应已体现更早对话，请勿重复堆砌。"
            "在已与锁定事实自洽的前提下，允许**改写因果与结局走向**；勿为回到原作惯性而强行收束。\n"
        )
    sys_p = (
        "你是长篇剧本编辑。下面是观众左侧所见的完整合并稿（含 VARIANT 与扩写层展示结果）、本线信道对话摘录与未落笔约定。\n"
        + batch_note
        + "请输出**全文修订稿**：保留分场结构（每场以 ## 开头，场之间单独一行 ---）；把对话里已成立的事实与抉择写进正文；落实未落笔约定。\n"
        "硬性规则：只输出剧本文本；不要 JSON、不要用 Markdown 代码块包裹、不要前言后记。"
    )
    user_p = f"【当前完整合并稿】\n{body[:16000]}\n\n【未落笔约定】\n{c_block}\n"
    if digest:
        user_p += f"\n【信道对话摘录】\n{digest[:12000]}\n"
    try:
        ch0 = int(dialogue_soft_start_chunk) if dialogue_soft_start_chunk is not None else None
    except (TypeError, ValueError):
        ch0 = None
    if ch0 is not None and ch0 >= 0:
        user_p += (
            f"\n【对话起始阅读位置】观众在本线**首次**开口时，左侧叙写约位于第 {ch0 + 1} 屏"
            f"（按约每 {MERGE_DIALOGUE_PAGE_CHARS} 字一屏计）。请**尽量保留该屏及以前**与对话无冲突的成稿字面，"
            "自该戏剧节点之后落实对话后果；避免无必要地全盘另起炉灶或重造无关场景。\n"
        )
    raw = call_deepseek_chat(
        sys_p,
        user_p,
        timeout=240.0,
        max_tokens=min(16384, max(4096, len(body) // 2 + 4096)),
        temperature=0.35,
    )
    if not raw:
        return {"ok": False, "error": "模型未返回内容"}
    full_new = _strip_md_fence(raw)
    if not full_new.strip():
        return {"ok": False, "error": "模型返回的修订稿为空"}
    try:
        parse_script(full_new)
    except ValueError as e:
        return {"ok": False, "error": f"修订稿无法通过场次解析：{e}"}
    session.script_source_text = full_new
    reload_session_script_from_text(session, full_new)
    ns = _ns(session)
    ns["beat_story_overlays"] = {}
    ns["flow_dialogue_branches"] = []
    mark_commitments_applied(session)
    refresh_story_flow_pages(session, use_llm=deepseek_configured())
    apply_narrative_tree_to_session(session, use_llm=deepseek_configured())
    return {
        "ok": True,
        "mode": "full_script",
        "full_chars": len(full_new),
        "narrative_tree_refreshed": True,
    }


def sync_script_after_storyline_turn(session: Any) -> dict[str, Any]:
    """
    按当前阅读位置把**整段**信道对话并入修订（供手动 / 旧接口）；主流程已改为点击故事线时 `merge_pending_storyline_transcript_into_script`。
    """
    from app.llm_deepseek import deepseek_configured
    from app.storylines import get_active_storyline_id

    if not get_active_storyline_id(session):
        return {"skipped": True, "reason": "no_active_storyline"}
    if not deepseek_configured():
        return {"skipped": True, "reason": "no_deepseek"}
    anchor = revision_anchor_for_current_read(session)
    if anchor is None:
        return revise_full_merged_script_with_dialogue(session)
    return sync_dialogue_to_script_and_tree(session, anchor)


STORYLINE_MERGE_UPTO_KEY = "storyline_merge_transcript_upto"
"""与前端叙写分屏约 400 字一致，用于单场并稿时提示「从第几屏起可动刀」。"""
MERGE_DIALOGUE_PAGE_CHARS = 400


def _first_audience_beat_in_transcript_slice(session: Any, upto: int, tr_end: int) -> int | None:
    tr = getattr(session, "transcript", []) or []
    m: int | None = None
    for t in tr[upto:tr_end]:
        if not isinstance(t, dict) or t.get("role") != "audience":
            continue
        try:
            bi = int(t.get("beat_index", -1))
        except (TypeError, ValueError):
            continue
        if bi >= 0:
            m = bi if m is None else min(m, bi)
    return m


def _first_audience_chunk_in_transcript_slice(session: Any, upto: int, tr_end: int) -> int | None:
    tr = getattr(session, "transcript", []) or []
    m: int | None = None
    for t in tr[upto:tr_end]:
        if not isinstance(t, dict) or t.get("role") != "audience":
            continue
        try:
            ci = int(t.get("chunk_index", -1))
        except (TypeError, ValueError):
            continue
        if ci >= 0:
            m = ci if m is None else min(m, ci)
    return m


def merge_pending_storyline_transcript_into_script(session: Any) -> dict[str, Any]:
    """
    将「自上次成功并稿以来」新增的信道轮次一次性写入成稿（点击故事线 / 切换线前调用）。
    成功后将 storyline_merge_transcript_upto 推进到 len(transcript)，避免重复注入。
    """
    from app.llm_deepseek import deepseek_configured
    from app.storylines import get_active_storyline_id, is_active_storyline_baseline

    if not get_active_storyline_id(session):
        return {"ok": True, "skipped": True, "reason": "no_active_storyline"}
    if is_active_storyline_baseline(session):
        return {"ok": True, "skipped": True, "reason": "baseline_readonly"}
    if not deepseek_configured():
        return {"ok": True, "skipped": True, "reason": "no_deepseek"}

    ns = _ns(session)
    try:
        upto = max(0, int(ns.get(STORYLINE_MERGE_UPTO_KEY, 0) or 0))
    except (TypeError, ValueError):
        upto = 0
    tr = getattr(session, "transcript", []) or []
    n = len(tr)
    if upto >= n:
        return {"ok": True, "skipped": True, "reason": "no_new_dialogue"}

    digest = format_transcript_for_revise_slice(session, upto, n).strip()
    if not digest:
        ns[STORYLINE_MERGE_UPTO_KEY] = n
        return {"ok": True, "skipped": True, "reason": "empty_digest"}

    beats_list = getattr(session, "beats", None) or []
    nb = len(beats_list)
    first_beat = _first_audience_beat_in_transcript_slice(session, upto, n)
    first_chunk = _first_audience_chunk_in_transcript_slice(session, upto, n)

    if nb == 1:
        res = revise_full_merged_script_with_dialogue(
            session,
            dialogue_digest=digest,
            storyline_batch_merge=True,
            dialogue_soft_start_chunk=first_chunk if first_chunk is not None else 0,
        )
        if isinstance(res, dict):
            res["merge_strategy"] = "single_beat_soft_chunk"
            res["merge_dialogue_start_chunk"] = first_chunk if first_chunk is not None else 0
    elif first_beat is not None:
        if first_beat <= 0:
            res = revise_script_after_anchor(
                session, -1, dialogue_digest=digest, storyline_batch_merge=True
            )
            if isinstance(res, dict):
                res["merge_strategy"] = "from_first_beat"
        else:
            anchor_locked = min(first_beat - 1, nb - 2)
            anchor_locked = max(0, anchor_locked)
            res = revise_script_after_anchor(
                session, anchor_locked, dialogue_digest=digest, storyline_batch_merge=True
            )
            if isinstance(res, dict):
                res["merge_strategy"] = "after_locked_beat"
                res["merge_dialogue_start_beat"] = first_beat
    else:
        anchor = revision_anchor_for_current_read(session)
        if anchor is None:
            res = revise_full_merged_script_with_dialogue(
                session,
                dialogue_digest=digest,
                storyline_batch_merge=True,
                dialogue_soft_start_chunk=0,
            )
            if isinstance(res, dict):
                res["merge_strategy"] = "fallback_full_no_beat_meta"
        else:
            res = revise_script_after_anchor(
                session, anchor, dialogue_digest=digest, storyline_batch_merge=True
            )
            if isinstance(res, dict):
                res["merge_strategy"] = "fallback_read_anchor"
    if res.get("ok"):
        ns[STORYLINE_MERGE_UPTO_KEY] = n
    return res


def _strip_md_fence(s: str) -> str:
    t = (s or "").strip()
    if t.startswith("```"):
        t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
        t = re.sub(r"\s*```\s*$", "", t).strip()
    return t


def plot_meta_for_state_dict(session: Any) -> dict[str, Any]:
    rows = get_commitments(session)
    pending = [r for r in rows if isinstance(r, dict) and not r.get("applied")]
    total = len(getattr(session, "beats", []) or [])
    try:
        cur = int(getattr(session, "beat_index", 0) or 0)
    except (TypeError, ValueError):
        cur = 0
    eff = get_revision_anchor_or_current(session)
    return {
        "plot_commitments_pending_count": len(pending),
        "revision_anchor_explicit": get_explicit_revision_anchor(session),
        "revision_anchor_effective": eff,
        "revision_anchor_current_beat": cur,
        "revision_anchor_total_beats": total,
    }


def suggest_commitment_text(session: Any) -> dict[str, Any]:
    """根据最近对话生成一条可保存的约定摘要（需 DeepSeek）。"""
    from app.llm_deepseek import call_deepseek_chat, deepseek_configured, parse_llm_json

    if not deepseek_configured():
        return {"ok": False, "error": "未配置 DeepSeek"}
    tr = getattr(session, "transcript", []) or []
    lines: list[str] = []
    for t in tr[-14:]:
        if not isinstance(t, dict):
            continue
        role = "观众" if t.get("role") == "audience" else "角色"
        c = str(t.get("content") or "").strip()
        if c:
            lines.append(f"{role}：{c[:420]}")
    digest = "\n".join(lines) if lines else "（尚无对话）"
    sys_p = (
        "你是叙事编辑。根据下列信道对话，用**一句中文**概括「观众与角色之间已形成、且会影响后续剧情走向的事实或约定」；"
        "若没有形成可执行约定，输出 JSON：{\"suggested\":null,\"reason\":\"……\"}；"
        "若有，输出：{\"suggested\":\"……\",\"reason\":\"\"}。suggested 不超过 120 字，不要引号包裹整句。"
    )
    raw = call_deepseek_chat(sys_p, f"【最近对话】\n{digest[:8000]}\n", timeout=45.0, max_tokens=220, temperature=0.25)
    pm = parse_llm_json(raw) if raw else None
    if not isinstance(pm, dict):
        return {"ok": False, "error": "无法解析模型输出"}
    sug = pm.get("suggested")
    if sug is None or (isinstance(sug, str) and not sug.strip()):
        return {"ok": True, "suggested": None, "reason": str(pm.get("reason") or "").strip()[:200]}
    return {"ok": True, "suggested": str(sug).strip()[:200], "reason": str(pm.get("reason") or "").strip()[:120]}
