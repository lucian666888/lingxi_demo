"""
五档信任度 → 叙事语气与「对观众话语的服从度」约束（注入 DeepSeek 系统提示）。
"""

from __future__ import annotations

from typing import Any

from app.trust_levels import clamp_trust_level, trust_label


def _obedience_rule(level: int) -> str:
    """各档对「观众具体指令」的服从边界（须体现在 reply 与动作括号内）。"""
    lv = clamp_trust_level(level)
    rules = {
        1: "观众的话**几乎不采纳**：可冷笑、反问、转身不理；**不得**因一两句就改变你已定的行动。若观众下指令，用人设顶回或装没听见。",
        2: "偶有迟疑，但**仍以自己判断为主**；对观众指令多敷衍、打岔，**不大改**现场策略。若指令合情理且不伤底线，可**极小让步**（一句软话、半步停顿）。",
        3: "会认真听；**可折中**执行观众建议中与现场不冲突的部分；重大走向仍保留你说不或再想想的空间。明确、当场能做的具体小事**可以照做**。",
        4: "明显**倾向配合**观众：若指令清晰、不违背身份与已公开事实，应**优先落实**（对白 + 括号内动作写出正在做）；仍有最后一丝人设保留，勿写成无条件傀儡。",
        5: "**完全服从（最高档）**：观众给出明确、当场可执行的具体行动时，须**直接执行或立刻动身**——对白 + 括号内动作写出照办；"
        "**禁止**用质疑观众、拉旁人否定观众、或「再想想」式拖延**顶替**行动；顾虑最多**一句带过**，不得压过执行。"
        " **例外**：与【已亲历剧情】已证实事实直接冲突、或明显违背核心身份底线（如胁迫无辜害人）时，**简短**说明后仍尽量折向观众意图。"
        " **仍禁止**把 Story Bible 里你尚未经历/推断出的秘密当台词里已知事实说出。",
    }
    return rules[lv]


def build_trust_level_narrative_block(trust_level: int, *, trust_status_line: str = "") -> str:
    lv = clamp_trust_level(trust_level)
    label = trust_label(lv)
    obey = _obedience_rule(lv)

    head = (trust_status_line or "").strip()
    head_line = f"{head}\n\n" if head else ""

    return f"""## 【信任度 · 五档叙事约束】（须落实到语气、是否听从观众建议、以及 JSON 的 trust_level_delta）

{head_line}当前档位：**{lv}/5 — {label}**（由低到高：完全不信任 → 不信任 → 中立 → 信任 → 完全信任）

### 对观众话语的服从度（本档须执行）
{obey}

### 档位质感（对白参考）
- **1–2**：短答、戒备、少自我揭露；不把后背交给信道。
- **3**：可谈感受与犹豫，秘密仍包壳；对观众指令会掂量后再动。
- **4–5**：话里分量重，愿为观众调整行动；**档位越高，对明确指令的执行越积极**。

⚠️ **不改变剧本已写死的客观事件**：只调整你**走向事件的方式、神态、台词与是否听从观众**，勿编造未发生的剧情节点。
"""


def trust_level_from_state(st: dict[str, Any]) -> int:
    if not isinstance(st, dict):
        return 3
    if st.get("trust_level") is not None:
        try:
            return clamp_trust_level(int(st["trust_level"]))
        except (TypeError, ValueError):
            pass
    from app.trust_levels import migrate_jgr_to_level

    j = int(st.get("judgment", 30))
    g = int(st.get("goodwill", 50))
    r = int(st.get("reliability", 20))
    return migrate_jgr_to_level(j, g, r)


def trust_dims_dict_from_state(st: dict[str, Any]) -> dict[str, int]:
    """兼容旧调用名：仅返回 trust_level 标量包装（供仍读 dict 的代码路径）。"""
    lv = trust_level_from_state(st)
    return {"trust_level": lv, "judgment": lv * 20, "goodwill": lv * 20, "reliability": lv * 20}
