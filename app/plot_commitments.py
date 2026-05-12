"""
未落笔约定（L2）与「锚点后修订」：对白层与成稿后文之间的逻辑桥。
"""

from __future__ import annotations

import copy
import json
import logging
import re
import time
import uuid
from pathlib import Path
from typing import Any

from app.deepseek_settings_store import effective_llm_max_tokens_and_temperature
from app.narrative_engine import merged_beat_display_text, merged_beats_to_script_text
from app.parser import Beat
from app.reading_settings import reading_page_chars
from app.text_paging import page_raw_spans

logger = logging.getLogger(__name__)
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
MERGE_API_PAYLOAD_PREFIX = "merge_api_payload"

# 并入成稿时：信道对话插入合并正文，成对包裹（选用极少出现在用户正文中的符号，降低撞车概率）。
CHANNEL_BLOCK_BEGIN = "<<?!@&*"
CHANNEL_BLOCK_END = "*&@!?>>"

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


def _channel_markers_usage_note() -> str:
    return (
        "【界定符说明】合并稿为**一条连续正文**；界定符插在**当前阅读页整页末尾**（页内），"
        f"符内为信道原话及信任度、阅读位置提示（非叙事口吻）。成对标记 `{CHANNEL_BLOCK_BEGIN}` … `{CHANNEL_BLOCK_END}`。\n"
        "请将符内事实自然融入该页之后的叙事流，写接缝与因果；界定符外、与本次对话无冲突的文字尽量保留字面。"
        "输出修订稿时删除界定符与信道摘录，改写成统一叙事口吻，并落实【未落笔约定】。"
        "**输出格式**：仍须使用分场剧本格式（每场 ## 标题；场之间单独一行 ---）。"
    )


def _transcript_slice_turns_by_beat(tr: list[Any], lo: int, hi: int) -> dict[int, list[str]]:
    """
    将 transcript[lo:hi] 中相邻 audience→character 且 beat_index 一致的一对收为一轮；
    返回 beat_index -> 该场多轮「观众：…\\n角色：…」纯文本列表。
    """
    try:
        lo = max(0, int(lo))
        hi = max(lo, int(hi))
    except (TypeError, ValueError):
        return {}
    out: dict[int, list[str]] = {}
    i = lo
    while i < hi - 1:
        a = tr[i]
        b = tr[i + 1]
        if not (isinstance(a, dict) and isinstance(b, dict)):
            i += 1
            continue
        if str(a.get("role")) != "audience" or str(b.get("role")) != "character":
            i += 1
            continue
        try:
            bi = int(a.get("beat_index", -1))
        except (TypeError, ValueError):
            i += 1
            continue
        if bi < 0:
            i += 1
            continue
        try:
            bbi = int(b.get("beat_index", -1))
        except (TypeError, ValueError):
            bbi = -1
        if bbi != bi:
            i += 1
            continue
        ua = str(a.get("content") or "").strip()
        rb = str(b.get("content") or "").strip()
        if not ua and not rb:
            i += 2
            continue
        chunk = []
        if ua:
            chunk.append("观众：" + ua[:600] + ("…" if len(ua) > 600 else ""))
        if rb:
            chunk.append("角色：" + rb[:600] + ("…" if len(rb) > 600 else ""))
        out.setdefault(bi, []).append("\n".join(chunk))
        i += 2
    return out


def continuous_narrative_flat(session: Any, beats: list[Beat]) -> str:
    """
    全文连续正文：各场正文依次用 \\n\\n 拼成一条。
    每场内部若出现 Windows 换行 \\r\\n，会先换成单个 \\n：与分页算法、插入偏移共用同一套「字符坐标」，避免换行符多占一个字节导致插偏。
    """
    parts = [(merged_beat_display_text(session, b) or "").strip().replace("\r\n", "\n") for b in beats]
    return "\n\n".join(parts)


def _beat_start_offset_joined(bodies: list[str], bi: int) -> int:
    if bi <= 0:
        return 0
    return len("\n\n".join(bodies[:bi]))


