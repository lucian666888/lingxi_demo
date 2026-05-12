from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from app.parser import Beat
from app.text_paging import split_text_into_pages

from app.reading_settings import reading_page_chars as _reading_page_chars


def _page_chars() -> int:
    return _reading_page_chars()


def _project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def load_characters() -> list[dict[str, Any]]:
    p = _project_root() / "data" / "characters.json"
    data = json.loads(p.read_text(encoding="utf-8"))
    return list(data.get("characters", []))


VARIANT_BLOCK = re.compile(
    r"\{\{VARIANT:(?P<name>[\w_]+)\}\}(?P<body>.*?)\{\{ENDVARIANT\}\}",
    re.DOTALL,
)


def render_beat_body(body: str, state: dict[str, Any]) -> str:
    """
    根据 audience_trusted 渲染 {{VARIANT:trusted}} / {{VARIANT:not_trusted}} 块。
    None 视为 False（尚未建立信任）。
    """
    if "{{VARIANT:" not in body:
        return body.strip()
    trusted = state.get("audience_trusted")
    active = "trusted" if trusted is True else "not_trusted"

    def pick(m: re.Match[str]) -> str:
        name = m.group("name")
        content = m.group("body").strip()
        return content if name == active else ""

    out = VARIANT_BLOCK.sub(pick, body)
    return re.sub(r"\n{3,}", "\n\n", out).strip()


def classify_trust(text: str, char: dict[str, Any]) -> bool:
    """简易规则：关键词计分，正负面相抵后决定 trusted。"""
    pos = [k for k in char.get("keywords_trust", []) if k and k in text]
    neg = [k for k in char.get("keywords_distrust", []) if k and k in text]
    score = len(pos) - len(neg)
    if score > 0:
        return True
    if score < 0:
        return False
    # 无关键词时略偏谨慎
    return False


def merged_beats_to_script_text(session: Any, beat_slice: list[Beat]) -> str:
    """将正文拼成与磁盘保存相近的格式（## 标题 + 正文；多段时 --- 分隔）。"""
    parts: list[str] = []
    for b in beat_slice:
        title = (b.title or "").strip() or "正文"
        body = merged_beat_display_text(session, b)
        parts.append(f"## {title}\n\n{body}".strip())
    return "\n\n---\n\n".join(parts)


def merged_beat_display_text(session: Any, beat: Beat) -> str:
    """
    与 API/UI 左侧展示一致：VARIANT 渲染 + beat_story_overlays（若有）。
    对白「已亲历」须基于此字符串按段分页，否则会与观众所见脱节。
    """
    from app.story_expansion import merge_beat_display_with_overlay

    text, _ = merge_beat_display_with_overlay(session, beat)
    return (text or "").strip()


KNOWN_CHANNEL_INTERACTION_MODES = frozenset({"normal", "environment_only"})


def normalize_channel_interaction_mode(raw: str | None) -> str:
    s = str(raw or "").strip().lower()
    aliases: dict[str, str] = {
        "": "normal",
        "normal": "normal",
        "可交互": "normal",
        "interactive": "normal",
        "environment_only": "environment_only",
        "environment": "environment_only",
        "no_direct": "environment_only",
        "不可交互": "environment_only",
        "environmental": "environment_only",
        "muted": "environment_only",
        "unconscious": "environment_only",
        "observer": "environment_only",
    }
    out = aliases.get(s, s)
    return out if out in KNOWN_CHANNEL_INTERACTION_MODES else "normal"


def ensure_runtime_character_row(session: Any, character_id: str) -> dict[str, Any]:
    if not isinstance(session.narrative_state, dict):
        session.narrative_state = {}
    rbc = session.narrative_state.setdefault("runtime_by_character", {})
    cid = str(character_id or "").strip() or "_"
    row = rbc.get(cid)
    if not isinstance(row, dict):
        rbc[cid] = {}
        row = rbc[cid]
    return row


