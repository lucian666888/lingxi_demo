"""按场次正文分页（约 400 字/页），DeepSeek 生成每页摘要，供流程图展示。"""

from __future__ import annotations

from typing import Any

from app.llm_deepseek import call_deepseek_chat, deepseek_configured, parse_llm_json
from app.narrative_engine import render_beat_body
from app.parser import Beat
from app.session_store import has_audience_dialogue
from app.text_paging import split_text_into_pages

PAGE_CHARS = 400

_DIALOGUE_ARC_SYSTEM = """你是叙事结构编辑。观众刚在剧本某一「分页锚点」处与角色发生了对话；请为**流程图**写**恰好一个**节点文案（不是改写剧本正文）：用一句话概括「观众这句话促使角色做出的**那一种**改变或抉择倾向」——重在**变**（例如改走捷径、改信某人、暂缓行动等），勿写成长链。
硬性要求：
1. 只输出一行 JSON 对象，不要 Markdown，不要其它文字。
2. 格式严格为：{"nodes":[{"label":"不超过24字"}]}，且 **nodes 长度必须为 1**。
3. 该 label 须紧扣观众话与角色当场回应中的**可执行改变**（勿复述观众原句）；可暗示更好或更坏的余波，但不要排多步剧情。
4. 勿引入剧本人物表以外的重要新人名；勿编造与全文脉络明显矛盾的硬情节。
5. 这是**当前故事线**上的一条记录：同一故事线里跨多场、多句对话会各自挂一条简单节点，共同累积成「新故事」的线索脉络。"""

_SUMMARY_SYSTEM = """你是剧本编辑。你会先看到「全文脉络」（场次目录 + 正文节选/全貌），再看到本批待摘要的各「页」正文（每页约400字内）。
请先结合全文统一理解故事主线、人物关系与前后因果，再为**本批每一页**各写一句「剧情梗概」（不超过 22 个字）：
- 概括该页在**整体叙事**中的推进（本页新信息、冲突或转折），避免只凭该页片段断章取义；
- 与前后情节指称一致，勿编造全文未出现的设定；
- 禁止照搬该页开头的句式凑字数；禁止写成舞台指示独占一句；
- 禁止「（剧中人）」「（旁白）」等括注；人物只写姓名。
只输出一个 JSON 对象，不要 Markdown 代码块，不要其它文字。格式严格为：
{"summaries":["摘要1","摘要2",...]}
其中 summaries 数组长度必须与输入的页数完全一致。"""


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
    """与分页同源：已渲染 VARIANT 的整场正文拼接，供摘要模型建立全文语境。"""
    beats: list[Beat] = list(getattr(session, "beats", []) or [])
    st = {"audience_trusted": getattr(session, "audience_trusted", None)}
    if beats:
        parts: list[str] = []
        for b in beats:
            body = render_beat_body(b.body or "", st)
            title = (getattr(b, "title", None) or "").strip() or f"第{int(b.index) + 1}场"
            parts.append(f"## {title}\n\n{body}")
        return "\n\n---\n\n".join(parts).strip()
    return (getattr(session, "script_source_text", None) or "").strip()


def _beats_outline_lines(beats: list[Beat], max_lines: int = 48) -> str:
    if not beats:
        return ""
    lines: list[str] = []
    for b in beats[:max_lines]:
        t = (getattr(b, "title", None) or "").strip() or f"第{int(b.index) + 1}场"
        lines.append(f"- 第{int(b.index) + 1}场：{t}")
    if len(beats) > max_lines:
        lines.append(f"- …共 {len(beats)} 场，目录已截断…")
    return "【场次目录】\n" + "\n".join(lines)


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
                + f"\n\n……（全文此处省略约 {omit} 字；请结合已给头尾与场次目录推断中段脉络，勿编造具体未展示情节）……\n\n"
                + full[-tail_chars:]
            )
    parts = [outline] if outline else []
    parts.append("【全文正文节选·用于统一理解】\n" + body)
    return "\n\n".join(parts).strip()


