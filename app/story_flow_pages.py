"""按正文分页（默认约 400 字/页，可由 READING_PAGE_CHARS 调整），供阅读与流程图节点对齐。

流程图（use_llm=True）：**单次** DeepSeek——在尽量完整的【全文正文】上先生成 **clue_vein（仅因果链文案）**，
再生成与分页对齐的 **summaries**；前端用 summaries 拼 Mermaid，调查区只展示与流程图对齐的因果链。"""

from __future__ import annotations

import re
from typing import Any

from app.deepseek_settings_store import effective_llm_max_tokens_and_temperature
from app.llm_deepseek import call_deepseek_chat_with_creator_constraints, deepseek_configured, parse_llm_json
from app.narrative_engine import render_beat_body
from app.parser import Beat
from app.reading_settings import reading_page_chars
from app.session_store import has_audience_dialogue
from app.text_paging import split_text_into_pages

# 单次入模正文上限（超出则头尾节选）；已放宽以尽量整书入模，仍受 API 硬限制
_FLOW_FULL_SCRIPT_MAX_CHARS = 2_000_000

_DIALOGUE_ARC_SYSTEM = """你是叙事结构编辑。观众刚在剧本某一「分页锚点」处与角色发生了对话；请为**流程图**写**恰好一个**节点文案（不是改写剧本正文）：用一句话概括「观众这句话促使角色做出的**那一种**改变或抉择倾向」——重在**变**（例如改走捷径、改信某人、暂缓行动等），勿写成长链。
硬性要求：
1. 只输出一行 JSON 对象，不要 Markdown，不要其它文字。
2. 格式严格为：{"nodes":[{"label":"不超过24字"}]}，且 **nodes 长度必须为 1**。
3. 该 label 须紧扣观众话与角色**当下回应**中的**可执行改变**（勿复述观众原句）；可暗示更好或更坏的余波，但不要排多步剧情。
4. 勿引入剧本人物表以外的重要新人名；勿编造与全文脉络明显矛盾的硬情节。
5. 这是**当前故事线**上的一条记录：多次对话会各自挂一条简单节点，共同累积成线索脉络。"""

_FULL_FLOW_SUMMARY_SYSTEM = """你是剧本结构编辑。你会收到【完整正文】（或仅在过长时头尾节选+省略说明）以及【阅读页序列表】。

目标：为**线索流程图**生成节点文案；调查笔记区只展示与流程图一致的情节链，不写综述散文。

规则：
1. 输出**唯一**一个 JSON 对象，不要 Markdown 代码块，不要其它文字。
2. 格式严格为：{"clue_vein":"……","summaries":["摘要0","摘要1",...]}
3. **clue_vein**（仅因果链，供文字区与流程图对齐）：**只写一条**用「→」或「->」串联的关键情节链（谁在何时做了什么、出现了什么物证/转折）；一句一节，连贯覆盖主线悬念推进。**禁止**单独撰写「主线：」「副线：」「悬念与伏笔：」等大段综述；**禁止**结尾主题升华句（如「全文围绕……友谊」）。正文极短则从简，但仍须为箭头链。勿编造未出现的关键情节或人物。
4. **summaries**：长度必须与阅读页总数完全一致，下标 i 对应序列表第 i 行；每条不超过 22 字，且必须与即将绘制的流程图节点语义一致——**只写可画成框外事推进或线索物件**（动作、发现、对峙、抉择）；**禁止**整页仅用内心情绪、抽象勇气或友谊主题句概括；勿只抄页首无关句。
5. 禁止「（剧中人）」「（旁白）」等括注；每条摘要只承接前文已发生内容。"""