def effective_channel_interaction_mode(char: dict[str, Any], session: Any, character_id: str) -> str:
    cid = str(character_id or "").strip()
    ns = getattr(session, "narrative_state", None)
    if isinstance(ns, dict) and cid:
        rbc = ns.get("runtime_by_character")
        if isinstance(rbc, dict):
            row = rbc.get(cid)
            if isinstance(row, dict) and "interaction_mode_override" in row:
                return normalize_channel_interaction_mode(row.get("interaction_mode_override"))
    raw = char.get("channel_interaction_mode") or char.get("channel_state_mode")
    return normalize_channel_interaction_mode(str(raw) if raw is not None else "")


def character_runtime_mood_for_prompt(session: Any, character_id: str) -> str:
    cid = str(character_id or "").strip()
    row: dict[str, Any] = {}
    ns = getattr(session, "narrative_state", None)
    if isinstance(ns, dict):
        rbc = ns.get("runtime_by_character")
        if isinstance(rbc, dict) and cid and isinstance(rbc.get(cid), dict):
            row = rbc[cid]
    m = str(row.get("character_mood") or "").strip()
    if m:
        return m[:80]
    if isinstance(ns, dict):
        legacy = str(ns.get("character_mood") or "").strip()
        if legacy:
            return legacy[:80]
    return ""


def character_runtime_stance_for_prompt(session: Any, character_id: str) -> str:
    cid = str(character_id or "").strip()
    row: dict[str, Any] = {}
    ns = getattr(session, "narrative_state", None)
    if isinstance(ns, dict):
        rbc = ns.get("runtime_by_character")
        if isinstance(rbc, dict) and cid and isinstance(rbc.get(cid), dict):
            row = rbc[cid]
    s = str(row.get("character_stance") or "").strip()
    if s:
        return s[:200]
    if isinstance(ns, dict):
        legacy = str(ns.get("character_stance") or "").strip()
        if legacy:
            return legacy[:200]
    return ""


def build_channel_runtime_constraint_block(char: dict[str, Any], session: Any, character_id: str) -> str:
    """作者标注 + 上轮情绪/姿态 + 不可直接对话等硬约束，注入系统提示。"""
    cid = str(character_id or "").strip()
    if not cid:
        return ""
    mode = effective_channel_interaction_mode(char, session, cid)
    notes = str(char.get("channel_state_notes") or char.get("runtime_notes") or "").strip()
    row = ensure_runtime_character_row(session, cid) if cid else {}
    mood = str(row.get("character_mood") or "").strip()
    stance = str(row.get("character_stance") or "").strip()
    if not isinstance(session.narrative_state, dict):
        session.narrative_state = {}
    ns = session.narrative_state
    if (not mood) and cid and isinstance(ns, dict):
        legacy_m = str(ns.get("character_mood") or "").strip()
        if legacy_m:
            mood = legacy_m[:80]
    if (not stance) and cid and isinstance(ns, dict):
        legacy_s = str(ns.get("character_stance") or "").strip()
        if legacy_s:
            stance = legacy_s[:120]

    parts: list[str] = []
    parts.append(
        f"- **当前接通角色 id**：`{cid}`；信道摘要与「最近信道对话」**仅含该 id 与观众的来往**，"
        "不得把其他角色的私信内容当作本角色已听见或已知晓的事实。"
    )
    if notes:
        parts.append(f"- **作者/剧本标注（须服从）**：{notes[:400]}")
    if mood or stance:
        parts.append(
            "- **上轮自报临场状态（可延续或自然变化）**："
            + (f"情绪「{mood[:48]}」" if mood else "")
            + ("；" if mood and stance else "")
            + (f"态度「{stance[:72]}」" if stance else "")
        )
    if mode == "environment_only":
        parts.insert(
            1,
            "- **信道硬约束 · 不可与观众直接对话**：本回合禁止在 `reply` 里写该角色对「观众」的第一人称答话"
            "（不要出现面向镜头的直接对白、不要写「回信道」「屏幕那头」式应答）。"
            "请用**第三人称有限视角**写一小段现场：环境细节、旁人言语与动作、该角色的身体反应或未意识到的动静；"
            "总字数宜 ≤220 字，仍写入 JSON 的 `reply` 字段（作为旁白式正文）。"
            "`inner_monologue` 可留空或仅一句环境级观察；`trust_level_delta` 若无把握请填 0。",
        )
    title = (
        "## 【本回合·角色信道与临场状态（系统注入；须与 reply 一致）】"
        if (notes or mood or stance or mode == "environment_only")
        else "## 【本回合·角色信道边界】"
    )
    return "\n" + title + "\n" + "\n".join(parts) + "\n"


