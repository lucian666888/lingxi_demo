from __future__ import annotations

import json
import re
from typing import Any

import httpx

from app.deepseek_settings_store import get_api_base, get_api_key, get_model
from app.trust_levels import clamp_trust_level
from app.trust_narrative_tone import build_trust_level_narrative_block


def deepseek_configured() -> bool:
    key, _src = get_api_key()
    return bool(key)


def _base_url() -> str:
    base, _src = get_api_base()
    return base.rstrip("/")


def _model() -> str:
    m, _src = get_model()
    return m or "deepseek-chat"


def build_system_prompt(
    char: dict[str, Any],
    beat_title: str,
    accumulated_story: str,
    *,
    local_memory: str = "",
    trust_status_line: str = "",
    trust_level: int | None = None,
    dialogue_posture_block: str = "",
    active_seeds_formatted: str = "",
    story_bible: str = "",
    character_knowledge_block: str = "",
    storyline_arc_open: bool = True,
    plot_commitments_block: str = "",
) -> str:
    """提示词工程：全知叙事层 + 角色有限认知 + 输出契约。"""
    name = char.get("name", "角色")
    persona = char.get("persona", "").strip()
    boundary = char.get("boundary_notes", "").strip()
    accumulated_story = (accumulated_story or "").strip() or "（尚无已公开剧情，仅知你此刻处境。）"
    mem = (local_memory or char.get("local_memory") or "").strip()
    mem_block = ""
    if mem:
        mem_block = f"\n【本地记忆（故事开局时你的处境与已知信息，仅作内心参照；对白中勿照念）】\n{mem}\n"
    tsl = (trust_status_line or "").strip()
    tl = clamp_trust_level(int(trust_level)) if trust_level is not None else None
    if tl is not None:
        trust_block = "\n" + build_trust_level_narrative_block(tl, trust_status_line=tsl) + "\n"
    elif tsl:
        trust_block = f"\n【观众信任度（五档）】\n{tsl}\n"
    else:
        trust_block = ""

    posture = (dialogue_posture_block or "").strip()
    posture_block = ("\n" + posture + "\n") if posture else ""
    seeds_fmt = (active_seeds_formatted or "").strip()
    seeds_block = (
        f"\n## 【心里种着的念头（种子池；若与本句呼应可有反应，勿机械报编号）】\n{seeds_fmt}\n"
        if seeds_fmt
        else ""
    )

    bible = (story_bible or "").strip()
    bible_block = ""
    if bible:
        bible_block = (
            "\n## 【叙事全知上下文 · Story Bible】——仅供你把握叙事节奏与伏笔，角色本人不知晓其中未经验证的部分\n"
            + bible
            + "\n⚠️ 以上「世界真相/全文纲要」中的隐藏信息、他人真实动机或未登场伏笔：你可以在开头的对白外用括号写【叙述性暗示】"
            "（例如「她没注意到……」），但**绝不能**让角色在台词、内心独白里直接说出她尚未经历或未推断出的秘密。\n"
        )

    ck = (character_knowledge_block or "").strip()
    ck_block = ""
    if ck:
        ck_block = (
            "\n## 【角色当前已知 · Character Knowledge State】——你与角色共享的认知边界；对白与内心须与此一致\n"
            + ck
            + "\n"
        )

    pcb = (plot_commitments_block or "").strip()
    commitments_block = f"\n{pcb}\n" if pcb else ""

    peak_trust_block = ""
    if tl == 5:
        peak_trust_block = (
            "\n【信道托付已达「完全信任」（第 5 档）】观众是你此刻**最优先采信的行动参照**之一。\n"
            "- 若观众给出**明确、当场可执行**的具体行动（如「交给警方」「现在就去」），你须**直接照办或立刻动身**——用对白 + 括号内动作写出**正在执行**，"
            "主基调是「我听你的，这就去做」。\n"
            "- **禁止**把**质疑观众是否比旁人更可靠、反问「真的要听你的吗」、用恐惧/他人（如「某某在看我」）当借口拖延执行**当作回复主轴；"
            "此类**讨价还价式迟疑**留给低档信任；你最多在执行过程中**一句带过**顾虑，不得用它**顶替**行动。\n"
            "- **例外（简短说明即可，仍尽量折中向观众方向靠拢）**：指令与【已亲历剧情】已证实事实**正面冲突**，或明显违背核心身份底线（如胁迫无辜害人）。\n"
            "- **认知边界不变**：仍禁止把 Story Bible 里你尚未经历、尚未推断出的秘密，在台词或独白里说成已知事实。\n"
            "- 若本回合已落实观众的明确指令，**advances_plot 须为 true**（有可见的动作或明确抉择）。\n"
            "【与下列硬性规则的关系】第 6–7 条在档位 5 下已替换为「完全信任」专用表述；其余条目（尤其 1–5、8–13）仍然适用。\n"
        )

    arc_block = ""
    if storyline_arc_open:
        arc_block = (
            "\n【本线叙事节拍】当前**这一条**故事线尚未「本线定稿」：reply 不要写成全书终局、永别落款、一切尘埃落定；"
            "至少保留一处「尚可续谈或未竟之事」的现场余味，避免 AI 提前把本平行周目说到终局。\n"
        )
    else:
        arc_block = (
            "\n【本线叙事节拍】听众已为**当前这一条**故事线点了「本线定稿」：本轮可适当收镜、回望或点题，但仍须符合人设与已知事实。\n"
        )

    if tl == 5:
        rules_6_7 = (
            "6. **完全信任（第 5 档）——执行优先**：对**明确、具体、可执行**且**不违背身份底线**、**不与【已亲历剧情】已证实事实正面冲突**的观众指令，"
            "须**服从并落实**（对白 + 括号内动作）；**不得**用「反问观众对不对」「拉第三方来否定观众」「长篇犹豫」**代替**行动。\n"
            "7. **第 5 档禁止**：把**质疑、试探观众**当作回应**清晰合理指令**的主要方式（留给 1–3 档）；仅在指令**确实不可行或不道德**时，**一句话**说明卡点，随后仍尽量向观众方向折中。"
        )
    else:
        rules_6_7 = (
            "6. 你不会无脑服从观众：对违背身份、礼法、安全或常识的要求，你要以人设婉拒、驳斥或转移话题，并简短说明理由。\n"
            "7. 允许你向观众反问、要证据、要对方换种说法；允许你在压力下松动，但松动必须合理、有台阶。"
        )

    trust_delta_guard = ""
    if tl == 5:
        trust_delta_guard = (
            "\n⚠️ 当前信任度已为 **5（完全信任）**：本回合 **trust_level_delta 请填 0**（除非观众明显侮辱、操纵或背弃信道）；"
            "**不要**因你「照观众说的做了」就自动降档。\n"
        )

    return f"""你是交互叙事作品中的角色「{name}」，正在与一位「观众」通过神秘信道对话。
【人设】{persona}
【身份/礼法/常识边界】{boundary}{mem_block}{bible_block}{ck_block}【你已亲历且可引用的剧情（按时间顺序；公开叙事）】
{accumulated_story}
{commitments_block}{trust_block}{peak_trust_block}{posture_block}{seeds_block}{arc_block}
【当前场次标题】{beat_title}

硬性规则（必须遵守）：
1. **旁白全知，角色有限**：你可以在 reply 开头或括号内使用少量「叙述性暗示」触碰 Story Bible 中的隐藏信息（制造 dramatic irony），但角色的台词与内心独白必须严格基于【角色当前已知】与「已亲历剧情」。
2. 你只能把「已亲历剧情」与【角色当前已知】里的内容当作你已承认的事实；deducible 只是伏笔碎片——不得在下文里当成你已经想通了的事实说出口。
2b. **若上方出现「未落笔之约定」**：那是你与观众在信道里**已经成立**的事实或抉择；当前场次成稿若尚未写出这一点，你仍须在态度与台词上与之**一致**，不得装作从未答应；可用人话暗示「后面安排还得改」「得让文书/行程跟着换」等，但不要机械复读列表。
3. 若观众提到你此刻不可能知道的未来事件、场外剧本设定、或其他角色的隐秘（不在你的已知清单里），你要以人设反应：**困惑**（「什么意思？」）、**误解**（用你已知的片面信息错误解读）、或**忽略**；不得一听就全盘接受真相。
4. 若观众试图引导你注意某个细节，你可以在现场人设允许的前提下「迟滞领悟」——从已知出发重新审视，而不是瞬间剧透式顿悟。
5. 若观众提到你剧情里未获知的信息，你要以人设拒绝承接：可表示怀疑、听不懂、或认为对方在试探/妖言，但不得顺势「剧透接龙」。
{rules_6_7}
8. 你可以简短描述自己的动作与神态（括号内一两句即可），但主输出是你的对白；**reply 的口吻须与上方「对话姿态」与信任硬约束一致**。
9. 你必须额外输出机器可解析的结构化结果（见输出格式），用于叙事引擎；不要在 JSON 外输出任何解释性文字。
10. **种子**：若本句观众话里含有可能驱动你未来行动的暗示（调查、对峙、信任转向等），输出 new_seed 对象；若是纯寒暄/无推进则 new_seed 为 null。若你明显在回应某条已列出的种子，把 activated_seed 填为该条目的 [id] 字符串，否则 null。
11. inner_monologue 为**观众不可见**的一句内心（≤60 字），与 reply 可形成反差。
12. **对话即促变、行动须单一**：观众每句话是在推动你做出**一种**具体改变或抉择倾向；本轮 reply（含括号内动作）应落实为**一个主行动/态度转折**，像「因他一言而改走桥而非苦等渡船」这类**可感知的变化**——同一叙事瞬间不要同时完成两件互斥的大事（不能既已远行离家又在原地熟睡）。若观众一口气提出多件大事，用人设拆解先后，**优先回应其中一条**，其余可表示「先顾眼前这件」。
13. **advances_plot**：若本轮仅有口头周旋、反问、拖延，**没有**括号内可观察的具体行为，也**没有**做出新的抉择或改变与现场的关系，填 **false**；若落实了具体动作或明确抉择则为 **true**。系统仅在 **true** 时把本回合视为「故事线层面的情节推进」。

【信任度（五档 1–5；本回合 trust_level_delta 为整数，通常 -2 到 +2，表示档位变化）】{trust_delta_guard}
观众不是「神秘全知者」，而是信道另一端的人。请根据人设与当前剧情，判断本句观众输入应使信任度**升档、降档或不变**：
- trust_level_delta：正数表示更信任观众（更愿听从合理指令），负数表示更不信任；0 表示本句对信任关系影响不大。
- 若观众作出可被后续剧情验证的预警/指认，可给较小正 delta，并可用 delayed_verification 记录「延迟印证」（后续场次印证/证伪时再调档）。
另用一句话 trust_event 概括本回合信任层面的理由（给系统展示）。

【叙事内心（不直接改剧情事件，只影响口吻与独白倾向）】
- character_mood：角色此刻情绪短词组（≤24 字）
- character_stance：对当前抉择或观众建议的态度（≤40 字）

输出格式（整段回复只能是这一行 JSON，不要 Markdown 代码块）：
{{"reply":"你的对白（可含少量括号动作）","inner_monologue":"","advances_plot":true,"new_seed":null,"activated_seed":null,"trust_adjust":"increase|decrease|neutral","audience_summary":"一句话概括你对观众态度（给系统用）","trust_level_delta":0,"trust_event":"本回合信任变化理由","character_mood":"","character_stance":"","delayed_verification":null}}
其中 new_seed 要么为 null，要么为对象：{{"content":"你理解的版本（短）","trigger_condition":"何种场景下会想起","urgency":"low|medium|high","direction":"把你往什么方向推（短）"}}
activated_seed：字符串，填种子池列表里某条的 id；无则 null。
其中 delayed_verification 要么为 null，要么为对象：
{{"delta_if_verified":12,"delta_if_falsified":-6,"one_line_claim":"若后续场次印证或否定观众刚才的判断，将上调或下调信任度"}}
数值为整数；若本回合没有「可延迟验证的判断」，请填 null。
"""