def _extract_causal_chain_clue_vein(text: str) -> str:
    """
    调查笔记只保留与流程图一致的「因果链」：兼容旧模型输出的「因果链：…」包裹格式，
    去掉主线/副线/悬念综述与主题尾巴。
    """
    s = (text or "").strip()
    if not s:
        return ""
    m = re.search(r"因果链\s*[：:]\s*", s)
    if m:
        t = s[m.end() :].strip()
        for cut in (
            "全文围绕",
            "全文主旨",
            "主题思想",
            "主题：",
            "\n\n主线",
            "\n\n副线",
            "\n\n悬念",
            "\n悬念与伏笔",
        ):
            i = t.find(cut)
            if i >= 0:
                t = t[:i].strip()
        return t.strip().rstrip("。").strip()
    if "→" in s or "->" in s:
        lines = [ln.strip() for ln in s.splitlines() if "→" in ln or "->" in ln]
        if lines:
            return "\n".join(lines).strip()
        return s
    return ""


def _clean_summary_for_display(s: str, max_len: int = 28) -> str:
    """去掉流程图/列表中易干扰阅读的括注与杂字符。"""
    t = (s or "").strip()
    for noise in (
        "（剧中人）",
        "(剧中人)",
        "（旁白）",
        "(旁白)",
        "（画外音）",
    ):
        t = t.replace(noise, "")
    t = " ".join(t.split())
    if max_len > 0 and len(t) > max_len:
        t = t[: max_len - 1] + "…"
    return t


def _assembled_script_for_session(session: Any) -> str:
    """与分页同源：已渲染 VARIANT 的正文拼接，供摘要模型建立全文语境。"""
    beats: list[Beat] = list(getattr(session, "beats", []) or [])
    st = {"audience_trusted": getattr(session, "audience_trusted", None)}
    if beats:
        parts: list[str] = []
        for b in beats:
            body = render_beat_body(b.body or "", st)
            title = (getattr(b, "title", None) or "").strip() or "正文"
            parts.append(f"## {title}\n\n{body}")
        return "\n\n---\n\n".join(parts).strip()
    return (getattr(session, "script_source_text", None) or "").strip()


def _beats_outline_lines(beats: list[Beat], max_lines: int = 48) -> str:
    if not beats:
        return ""
    lines: list[str] = []
    for b in beats[:max_lines]:
        t = (getattr(b, "title", None) or "").strip() or "正文"
        lines.append(f"- {t}")
    if len(beats) > max_lines:
        lines.append(f"- …共 {len(beats)} 段标题已截断…")
    return "【标题】\n" + "\n".join(lines)


def _global_context_block(session: Any, *, head_chars: int = 5200, tail_chars: int = 3600) -> str:
    """
    供 LLM 建立「全文一盘棋」语境：目录 + 正文头尾节选（过长则注明中段省略字数）。
    长度上限避免单次请求过大；与批次内各页 excerpt 互补。
    """
    beats: list[Beat] = list(getattr(session, "beats", []) or [])
    full = _assembled_script_for_session(session)
    if not full:
        return ""
    outline = _beats_outline_lines(beats)
    budget = head_chars + tail_chars + 120
    if len(full) <= budget:
        body = full
    else:
        omit = len(full) - head_chars - tail_chars
        if omit < 0:
            body = full
        else:
            body = (
                full[:head_chars]
                + f"\n\n……（全文此处省略约 {omit} 字；请结合已给头尾与上文脉络推断中段情节，勿编造具体未展示内容）……\n\n"
                + full[-tail_chars:]
            )
    parts = [outline] if outline else []
    parts.append("【全文正文节选·用于统一理解】\n" + body)
    return "\n\n".join(parts).strip()


def _full_script_block_for_flow_summary(session: Any) -> str:
    """流程图单次摘要：尽量塞入全稿；过长则头尾节选（与阅读页锚点表配合）。"""
    full = _assembled_script_for_session(session)
    if not full:
        return ""
    cap = _FLOW_FULL_SCRIPT_MAX_CHARS
    if len(full) <= cap:
        return full
    mid = 140
    half = (cap - mid) // 2
    head = half
    tail = half
    omit = len(full) - head - tail
    return (
        full[:head]
        + f"\n\n……（正文此处省略约 {omit} 字；写摘要须基于已展示头尾与整体脉络，勿编造未展示细节）……\n\n"
        + full[-tail:]
    )