def build_character_reply(
    char: dict[str, Any],
    trusted: bool,
    user_text: str,
    *,
    trust_level: int | None = None,
    channel_commitments: str = "",
    channel_interaction_mode: str = "normal",
) -> str:
    """
    本地规则下的短回应。若提供 trust_level（1–5 档），语气随信任度与对指令的服从倾向变化；
    否则退回旧的二值 trusted 模板。
    """
    from app.trust_levels import clamp_trust_level

    mode = normalize_channel_interaction_mode(channel_interaction_mode)
    name = char.get("name", "角色")
    if mode == "environment_only":
        t = (user_text or "").strip()
        frag = (
            f"（那行字在设备上亮起：「{t[:56]}{'…' if len(t) > 56 else ''}」——）"
            if t
            else "（信道微光一闪，无人应答。）"
        )
        return (
            f"【侧写·{name}】{frag}"
            "风从窗缝挤进来，纸页轻响；呼吸浅促，像把话都卡在肋骨之间。"
            "旁人侧目一瞬，又各自忙去——仿佛那端的声音落不进这具身体此刻的知觉里。"
        )

    t = (user_text or "").strip()
    about = f"（关于你说的：{t[:72]}{'…' if len(t) > 72 else ''}）" if t else ""
    cc = (channel_commitments or "").strip()
    cc_bit = f"（信道侧另有约定须承接：{cc[:160]}{'…' if len(cc) > 160 else ''}）" if cc else ""

    if trust_level is not None:
        lv = clamp_trust_level(int(trust_level))
        if lv >= 4:
            mood = "语气里少了半截防备，像是终于把你的话听进去了。"
            stance = "他愿意把你的建议放进秤里——甚至先挪一步试试。"
            obey = "若你给出具体、当下可做的小事，他更可能照办。"
        elif lv == 3:
            mood = "仍客气，但字里行间都在掂量你的动机。"
            stance = "对你的话将信将疑，大事仍想自己拿主意。"
            obey = "会折中：不冲突的小要求可以接，硬指令会打岔。"
        else:
            mood = "明显戒备，几乎把每个字都当成试探。"
            stance = "更信自己的直觉，你的话暂时推不动他。"
            obey = "对指令多敷衍或顶回，不大改既定行动。"
        return (
            f"【{name}】{cc_bit}{about}{mood}{stance}{obey}"
            f"他盯着那方小小的话框，像在对自己说话：「……你这话，我得再想想。」"
        )

    if trusted:
        return (
            f"【{name}】{cc_bit}他沉默片刻，像是终于把那口气咽下去又吐出来："
            f"“……我收到你的意思了。我试着按你的方向，信一次。”"
        )
    return (
        f"【{name}】{cc_bit}他盯着那行字，眉头锁紧："
        f"“这种话没法让我放松。你换种说法，或者就别再试探我。”"
    )


def format_recent_channel_transcript_for_prompt(
    session: Any,
    character_id: str,
    *,
    max_chars: int = 2200,
    max_pairs: int = 8,
) -> str:
    """
    将「当前接通对象」最近若干轮观众↔角色对话格式化为系统提示片段。
    须在把本轮对话 append 进 transcript **之前**调用，避免重复本句。
    **仅收录** audience 与 character 两条均带 `character_id` 且等于当前接通 id 的对子，避免多角色上下文串台；
    旧存档若未标注 id，则无法安全归属，**不注入摘要**（宁可空白也不要混角色）。
    """
    tr = list(getattr(session, "transcript", []) or [])
    if not tr:
        return ""
    cid = str(character_id or "").strip()
    if not cid:
        return ""

    def pair_matches(a: dict, b: dict) -> bool:
        ca = str(a.get("character_id") or "").strip()
        cb = str(b.get("character_id") or "").strip()
        return bool(ca and cb and ca == cid and cb == cid)

    chunks: list[str] = []
    i = len(tr) - 1
    pairs = 0
    while i >= 1 and pairs < max_pairs:
        b = tr[i]
        a = tr[i - 1]
        if not (isinstance(a, dict) and isinstance(b, dict)):
            i -= 1
            continue
        if str(b.get("role")) != "character" or str(a.get("role")) != "audience":
            i -= 1
            continue
        if not pair_matches(a, b):
            i -= 2
            continue
        bi = b.get("beat_index")
        ci = b.get("chunk_index")
        try:
            cix = max(0, int(ci)) if ci is not None else 0
        except (TypeError, ValueError):
            cix = 0
        loc = "" if bi is None else f"[第{cix + 1}段] "
        au = str(a.get("content") or "").strip()
        rep = str(b.get("content") or "").strip()
        if len(au) > 520:
            au = au[:520] + "…"
        if len(rep) > 520:
            rep = rep[:520] + "…"
        chunks.append(f"{loc}观众：{au}\n{loc}角色：{rep}")
        pairs += 1
        i -= 2
    chunks.reverse()
    out = "\n\n".join(chunks).strip()
    if len(out) > max_chars:
        out = out[-max_chars:]
    return out