def _channel_insert_offset_at_reading_page_end(
    session: Any,
    beats: list[Beat],
    beat_idx: int,
    chunk_idx: int,
    page_chars: int,
    *,
    full_len: int,
    chunk_char_offset: int | None = None,
) -> int:
    """
    连续合并稿中的字符偏移插入点。
    未提供 chunk_char_offset 时：信道插在「当前阅读页」整页末尾（原行为）。
    提供时：插在该页正文内从页首起的字符偏移处（与阅读页 #beat-body 内点击位置一致；按与分页相同的原文坐标）。
    """
    all_bodies = [(merged_beat_display_text(session, b) or "").strip().replace("\r\n", "\n") for b in beats]
    bi = max(0, min(int(beat_idx), len(all_bodies) - 1))
    ci = max(0, int(chunk_idx))
    t = all_bodies[bi] or ""
    spans = page_raw_spans(t, page_chars)
    if not spans:
        return min(full_len, _beat_start_offset_joined(all_bodies, bi) + len(t))
    cix = min(ci, len(spans) - 1)
    s0, e0 = spans[cix]
    beat_start = _beat_start_offset_joined(all_bodies, bi)
    span_len = max(0, e0 - s0)
    if chunk_char_offset is not None:
        try:
            co = max(0, int(chunk_char_offset))
        except (TypeError, ValueError):
            co = 0
        co = min(co, span_len)
        off = beat_start + s0 + co
    else:
        off = beat_start + e0
    return min(max(0, off), full_len)


def _trust_label_line_for_character(session: Any, character_id: str) -> str:
    from app.trust_levels import trust_label
    from app.trust_state import ensure_trust_state

    cid = str(character_id or "").strip()
    chars = list(getattr(session, "script_characters", None) or [])
    ch: dict[str, Any] | None = None
    for c in chars:
        if isinstance(c, dict) and str(c.get("id") or "").strip() == cid:
            ch = c
            break
    if not ch:
        return "【信任度】档位 3（中立）（未绑定角色档案时按默认）"
    st = ensure_trust_state(session, cid, ch)
    try:
        tl = int(st.get("trust_level", 3))
    except (TypeError, ValueError):
        tl = 3
    lab = trust_label(tl)
    return f"【信任度】档位 {tl}（{lab}）（并稿时刻对当前对象的信任）"


def _format_embedded_channel_turn(
    session: Any,
    aud: dict[str, Any],
    char: dict[str, Any],
    *,
    page_chars: int,
) -> str:
    try:
        bi = int(aud.get("beat_index", 0))
    except (TypeError, ValueError):
        bi = 0
    try:
        ci = int(aud.get("chunk_index", 0))
    except (TypeError, ValueError):
        ci = 0
    cid = str(aud.get("character_id") or "").strip()
    trust_line = _trust_label_line_for_character(session, cid)
    ua = str(aud.get("content") or "").strip()
    rb = str(char.get("content") or "").strip()
    co_raw = aud.get("chunk_char_offset")
    try:
        coi = int(co_raw) if co_raw is not None else None
    except (TypeError, ValueError):
        coi = None
    if coi is not None and coi >= 0:
        loc = (
            f"【阅读位置】连续正文按约每 {page_chars} 字分页（与界面分屏一致）；"
            f"此轮对话发生在第 {bi + 1} 段正文第 {ci + 1} 页内约第 {coi + 1} 字处（观众点击插入点）；"
            f"信道块已插在**该插入点**（连续稿坐标）。\n"
        )
    else:
        loc = (
            f"【阅读位置】连续正文按约每 {page_chars} 字分页（与界面分屏一致）；"
            f"此轮对话发生在第 {bi + 1} 段正文第 {ci + 1} 页；信道块已插在**该页整页末尾**（页内衔接）。\n"
        )
    return (
        loc
        + trust_line
        + "\n观众："
        + ua[:1200]
        + ("…" if len(ua) > 1200 else "")
        + "\n角色："
        + rb[:1200]
        + ("…" if len(rb) > 1200 else "")
    )