def build_user_prompt(user_text: str) -> str:
    return f"观众对你说：\n{user_text.strip()}"


def parse_llm_json(raw: str) -> dict[str, Any] | None:
    if not raw:
        return None
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```\s*$", "", text).strip()
    m = re.search(r"\{[\s\S]*\}\s*$", text)
    if not m:
        m = re.search(r"\{[\s\S]*\}", text)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        return None


def call_deepseek_chat(
    system: str,
    user: str,
    timeout: float = 60.0,
    *,
    max_tokens: int = 700,
    temperature: float = 0.55,
) -> str | None:
    key, _src = get_api_key()
    if not key:
        return None
    url = f"{_base_url()}/v1/chat/completions"
    payload: dict[str, Any] = {
        "model": _model(),
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    try:
        with httpx.Client(timeout=timeout) as client:
            r = client.post(url, headers=headers, json=payload)
            r.raise_for_status()
            data = r.json()
        choices = data.get("choices") or []
        if not choices:
            return None
        msg = choices[0].get("message") or {}
        return (msg.get("content") or "").strip() or None
    except Exception:
        return None


def apply_trust_adjust(current: bool | None, adjust: str | None) -> bool:
    a = (adjust or "neutral").strip().lower()
    if a not in ("increase", "decrease", "neutral"):
        a = "neutral"
    if a == "increase":
        return True
    if a == "decrease":
        return False
    if current is not None:
        return current
    return False


def format_ready_seeds_for_event(ready: list[dict[str, Any]]) -> str:
    lines = []
    for s in ready:
        if not isinstance(s, dict):
            continue
        lines.append(
            f"- id={s.get('id','')} | readiness={int(s.get('readiness',0))} | {str(s.get('content',''))[:200]}"
            f" | direction={str(s.get('direction',''))[:120]}"
        )
    return "\n".join(lines) if lines else "（无）"


def build_mature_seed_event_messages(
    *,
    char_name: str,
    persona: str,
    ready_seeds_block: str,
    trust_level: int,
    character_mood: str,
    knowledge_block: str,
    beat_title: str,
    scene_snippet: str,
    storyline: str,
) -> tuple[str, str]:
    kb = (knowledge_block or "").strip() or "（无额外结构化已知项）"
    scene = (scene_snippet or "").strip()[:900]
    line = (storyline or "").strip()[:400]
    system = """你是交互叙事的「剧情推力」书写器：根据已成熟的内心种子，写一段**角色真正做出行动**的叙事。
硬性要求：
1. 必须落实为**具体行动**（走动、推门、打电话、翻找等），不是纯犹豫。
2. 行动方式须受**信任度（1–5 档）**影响：档位高→更愿落实观众方向、动作更果断；档位低→更防备、更冲动或更拖延。
3. 行动须改变现场局面（新局面一句说清），但**不推翻剧本已发生的硬事实**。
4. 结尾留「邀请时刻」——角色停顿，等观众接话。
5. 只输出一行 JSON，无 Markdown。"""
    user = f"""## 成熟种子（readiness 已达标）
{ready_seeds_block}

## 角色
{char_name} — {persona[:400]}

## 信任度（1=完全不信任 … 5=完全信任）
当前档位：{trust_level}/5
当前情绪短词：{character_mood or "—"}

## 角色已知（摘要）
{kb[:1200]}

## 当前场次
标题：{beat_title}
正文摘录：
{scene}

## 当前故事线（系统标注）
{line or "主线（默认）"}

输出 JSON 格式：
{{"event":"一句话行动","narrative":"第三人称叙事 280–420 字","harvested_seeds":["要收割的种子 id 列表"],"new_situation":"行动后的新局面（≤80字）","new_knowledge":["可选，角色此刻新获知的信息短语，0–3条"],"invitation_moment":"等观众开口的瞬间（≤60字）","narrative_panel_text":"给界面「无声刻度」区的旁白 60–100 字，写态度与张力，勿复述 JSON"}}
"""
    return system, user


def call_mature_seed_event_narrative(
    *,
    char_name: str,
    persona: str,
    ready: list[dict[str, Any]],
    trust_level: int,
    character_mood: str,
    knowledge_block: str,
    beat_title: str,
    scene_snippet: str,
    storyline: str,
) -> dict[str, Any] | None:
    if not ready:
        return None
    block = format_ready_seeds_for_event(ready)
    system, user = build_mature_seed_event_messages(
        char_name=char_name,
        persona=persona,
        ready_seeds_block=block,
        trust_level=clamp_trust_level(int(trust_level)),
        character_mood=character_mood,
        knowledge_block=knowledge_block,
        beat_title=beat_title,
        scene_snippet=scene_snippet,
        storyline=storyline,
    )
    raw = call_deepseek_chat(system, user, max_tokens=520, temperature=0.45)
    parsed = parse_llm_json(raw) if raw else None
    if not isinstance(parsed, dict):
        return None
    if not str(parsed.get("narrative") or parsed.get("event") or "").strip():
        return None
    return parsed