def build_accumulated_story(
    session: Any,
    beats: list[Beat],
    beat_index: int,
    *,
    viewport_chunk_index: int | None = None,
) -> str:
    """
    角色此刻可引用的已公开剧情：从正文开头到当前阅读段为止。
    若提供 viewport_chunk_index，则只取到该段（含）的已展示分页。
    """
    if not beats:
        return "（尚无正文）"
    parts: list[str] = []
    end = min(max(beat_index, 0), len(beats) - 1)
    for i in range(0, end + 1):
        b = beats[i]
        body = merged_beat_display_text(session, b)
        if i == end and viewport_chunk_index is not None:
            try:
                ci = max(0, int(viewport_chunk_index))
            except (TypeError, ValueError):
                ci = 0
            chunks = split_text_into_pages(body, _page_chars())
            if chunks:
                take = min(ci + 1, len(chunks))
                body = "\n\n".join(chunks[:take]).strip()
        parts.append(f"《{b.title}》\n{body}")
    return "\n\n".join(parts).strip()


def truncated_established_beat_body(
    session: Any,
    beat: Beat,
    viewport_chunk_index: int | None,
    *,
    max_chars: int = 900,
) -> str:
    """当前阅读位置：合并展示正文 + 与 build_accumulated_story 相同的「已展示分页」截断。"""
    body = merged_beat_display_text(session, beat)
    if viewport_chunk_index is None:
        return (body or "")[:max_chars]
    try:
        ci = max(0, int(viewport_chunk_index))
    except (TypeError, ValueError):
        ci = 0
    chunks = split_text_into_pages(body, _page_chars())
    if not chunks:
        return (body or "")[:max_chars]
    take = min(ci + 1, len(chunks))
    out = "\n\n".join(chunks[:take]).strip()
    return out[:max_chars]


def explain_pipeline(
    user_text: str,
    hit: str | None,
    trusted: bool | None,
    *,
    engine: str = "rules",
    trust_adjust: str | None = None,
    trust_detail: str | None = None,
) -> list[str]:
    """用于 UI：合规 →（模型或规则）→ 状态。"""
    steps = [
        f"1. 合规校验：{'通过' if hit is None else f'未通过（命中：{hit}）'}",
    ]
    if hit:
        return steps
    if engine == "deepseek":
        steps.append(
            "2. DeepSeek：Story Bible + 角色 knowledge_state + 已读正文摘要 +（若有）最近信道对话摘录 → 生成对白与信任 JSON"
        )
        if trust_adjust:
            steps.append(f"3. 叙事状态：trust_adjust={trust_adjust}（兼容字段）")
        else:
            steps.append("3. 叙事状态：由信任度五档（trust_level_delta）更新")
    else:
        steps.append("2. 意图/态度（规则启发式）→ 信任度档位增量")
        steps.append("3. 人设回应：本地模板（未配置 DEEPSEEK_API_KEY 或模型失败时）")
    if trust_detail:
        steps.append(f"4. 信任快照：{trust_detail}")
    steps.append(f"5. VARIANT 综合位：audience_trusted = {trusted}")
    return steps