def merged_continuous_text_with_embedded_channel(
    session: Any,
    beats: list[Beat],
    transcript_lo: int,
    transcript_hi: int,
) -> str:
    """
    全文连续叙事 + 信道界定符块：**插在对应阅读页整页末尾**（页内位置，非整场附录）。
    transcript 切片内按 audience→character 配对；同一插入点可合并多块。
    """
    page_chars = reading_page_chars()
    tr = list(getattr(session, "transcript", []) or [])
    full = continuous_narrative_flat(session, beats)
    try:
        lo = max(0, int(transcript_lo))
        hi = max(lo, int(transcript_hi))
    except (TypeError, ValueError):
        return full
    inserts: dict[int, list[str]] = {}
    i = lo
    while i < hi - 1:
        a = tr[i]
        b = tr[i + 1]
        if not (isinstance(a, dict) and isinstance(b, dict)):
            i += 1
            continue
        if str(a.get("role")) != "audience" or str(b.get("role")) != "character":
            i += 1
            continue
        try:
            abi = int(a.get("beat_index", 0))
        except (TypeError, ValueError):
            abi = 0
        try:
            aci = int(a.get("chunk_index", 0))
        except (TypeError, ValueError):
            aci = 0
        try:
            bbi = int(b.get("beat_index", 0))
        except (TypeError, ValueError):
            bbi = 0
        if bbi != abi:
            i += 1
            continue
        co_raw = a.get("chunk_char_offset")
        try:
            chunk_char_off = int(co_raw) if co_raw is not None else None
        except (TypeError, ValueError):
            chunk_char_off = None
        off = _channel_insert_offset_at_reading_page_end(
            session, beats, abi, aci, page_chars, full_len=len(full), chunk_char_offset=chunk_char_off
        )
        block = _format_embedded_channel_turn(session, a, b, page_chars=page_chars)
        inserts.setdefault(off, []).append(block)
        i += 2
    if not inserts:
        return full
    out = full
    for off in sorted(inserts.keys(), reverse=True):
        merged_blocks = "\n\n".join(inserts[off])
        plug = f"\n\n{CHANNEL_BLOCK_BEGIN}\n{merged_blocks}\n{CHANNEL_BLOCK_END}\n\n"
        out = out[:off] + plug + out[off:]
    return out


def merged_beats_to_script_text_with_embedded_channel(
    session: Any,
    beat_slice: list[Beat],
    transcript_lo: int,
    transcript_hi: int,
) -> str:
    """
    与 merged_beats_to_script_text 相同，但在各场合并正文之后、按 beat_index 插入
    界定符包裹的信道对话（来自 transcript[transcript_lo:transcript_hi]）。
    """
    tr = list(getattr(session, "transcript", []) or [])
    by_beat = _transcript_slice_turns_by_beat(tr, transcript_lo, transcript_hi)
    parts: list[str] = []
    for b in beat_slice:
        title = (b.title or "").strip() or "正文"
        body = (merged_beat_display_text(session, b) or "").strip()
        base = f"## {title}\n\n{body}".strip()
        extras: list[str] = []
        for turn_text in by_beat.get(int(b.index), []):
            extras.append(f"{CHANNEL_BLOCK_BEGIN}\n{turn_text}\n{CHANNEL_BLOCK_END}")
        if extras:
            parts.append(base + "\n\n" + "\n\n".join(extras))
        else:
            parts.append(base)
    return "\n\n---\n\n".join(parts)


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


def _try_save_merge_api_payload(
    session: Any,
    *,
    kind: str,
    merge_strategy: str | None,
    system_prompt: str,
    user_prompt: str,
    temperature: float,
    timeout: float,
    max_tokens: int,
    extra_meta: dict[str, Any] | None = None,
) -> str | None:
    """
    信道并稿 / 锚点修订调用模型前，把本次请求体写入当前故事线目录，便于离线复现或交给其它 API 解析。
    文件名：merge_api_payload_YYYYMMDD_HHMMSS.json
    """
    from app.storylines import get_active_storyline_disk_folder
    from app.upload_storage import work_directory_from_script_rel

    rel_s = str(getattr(session, "upload_saved_rel_path", None) or "").strip().replace("\\", "/")
    folder = str(get_active_storyline_disk_folder(session) or "").strip()
    if not rel_s or not folder:
        return None
    try:
        wd = work_directory_from_script_rel(_PROJECT_ROOT, rel_s)
    except ValueError:
        return None
    out_dir = wd / folder
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        logger.warning("merge api payload mkdir failed %s: %s", out_dir, e)
        return None
    stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime())
    fname = f"{MERGE_API_PAYLOAD_PREFIX}_{stamp}.json"
    path = out_dir / fname
    meta = {
        "version": 1,
        "kind": kind,
        "created_ts": int(time.time()),
        "merge_strategy": merge_strategy,
        "storyline_disk_folder": folder,
        "upload_saved_rel_path": rel_s,
        "temperature": temperature,
        "timeout_sec": timeout,
        "max_tokens": max_tokens,
        "system_chars": len(system_prompt or ""),
        "user_chars": len(user_prompt or ""),
    }
    if extra_meta:
        meta["extra"] = extra_meta
    doc: dict[str, Any] = {
        "meta": meta,
        "messages": [
            {"role": "system", "content": system_prompt or ""},
            {"role": "user", "content": user_prompt or ""},
        ],
    }
    try:
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as e:
        logger.warning("merge api payload write failed %s: %s", path, e)
        return None
    try:
        return str(path.relative_to(_PROJECT_ROOT))
    except ValueError:
        return str(path)