def _first_sentence_tease(text: str, max_len: int = 52) -> str:
    """本地无 DeepSeek 时：从正文取首句可读梗概，避免列表只剩「第几场」。"""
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
    out: list[dict[str, Any]] = []
    for b in beats:
        body = render_beat_body(b.body or "", st)
        chunks = split_text_into_pages(body, PAGE_CHARS)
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
    for p in pages:
        bi = int(p.get("beat_index", 0))
        ci = int(p.get("chunk_index", 0))
        ex = str(p.get("excerpt") or p.get("snippet") or "")
        tease = _first_sentence_tease(ex, 52)
        p["summary"] = tease if tease else f"第{bi + 1}场·第{ci + 1}屏"


def _summarize_pages_llm_fixed(pages: list[dict[str, Any]], session: Any = None) -> None:
    if not pages:
        return
    if not deepseek_configured():
        _heuristic_summaries(pages)
        return
    global_preface = ""
    if session is not None:
        global_preface = _global_context_block(session)
    batch = 24
    summaries: list[str] = []
    for off in range(0, len(pages), batch):
        chunk = pages[off : off + batch]
        lines = []
        for j, p in enumerate(chunk):
            ex = str(p.get("excerpt") or p.get("snippet") or "")[:360]
            lines.append(f"[页{off + j}] {ex}")
        trust_hint = ""
        if session is not None:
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
        global_block = (
            ("【以下为全文脉络·写摘要前必须先读】\n" + global_preface + "\n\n---\n\n")
            if global_preface
            else ""
        )
        user = (
            global_block
            + trust_hint
            + "以下为**本批**须按序各写一句梗概的页（共 "
            + str(len(chunk))
            + " 页）。页码为全书连续序号，请结合上文全文脉络判断每页在整体故事中的作用：\n"
            + "\n".join(lines)
        )
        raw = call_deepseek_chat(
            _SUMMARY_SYSTEM,
            user,
            timeout=100.0,
            max_tokens=1600,
            temperature=0.2,
        )
        parsed = parse_llm_json(raw) if raw else None
        part: list[str] = []
        if isinstance(parsed, dict):
            arr = parsed.get("summaries")
            if isinstance(arr, list):
                raw_parts = [str(x).strip() for x in arr]
                part = raw_parts[: len(chunk)]
        while len(part) < len(chunk):
            part.append("（摘要略）")
        part = part[: len(chunk)]
        cleaned_part = [_clean_summary_for_display(str(x).strip()[:24], max_len=28) for x in part]
        summaries.extend(cleaned_part)
    for i, p in enumerate(pages):
        if i < len(summaries) and summaries[i]:
            p["summary"] = _clean_summary_for_display(str(summaries[i])[:28], max_len=28)
        else:
            bi = int(p.get("beat_index", 0))
            ci = int(p.get("chunk_index", 0))
            ex = str(p.get("excerpt") or p.get("snippet") or "")
            tease = _first_sentence_tease(ex, 52)
            p["summary"] = tease if tease else f"第{bi + 1}场·第{ci + 1}屏"


def refresh_story_flow_pages(session: Any, *, use_llm: bool = False) -> None:
    """
    写入 narrative_state.flow_pages；可选 DeepSeek 为每页写摘要。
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
    if use_llm:
        _summarize_pages_llm_fixed(pages, session)
    else:
        _heuristic_summaries(pages)
    ns["flow_pages"] = pages
    ns["flow_dialogue_branches"] = kept
    ns["flow_pages_meta"] = {
        "page_chars": PAGE_CHARS,
        "summaries_source": "deepseek" if use_llm and deepseek_configured() else "local",
        "page_count": len(pages),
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
            f"【当前场次】{beat_title}\n\n"
            f"【分页锚点正文摘录】\n{excerpt or '（略）'}\n\n"
            f"【观众原话】\n{ut}\n\n"
            f"【角色当场回应】\n{rep or '（略）'}\n\n"
            f"【全文脉络节选·写节点前须扫一眼】\n{(ctx or '（无）')[:4200]}\n\n"
            "【支线意图】输出**恰好一个**流程图节点：概括本句观众话促使角色做出的**单一改变**（重在变）。不要输出多步节点链。"
        )
        raw = call_deepseek_chat(
            _DIALOGUE_ARC_SYSTEM,
            user,
            timeout=55.0,
            max_tokens=220,
            temperature=0.38,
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
