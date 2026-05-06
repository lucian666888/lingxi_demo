from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from app.parser import Beat
from app.text_paging import split_text_into_pages

# 与 story_flow_pages.PAGE_CHARS、前端分屏一致
_DIALOGUE_PAGE_CHARS = 400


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
    """将若干场次拼成与磁盘剧本相同的分场格式（正文为左侧合并展示稿）。"""
    parts: list[str] = []
    for b in beat_slice:
        title = (b.title or "").strip() or f"第 {int(b.index) + 1} 场"
        body = merged_beat_display_text(session, b)
        parts.append(f"## {title}\n\n{body}".strip())
    return "\n\n---\n\n".join(parts)


def merged_beat_display_text(session: Any, beat: Beat) -> str:
    """
    与 API/UI 左侧「本场展示」一致：VARIANT 渲染 + beat_story_overlays（若有）。
    对白「已亲历」须基于此字符串分屏，否则会与观众所见脱节。
    """
    from app.story_expansion import merge_beat_display_with_overlay

    text, _ = merge_beat_display_with_overlay(session, beat)
    return (text or "").strip()


def build_character_reply(
    char: dict[str, Any],
    trusted: bool,
    user_text: str,
    *,
    trust_level: int | None = None,
    channel_commitments: str = "",
) -> str:
    """
    本地规则下的短回应。若提供 trust_level（1–5 档），语气随信任度与对指令的服从倾向变化；
    否则退回旧的二值 trusted 模板。
    """
    from app.trust_levels import clamp_trust_level

    name = char.get("name", "角色")
    t = (user_text or "").strip()
    about = f"（关于你说的：{t[:72]}{'…' if len(t) > 72 else ''}）" if t else ""
    cc = (channel_commitments or "").strip()
    cc_bit = f"（信道侧另有约定须承接：{cc[:160]}{'…' if len(cc) > 160 else ''}）" if cc else ""

    if trust_level is not None:
        lv = clamp_trust_level(int(trust_level))
        if lv >= 4:
            mood = "语气里少了半截防备，像是终于把你的话听进去了。"
            stance = "他愿意把你的建议放进秤里——甚至先挪一步试试。"
            obey = "若你给出具体、当场能做的小事，他更可能照办。"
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


def build_accumulated_story(
    session: Any,
    beats: list[Beat],
    beat_index: int,
    *,
    viewport_chunk_index: int | None = None,
) -> str:
    """
    角色此刻可引用的已公开剧情：从第一场到当前场。
    正文与左侧展示同源（merged_beat_display_text），含扩写层。
    若提供 viewport_chunk_index，则当前场只取「第 0 屏」到「该屏（含）」的已展示分页。
    """
    if not beats:
        return "（尚无场次）"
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
            chunks = split_text_into_pages(body, _DIALOGUE_PAGE_CHARS)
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
    """当前场：合并展示正文 + 与 build_accumulated_story 相同的「已展示分页」截断。"""
    body = merged_beat_display_text(session, beat)
    if viewport_chunk_index is None:
        return (body or "")[:max_chars]
    try:
        ci = max(0, int(viewport_chunk_index))
    except (TypeError, ValueError):
        ci = 0
    chunks = split_text_into_pages(body, _DIALOGUE_PAGE_CHARS)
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
            "2. DeepSeek：Story Bible（全文纲要）+ 角色 knowledge_state（有限认知）+ 已公开场次 → 生成对白与信任 JSON"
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