def revise_script_after_anchor(
    session: Any,
    anchor_beat_index: int | None,
    *,
    dialogue_digest: str = "",
    embed_transcript_range: tuple[int, int] | None = None,
    storyline_batch_merge: bool = False,
    merge_log_strategy: str | None = None,
) -> dict[str, Any]:
    """
    用 DeepSeek 重写「锚点场之后」的正文；锚点及之前原文一字不改拼接回去。
    成功后标记未落笔约定为已落实，并清空 beat_story_overlays（避免旧层盖住新文）。

    信道内容经 embed_transcript_range 插入合并正文（界定符包裹），不再单独附【信道对话摘录】。
    若未传 range 且 dialogue_digest 非空，则退回为 transcript 尾部若干条等价的嵌入范围（兼容旧调用）。
    """
    from app.generation_prompts import merge_system_with_creator_prompts
    from app.llm_deepseek import call_deepseek_chat, deepseek_configured
    from app.parser import parse_script
    from app.session_store import reload_session_script_from_text
    from app.story_flow_pages import refresh_story_flow_pages

    if not deepseek_configured():
        return {"ok": False, "error": "未配置 DeepSeek API，无法执行锚点后修订。"}
    beats = getattr(session, "beats", None) or []
    if not beats:
        return {"ok": False, "error": "当前无场次"}

    tr_list = list(getattr(session, "transcript", []) or [])
    er: tuple[int, int] | None = embed_transcript_range
    if er is None or er[0] >= er[1]:
        if (dialogue_digest or "").strip() and tr_list:
            n = len(tr_list)
            er = (max(0, n - 56), n)
        else:
            er = None
    has_embed = er is not None and er[0] < er[1]
    embed_lo, embed_hi = (int(er[0]), int(er[1])) if has_embed else (0, 0)

    revise_all_from_first_beat = anchor_beat_index == -1
    locked_plain = ""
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
        locked_plain = merged_beats_to_script_text(session, locked)
        locked_text = (
            merged_beats_to_script_text_with_embedded_channel(session, locked, embed_lo, embed_hi)
            if has_embed and locked
            else locked_plain
        )
    anchor_effective = -1 if revise_all_from_first_beat else anchor
    tail_text = (
        merged_beats_to_script_text_with_embedded_channel(session, tail, embed_lo, embed_hi)
        if has_embed and tail
        else merged_beats_to_script_text(session, tail)
    )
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

    batch_tail = ""
    if storyline_batch_merge and has_embed:
        batch_tail = (
            "\n【合并模式·事件链】界定符内的信道块为「自上次并稿以来」新增轮次；更早的对话应已在成稿字面中体现，请勿重复堆砌。"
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

    channel_sys = ""
    if has_embed:
        channel_sys = (
            "成稿中可能在某场正文之后出现界定符包裹的信道原话；含义见用户消息末尾【界定符说明】。"
            "请据此只调整与信道相关的因果与衔接，避免无必要地重写界外成稿。"
        )
    sys_p = (
        "你是长篇剧本编辑，处于「编辑室全知」视角：你同时看到锁定前文与待改后文。"
        "锁定段用的是「观众左侧所见」的合并展示稿（含 VARIANT 与必要时的扩写层），须与玩家阅读体验一致。\n"
        "你的任务是只重写【待改后文】，使其与【锁定前文】情节衔接，并落实【未落笔约定】"
        + (f"；{channel_sys}" if channel_sys else "")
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
    if has_embed:
        user_p += "\n" + _channel_markers_usage_note() + "\n"
    max_toks_budget = min(16384, max(4096, len(tail_text) // 2 + 2048))
    _te, max_toks = effective_llm_max_tokens_and_temperature(
        "article_gen", budget_max_tokens=max_toks_budget
    )
    prompt_excerpt = (tail_for_prompt if len(tail_for_prompt) <= 1200 else tail_for_prompt[:1200] + "…") if tail_for_prompt else ""
    sys_eff = merge_system_with_creator_prompts(sys_p, session)
    payload_rel = _try_save_merge_api_payload(
        session,
        kind="anchor_revise",
        merge_strategy=merge_log_strategy,
        system_prompt=sys_eff,
        user_prompt=user_p,
        temperature=_te,
        timeout=240.0,
        max_tokens=max_toks,
        extra_meta={
            "revise_all_from_first_beat": revise_all_from_first_beat,
            "anchor_beat_index_effective": anchor_effective,
            "storyline_batch_merge": storyline_batch_merge,
            "channel_embed_transcript_range": [embed_lo, embed_hi] if has_embed else None,
            "channel_embedded": has_embed,
            "tail_text_len": len(tail_text),
            "locked_text_len": len(locked_text),
            "tail_prompt_excerpt": prompt_excerpt,
        },
    )

    def _with_payload(d: dict[str, Any]) -> dict[str, Any]:
        if payload_rel:
            return {**d, "merge_api_payload_path": payload_rel}
        return d

    raw = call_deepseek_chat(sys_eff, user_p, timeout=240.0, max_tokens=max_toks, temperature=_te)
    if not raw:
        return _with_payload({"ok": False, "error": "模型未返回内容"})
    tail_new = _strip_md_fence(raw)
    if not tail_new or not tail_new.strip():
        return _with_payload({"ok": False, "error": "模型返回的修订稿为空"})
    try:
        parse_script(tail_new)
    except ValueError as e:
        return _with_payload({"ok": False, "error": f"修订稿无法通过场次解析：{e}"})

    if revise_all_from_first_beat:
        full_script = tail_new.strip()
    else:
        full_script = locked_plain.rstrip() + "\n\n---\n\n" + tail_new.strip()
    try:
        parse_script(full_script)
    except ValueError as e:
        return _with_payload({"ok": False, "error": f"合并稿无法通过场次解析：{e}"})

    session.script_source_text = full_script
    reload_session_script_from_text(session, full_script)
    ns = _ns(session)
    ns["beat_story_overlays"] = {}
    ns["flow_dialogue_branches"] = []
    mark_commitments_applied(session)
    refresh_story_flow_pages(session, use_llm=deepseek_configured())
    from app.narrative_tree_infer import apply_narrative_tree_to_session

    apply_narrative_tree_to_session(session, use_llm=deepseek_configured())
    return _with_payload(
        {
            "ok": True,
            "anchor_beat_index": -1 if revise_all_from_first_beat else anchor,
            "tail_chars": len(tail_new),
            "full_chars": len(full_script),
            "narrative_tree_refreshed": True,
        }
    )


def sync_dialogue_to_script_and_tree(session: Any, anchor_beat_index: int | None) -> dict[str, Any]:
    """将 transcript 尾部嵌入合并正文参与修订（界定符 + 文末说明），重写锚点后正文并刷新剧情树。"""
    tr = list(getattr(session, "transcript", []) or [])
    n = len(tr)
    if n <= 0:
        return revise_script_after_anchor(session, anchor_beat_index)
    lo = max(0, n - 56)
    return revise_script_after_anchor(session, anchor_beat_index, embed_transcript_range=(lo, n))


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
    embed_transcript_range: tuple[int, int] | None = None,
    storyline_batch_merge: bool = False,
    dialogue_soft_start_chunk: int | None = None,
    merge_log_strategy: str | None = None,
) -> dict[str, Any]:
    """整场合并稿：连续正文 + 信道界定符插在对应阅读页末；未落笔约定 → 重写完整剧本（输出仍为 ## 分场格式）。"""
    from app.generation_prompts import merge_system_with_creator_prompts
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
    tr_list = list(getattr(session, "transcript", []) or [])
    er: tuple[int, int] | None = embed_transcript_range
    if er is None or er[0] >= er[1]:
        legacy = (dialogue_digest if dialogue_digest is not None else "").strip()
        if legacy and tr_list:
            n = len(tr_list)
            er = (max(0, n - 56), n)
        elif tr_list:
            n = len(tr_list)
            er = (0, n)
        else:
            er = (0, 0)
    has_embed = er[0] < er[1]
    embed_lo, embed_hi = int(er[0]), int(er[1])
    body = (
        merged_continuous_text_with_embedded_channel(session, beats, embed_lo, embed_hi)
        if has_embed
        else continuous_narrative_flat(session, beats)
    )
    pend = [r for r in get_commitments(session) if not r.get("applied")]
    c_lines = [f"- {str(r.get('text') or '').strip()[:500]}" for r in pend[:20] if str(r.get("text") or "").strip()]
    c_block = "\n".join(c_lines) if c_lines else "（暂无未落笔约定）"
    batch_note = ""
    if storyline_batch_merge and has_embed:
        batch_note = (
            "【合并模式·事件链】界定符内为「自上次并稿以来」新增信道轮次（插在**各轮对应当前页整页末尾**，含信任度）；"
            "更早对话应已在成稿字面中体现，请勿重复堆砌。"
            "在已与锁定事实自洽的前提下，允许**改写因果与结局走向**；勿为回到原作惯性而强行收束。\n"
        )
    channel_sys = ""
    if has_embed:
        channel_sys = (
            "输入侧为**连续正文**（不按场次分段）；界定符插在**该页正文整页末尾**，符内含信任度与位置。"
            "请把符内内容消化进叙事流，不要单独保留成附录段落。"
        )
    sys_p = (
        "你是长篇剧本编辑。下面是观众左侧所见的「连续叙事合并稿」（含 VARIANT 与扩写层展示结果）与未落笔约定。\n"
        + batch_note
        + (channel_sys + "\n" if channel_sys else "")
        + "请输出**全文修订稿**：须使用分场剧本格式（每场以 ## 开头，场之间单独一行 ---）；"
        "将信道后果吸收进叙事口吻；落实未落笔约定。\n"
        "硬性规则：只输出剧本文本；不要 JSON、不要用 Markdown 代码块包裹、不要前言后记。"
    )
    ctx_parts: list[str] = []
    try:
        from app.session_store import knowledge_state_preview_for_api

        ks = knowledge_state_preview_for_api(session)
        if ks:
            try:
                ctx_parts.append("【当前接通角色的认知摘要（knowledge_by_character）】\n" + json.dumps(ks, ensure_ascii=False))
            except (TypeError, ValueError):
                ctx_parts.append("【当前接通角色的认知摘要】\n" + str(ks)[:8000])
    except (ImportError, TypeError, ValueError):
        pass
    try:
        bi_cur = int(getattr(session, "beat_index", 0) or 0)
    except (TypeError, ValueError):
        bi_cur = 0
    nb = len(beats)
    arc_open = True
    try:
        from app.storylines import get_story_arc_meta

        arc_open = bool(get_story_arc_meta(session).get("arc_open", True))
    except (ImportError, TypeError, ValueError):
        pass
    ctx_parts.append(
        f"【叙事进度】当前阅读场次索引（0 起）{bi_cur}，全文共 {nb} 场；本线弧仍开放创作={'是' if arc_open else '否（已定稿）'}。"
    )
    ctx_block = "\n\n".join(ctx_parts) if ctx_parts else ""

    user_p = (
        f"【当前连续叙事合并稿（输入不分场、正文不截断；输出须分场）】\n{body}\n\n"
        + (ctx_block + "\n\n" if ctx_block else "")
        + f"【未落笔约定】\n{c_block}\n"
    )
    if has_embed:
        user_p += "\n" + _channel_markers_usage_note() + "\n"
    try:
        ch0 = int(dialogue_soft_start_chunk) if dialogue_soft_start_chunk is not None else None
    except (TypeError, ValueError):
        ch0 = None
    if ch0 is not None and ch0 >= 0:
        _pc = reading_page_chars()
        user_p += (
            f"\n【对话起始阅读位置】观众在本线**首次**开口时，左侧叙写约位于第 {ch0 + 1} 屏"
            f"（按约每 {_pc} 字一屏计）。请**尽量保留该屏及以前**与对话无冲突的成稿字面，"
            "自该戏剧节点之后落实对话后果；避免无必要地全盘另起炉灶或重造无关场景。\n"
        )
    max_toks_budget = min(131072, max(16384, len(body) // 2 + 8192))
    _te, mt_preset = effective_llm_max_tokens_and_temperature(
        "article_gen", budget_max_tokens=max_toks_budget
    )
    # 并稿须一次输出全书：在预设上限之上采纳代码预算（仍受 API 侧硬上限约束）
    max_toks = max(int(mt_preset), min(131072, int(max_toks_budget)))
    prompt_excerpt = body if len(body) <= 2000 else body[:2000] + "…"
    sys_eff = merge_system_with_creator_prompts(sys_p, session)
    payload_rel = _try_save_merge_api_payload(
        session,
        kind="full_revise",
        merge_strategy=merge_log_strategy,
        system_prompt=sys_eff,
        user_prompt=user_p,
        temperature=_te,
        timeout=900.0,
        max_tokens=max_toks,
        extra_meta={
            "storyline_batch_merge": storyline_batch_merge,
            "dialogue_soft_start_chunk": ch0,
            "merged_body_chars": len(body),
            "channel_embed_transcript_range": [embed_lo, embed_hi] if has_embed else None,
            "channel_embedded": has_embed,
            "merged_prompt_excerpt": prompt_excerpt,
        },
    )

    def _with_payload(d: dict[str, Any]) -> dict[str, Any]:
        if payload_rel:
            return {**d, "merge_api_payload_path": payload_rel}
        return d

    raw = call_deepseek_chat(
        sys_eff,
        user_p,
        timeout=900.0,
        max_tokens=max_toks,
        temperature=_te,
    )
    if not raw:
        return _with_payload({"ok": False, "error": "模型未返回内容"})
    full_new = _strip_md_fence(raw)
    if not full_new.strip():
        return _with_payload({"ok": False, "error": "模型返回的修订稿为空"})
    try:
        parse_script(full_new)
    except ValueError as e:
        return _with_payload({"ok": False, "error": f"修订稿无法通过场次解析：{e}"})
    session.script_source_text = full_new
    reload_session_script_from_text(session, full_new)
    ns = _ns(session)
    ns["beat_story_overlays"] = {}
    ns["flow_dialogue_branches"] = []
    mark_commitments_applied(session)
    refresh_story_flow_pages(session, use_llm=deepseek_configured())
    apply_narrative_tree_to_session(session, use_llm=deepseek_configured())
    return _with_payload(
        {
            "ok": True,
            "mode": "full_script",
            "full_chars": len(full_new),
            "narrative_tree_refreshed": True,
        }
    )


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
MERGE_UNDO_SNAPSHOT_KEY = "storyline_merge_undo_snapshot"


def _clear_merge_undo_snapshot(session: Any) -> None:
    _ns(session).pop(MERGE_UNDO_SNAPSHOT_KEY, None)


def _capture_storyline_merge_undo_snapshot(session: Any) -> None:
    """在调用模型并稿前抓取成稿与并入游标等，供「撤销上次并稿」恢复。"""
    ns = _ns(session)
    try:
        mtu = max(0, int(ns.get(STORYLINE_MERGE_UPTO_KEY, 0) or 0))
    except (TypeError, ValueError):
        mtu = 0
    ns[MERGE_UNDO_SNAPSHOT_KEY] = {
        "v": 1,
        "script_source_text": str(getattr(session, "script_source_text") or ""),
        "storyline_merge_transcript_upto": mtu,
        "plot_commitments": copy.deepcopy(get_commitments(session)),
        "beat_story_overlays": copy.deepcopy(ns.get("beat_story_overlays") or {}),
        "flow_dialogue_branches": copy.deepcopy(ns.get("flow_dialogue_branches") or []),
    }


def undo_last_storyline_merge_to_script(session: Any) -> dict[str, Any]:
    """恢复上一次「信道并稿」成功前的成稿与并入游标（单步撤销；不删除 transcript）。"""
    from app.llm_deepseek import deepseek_configured
    from app.narrative_tree_infer import apply_narrative_tree_to_session
    from app.session_store import reload_session_script_from_text
    from app.story_flow_pages import refresh_story_flow_pages
    from app.storylines import get_active_storyline_id, is_active_storyline_baseline

    if not get_active_storyline_id(session):
        return {"ok": False, "error": "请先选中一条故事线。"}
    if is_active_storyline_baseline(session):
        return {"ok": False, "error": "对照线不可撤销并稿。"}
    ns = _ns(session)
    snap = ns.get(MERGE_UNDO_SNAPSHOT_KEY)
    if not isinstance(snap, dict) or int(snap.get("v") or 0) != 1:
        return {"ok": False, "error": "没有可撤销的上一次并稿。"}
    script = str(snap.get("script_source_text") or "").strip()
    if not script:
        return {"ok": False, "error": "撤销快照无效。"}
    try:
        mtu = max(0, int(snap.get("storyline_merge_transcript_upto", 0) or 0))
    except (TypeError, ValueError):
        mtu = 0
    pc = snap.get("plot_commitments")
    if not isinstance(pc, list):
        pc = []
    ns[PLOT_COMMITMENTS_KEY] = copy.deepcopy(pc)
    ns["beat_story_overlays"] = copy.deepcopy(snap.get("beat_story_overlays") or {})
    ns["flow_dialogue_branches"] = copy.deepcopy(snap.get("flow_dialogue_branches") or [])
    ns[STORYLINE_MERGE_UPTO_KEY] = mtu
    session.script_source_text = script
    reload_session_script_from_text(session, script)
    ns.pop(MERGE_UNDO_SNAPSHOT_KEY, None)
    refresh_story_flow_pages(session, use_llm=deepseek_configured())
    apply_narrative_tree_to_session(session, use_llm=deepseek_configured())
    return {"ok": True, "restored_merge_transcript_upto": mtu}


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

    ns_pre = _ns(session)
    prev_undo = ns_pre.get(MERGE_UNDO_SNAPSHOT_KEY)
    prev_undo_ok = isinstance(prev_undo, dict) and int(prev_undo.get("v") or 0) == 1
    _capture_storyline_merge_undo_snapshot(session)

    first_chunk = _first_audience_chunk_in_transcript_slice(session, upto, n)
    res = revise_full_merged_script_with_dialogue(
        session,
        embed_transcript_range=(upto, n),
        storyline_batch_merge=True,
        dialogue_soft_start_chunk=first_chunk if first_chunk is not None else 0,
        merge_log_strategy="continuous_page_bottom_embed",
    )
    if isinstance(res, dict):
        res["merge_strategy"] = "continuous_page_bottom_embed"
        res["merge_dialogue_start_chunk"] = first_chunk if first_chunk is not None else 0
    if not isinstance(res, dict) or not res.get("ok"):
        if prev_undo_ok:
            _ns(session)[MERGE_UNDO_SNAPSHOT_KEY] = copy.deepcopy(prev_undo)
        else:
            _clear_merge_undo_snapshot(session)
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
    ns = _ns(session)
    snap = ns.get(MERGE_UNDO_SNAPSHOT_KEY)
    undo_ok = (
        isinstance(snap, dict)
        and int(snap.get("v") or 0) == 1
        and bool(str(snap.get("script_source_text") or "").strip())
    )
    return {
        "plot_commitments_pending_count": len(pending),
        "revision_anchor_explicit": get_explicit_revision_anchor(session),
        "revision_anchor_effective": eff,
        "revision_anchor_current_beat": cur,
        "revision_anchor_total_beats": total,
        "storyline_merge_undo_available": undo_ok,
    }


def suggest_commitment_text(session: Any) -> dict[str, Any]:
    """根据最近对话生成一条可保存的约定摘要（需 DeepSeek）。"""
    from app.llm_deepseek import call_deepseek_chat_with_creator_constraints, deepseek_configured, parse_llm_json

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
    _te, _mt = effective_llm_max_tokens_and_temperature("clue_flow", budget_max_tokens=220)
    raw = call_deepseek_chat_with_creator_constraints(
        sys_p,
        f"【最近对话】\n{digest[:8000]}\n",
        session,
        timeout=45.0,
        max_tokens=_mt,
        temperature=_te,
    )
    pm = parse_llm_json(raw) if raw else None
    if not isinstance(pm, dict):
        return {"ok": False, "error": "无法解析模型输出"}
    sug = pm.get("suggested")
    if sug is None or (isinstance(sug, str) and not sug.strip()):
        return {"ok": True, "suggested": None, "reason": str(pm.get("reason") or "").strip()[:200]}
    return {"ok": True, "suggested": str(sug).strip()[:200], "reason": str(pm.get("reason") or "").strip()[:120]}