def _first_sentence_tease(text: str, max_len: int = 52) -> str:
    """本地无 DeepSeek 时：从正文取首句可读梗概。"""
    raw = (text or "").replace("\r\n", "\n").strip()
    if not raw:
        return ""
    for noise in ("（剧中人）", "(剧中人)", "（旁白）", "(旁白)"):
        raw = raw.replace(noise, "")
    raw = " ".join(raw.split())
    ends: list[int] = []
    for sep in ("。", "！", "？"):
        p = raw.find(sep)
        if p >= 8:
            ends.append(p + 1)
    pn = raw.find("\n")
    if pn >= 8:
        ends.append(pn)
    if ends:
        cut = min(ends)
        seg = raw[:cut].strip()
    else:
        seg = raw[:max_len].strip()
    seg = _clean_summary_for_display(seg, max_len=0)
    if len(seg) > max_len:
        seg = seg[: max_len - 1] + "…"
    return seg


def _compute_pages_raw(session: Any) -> list[dict[str, Any]]:
    st = {"audience_trusted": getattr(session, "audience_trusted", None)}
    beats: list[Beat] = list(getattr(session, "beats", []) or [])
    pc = reading_page_chars()
    out: list[dict[str, Any]] = []
    for b in beats:
        body = render_beat_body(b.body or "", st)
        chunks = split_text_into_pages(body, pc)
        for ci, ch in enumerate(chunks):
            one = ch.replace("\n", " ").strip()
            sn = one[:100] + ("…" if len(one) > 100 else "")
            excerpt = ch[:380].replace("\r\n", "\n")
            out.append(
                {
                    "id": f"bp{b.index}_{ci}",
                    "beat_index": int(b.index),
                    "chunk_index": int(ci),
                    "summary": "",
                    "snippet": sn,
                    "excerpt": excerpt,
                    "char_len": len(ch),
                }
            )
    return out


def _heuristic_summaries(pages: list[dict[str, Any]]) -> None:
    for off, p in enumerate(pages):
        ex = str(p.get("excerpt") or p.get("snippet") or "")
        tease = _first_sentence_tease(ex, 52)
        p["summary"] = tease if tease else f"第{off + 1}段"


def _summarize_pages_llm_fixed(pages: list[dict[str, Any]], session: Any = None) -> str | None:
    """单次 API：全文（或头尾节选）+ 阅读页序列表 → 全文 clue_vein + 与页数等长的 summaries。返回 clue_vein 或 None。"""
    if not pages:
        return None
    if not deepseek_configured():
        _heuristic_summaries(pages)
        return None
    if session is None:
        _heuristic_summaries(pages)
        return None

    script_block = _full_script_block_for_flow_summary(session)
    if not script_block.strip():
        _heuristic_summaries(pages)
        return None

    trust_hint = ""
    from app.session_store import get_char_dict
    from app.trust_state import ensure_trust_state

    cid = str(getattr(session, "selected_character_id", "") or "")
    ch = get_char_dict(session, cid)
    if ch:
        from app.trust_levels import trust_label
        from app.trust_narrative_tone import trust_level_from_state

        st0 = ensure_trust_state(session, cid, ch)
        tl = trust_level_from_state(st0)
        trust_hint = (
            f"【氛围参考】当前角色对观众信任度：**{tl}/5（{trust_label(tl)}）**。"
            "摘要用词可略冷/略暖以呼应，但不得改写每页客观剧情。\n\n"
        )

    n = len(pages)
    row_lines: list[str] = []
    for i, p in enumerate(pages):
        ex = str(p.get("excerpt") or p.get("snippet") or "").replace("\r", " ").strip()
        anchor = ex[:72] + ("…" if len(ex) > 72 else "")
        row_lines.append(f"{i}\t{p.get('beat_index')}\t{p.get('chunk_index')}\t{anchor}")

    user = (
        trust_hint
        + "【完整正文】\n"
        + script_block
        + "\n\n【阅读页序列表】共 "
        + str(n)
        + " 页。每行：序号\\t场索引\\t屏索引\\t该页正文开头片段（与上方全文对位）。"
        + " 输出 JSON 须同时含 clue_vein 与 summaries；summaries[i] 必须严格对应序号 i。\n"
        + "\n".join(row_lines)
    )

    budget = min(131_072, max(8_000, n * 96 + 12_000 + min(len(script_block) // 4, 48_000)))
    _te, mt_preset = effective_llm_max_tokens_and_temperature("clue_flow", budget_max_tokens=budget)
    max_toks = max(int(mt_preset), min(131_072, int(budget)))
    raw = call_deepseek_chat_with_creator_constraints(
        _FULL_FLOW_SUMMARY_SYSTEM,
        user,
        session,
        timeout=600.0,
        max_tokens=max_toks,
        temperature=_te,
    )
    parsed = parse_llm_json(raw) if raw else None
    clue_vein_out: str | None = None
    summaries: list[str] = []
    if isinstance(parsed, dict):
        cv = parsed.get("clue_vein")
        if isinstance(cv, str) and cv.strip():
            extracted = _extract_causal_chain_clue_vein(cv.strip())
            clue_vein_out = extracted if extracted else None
        arr = parsed.get("summaries")
        if isinstance(arr, list):
            summaries = [str(x).strip() for x in arr]
    summaries = summaries[:n]
    while len(summaries) < n:
        summaries.append("")

    for i, p in enumerate(pages):
        s = summaries[i] if i < len(summaries) else ""
        if s:
            p["summary"] = _clean_summary_for_display(s[:28], max_len=28)
        else:
            ex = str(p.get("excerpt") or p.get("snippet") or "")
            tease = _first_sentence_tease(ex, 52)
            p["summary"] = tease if tease else f"第{i + 1}段"

    return clue_vein_out


def refresh_story_flow_pages(session: Any, *, use_llm: bool = False) -> None:
    """
    写入 narrative_state.flow_pages；use_llm=True 时单次 DeepSeek：全文线索脉络 clue_vein + 各阅读页 summaries（供流程图）。
    保留仍有效的 flow_dialogue_branches（from_page_id 仍存在于新分页中）。
    """
    pages = _compute_pages_raw(session)
    ns = getattr(session, "narrative_state", None)
    if not isinstance(ns, dict):
        ns = {}
        session.narrative_state = ns
    old_branches = ns.get("flow_dialogue_branches")
    old_list = old_branches if isinstance(old_branches, list) else []
    if not has_audience_dialogue(session):
        kept: list[dict[str, Any]] = []
    else:
        new_ids = {str(p["id"]) for p in pages}
        kept = [b for b in old_list if isinstance(b, dict) and str(b.get("from_page_id") or "") in new_ids]
    clue_vein: str | None = None
    if use_llm:
        clue_vein = _summarize_pages_llm_fixed(pages, session)
    else:
        _heuristic_summaries(pages)
    ns["flow_pages"] = pages
    ns["flow_dialogue_branches"] = kept
    if clue_vein:
        ns["flow_clue_vein"] = clue_vein
    else:
        ns.pop("flow_clue_vein", None)
    ns["flow_pages_meta"] = {
        "page_chars": reading_page_chars(),
        "summaries_source": (
            "deepseek_fulltext_clue_vein"
            if use_llm and deepseek_configured() and clue_vein
            else "deepseek_fulltext_once"
            if use_llm and deepseek_configured()
            else "local"
        ),
        "page_count": len(pages),
        "clue_vein_present": bool(clue_vein),
    }


def append_dialogue_flow_branch(
    session: Any,
    *,
    beat_index: int,
    chunk_index: int,
    user_text: str,
    label_hint: str,
) -> None:
    """在当前页发送观众消息后，挂一条流程图支线记录。"""
    ns = getattr(session, "narrative_state", None)
    if not isinstance(ns, dict):
        ns = {}
        session.narrative_state = ns
    pages = ns.get("flow_pages")
    if not isinstance(pages, list) or not pages:
        return
    pid = f"bp{int(beat_index)}_{int(chunk_index)}"
    if not any(str(p.get("id")) == pid for p in pages if isinstance(p, dict)):
        return
    lab = (label_hint or "观众对话").strip()[:40] or "观众对话"
    branches = ns.setdefault("flow_dialogue_branches", [])
    if not isinstance(branches, list):
        branches = []
        ns["flow_dialogue_branches"] = branches
    page_excerpt = ""
    for p in pages:
        if isinstance(p, dict) and str(p.get("id")) == pid:
            page_excerpt = str(p.get("excerpt") or p.get("snippet") or "")[:480]
            break
    branches.append(
        {
            "from_page_id": pid,
            "beat_index": int(beat_index),
            "chunk_index": int(chunk_index),
            "label": lab,
            "preview": (user_text or "").strip()[:80],
            "page_excerpt": page_excerpt,
        }
    )


def _parse_dialogue_arc_nodes(parsed: dict[str, Any] | None) -> list[dict[str, Any]] | None:
    if not isinstance(parsed, dict):
        return None
    arr = parsed.get("nodes")
    if not isinstance(arr, list) or len(arr) < 1:
        return None
    x0 = arr[0]
    if isinstance(x0, dict):
        lab = _clean_summary_for_display(str(x0.get("label") or "").strip(), max_len=26)
    else:
        lab = _clean_summary_for_display(str(x0).strip(), max_len=26)
    if len(lab) < 2:
        return None
    return [{"label": lab, "is_end": True}]


def fallback_dialogue_arc_nodes(branch: dict[str, Any]) -> list[dict[str, Any]]:
    """单框保底：观众促变的一句话（与复杂多步弧解耦）。"""
    pv = str(branch.get("preview") or "").strip()
    raw = str(branch.get("label") or pv or "观众对话").strip()
    core = _clean_summary_for_display((pv or raw)[:28], max_len=26) if (pv or raw) else "观众一言"
    return [{"label": _clean_summary_for_display(f"促变：{core}", max_len=28), "is_end": True}]


def enrich_last_dialogue_branch_arc(
    session: Any,
    *,
    user_text: str,
    character_reply: str,
    beat_title: str,
) -> None:
    """为末条观众支线补 path_nodes：优先 DeepSeek；失败或未配置 API 时用规则占位弧。"""
    ns = getattr(session, "narrative_state", None)
    if not isinstance(ns, dict):
        return
    branches = ns.get("flow_dialogue_branches")
    if not isinstance(branches, list) or not branches:
        return
    last = branches[-1]
    if not isinstance(last, dict):
        return
    if last.get("path_nodes"):
        return
    arc_src: str | None = None
    if deepseek_configured():
        ctx = _global_context_block(session, head_chars=2200, tail_chars=2200)
        excerpt = str(last.get("page_excerpt") or "")[:420]
        ut = (user_text or "").strip()[:400]
        rep = (character_reply or "").strip()[:420]
        user = (
            f"【正文标题】{beat_title}\n\n"
            f"【分页锚点正文摘录】\n{excerpt or '（略）'}\n\n"
            f"【观众原话】\n{ut}\n\n"
            f"【角色回应】\n{rep or '（略）'}\n\n"
            f"【全文脉络节选·写节点前须扫一眼】\n{(ctx or '（无）')[:4200]}\n\n"
            "【支线意图】输出**恰好一个**流程图节点：概括本句观众话促使角色做出的**单一改变**（重在变）。不要输出多步节点链。"
        )
        _te, _mt = effective_llm_max_tokens_and_temperature("clue_flow", budget_max_tokens=220)
        raw = call_deepseek_chat_with_creator_constraints(
            _DIALOGUE_ARC_SYSTEM,
            user,
            session,
            timeout=55.0,
            max_tokens=_mt,
            temperature=_te,
        )
        parsed = parse_llm_json(raw) if raw else None
        nodes = _parse_dialogue_arc_nodes(parsed)
        if nodes:
            last["path_nodes"] = nodes
            arc_src = "deepseek"
    if not last.get("path_nodes"):
        last["path_nodes"] = fallback_dialogue_arc_nodes(last)
        arc_src = arc_src or "fallback_rules"
    if arc_src:
        last["path_arc_source"] = arc_src
