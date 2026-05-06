"""
五档信任度 → 对话姿态（与系统提示「合成口吻」一致）。
"""

from __future__ import annotations

from typing import Any

from app.trust_levels import clamp_trust_level


def get_dialogue_profile(trust_level: int) -> dict[str, Any]:
    lv = clamp_trust_level(trust_level)

    if lv <= 1:
        listen = "几乎不听建议，把你的话当噪音或挑衅；指令多用顶回、沉默。"
        reject_pattern = "短促回绝、沉默、或「你谁」式顶回；不会顺着未知信息往下接。"
        openness = 1
        emotional_tone = "冷淡戒备，像隔着门说话。"
        recall = "几乎不记得你说过什么；你的存在感不延续到下一拍。"
        solo = "独自行动时干脆利落，没有「等那个声音」的空白。"
    elif lv == 2:
        listen = "左耳进右耳出居多——嘴上敷衍，身体仍按自己的主意动。"
        reject_pattern = "「嗯」「再说吧」类搪塞；你的建议很少成为唯一理由。"
        openness = 1
        emotional_tone = "礼貌、有保留；愿谈事实，核心仍包壳。"
        recall = "偶尔会想起你说过什么，但念头一闪即逝。"
        solo = "关键处会莫名停一拍，说不清在等谁。"
    elif lv == 3:
        listen = "会停下来掂量你的话；合情理处可折中，不合处仍保留说不。"
        reject_pattern = "反问求证多于一口答应；大事仍自己拿主意。"
        openness = 2
        emotional_tone = "愿谈感受与犹豫；秘密一句半句，不全倒出。"
        recall = "选择前会顿一拍，像在听一个遥远的声音。"
        solo = "独处时偶尔自问「要是那句话呢」——未必照做。"
    elif lv == 4:
        listen = "认真掂量你的话，往往会先照做或验证一步，再下结论。"
        reject_pattern = "若你提到她不可能知道的事：停顿、反问求证，而不是一口否定或全盘相信。"
        openness = 3
        emotional_tone = "柔软但仍会反驳你——因为够熟，敢把刺也亮出来。"
        recall = "下意识会想起你先前说过的话；无人应声才叹气做决定。"
        solo = "做事时会像在跟你商量——自言自语、停顿等回声。"
    else:
        listen = "把观众的明确指令当作**当前第一行动理由**：先照做，少争辩；不是先反问「该不该听你的」。"
        reject_pattern = (
            "档位 5：**不**以质疑观众、要观众证明自己比旁人更可靠、或长篇恐惧来**拖延**清晰指令；"
            "仅在与亲历事实或底线正面冲突时**一句话**说明卡点，其余执行优先。"
        )
        openness = 3
        emotional_tone = "信你胜过信自己的迟疑；脆弱可以有一句，但不挡住行动。"
        recall = "想起你说的话会**直接落到手上动作**，而不是停在嘴上犹豫。"
        solo = "动身时像在落实与你的约定，而不是在跟谁辩论。"

    return {
        "trust_level": lv,
        "listen": listen,
        "reject_pattern": reject_pattern,
        "openness": openness,
        "emotional_tone": emotional_tone,
        "recall": recall,
        "solo": solo,
    }


def format_dialogue_posture_block(profile: dict[str, Any]) -> str:
    o = int(profile.get("openness", 2))
    rules = (
        "- openness=1：不说脆弱直球；最多事实与行动意图。\n"
        "- openness=2：可说矛盾与动摇，但不一次性倒出全部秘密。\n"
        "- openness=3：允许秘密、脆弱与信任悖论；仍须符合人设与已知信息边界。"
    )
    return f"""## 【当前对话姿态（信任度合成，须整体落实）】
- 对「那个声音」的态度：{profile.get("listen", "")}
- 若观众提到你不可能知道的事：{profile.get("reject_pattern", "")}
- 自我揭露深度 **openness={o}**（1=事实为主，2=感受层，3=秘密与脆弱）
- 情绪底色：{profile.get("emotional_tone", "")}
- 记忆与独处回声：{profile.get("recall", "")} / {profile.get("solo", "")}
{rules}
"""


def silent_scale_fallback_line(profile: dict[str, Any]) -> str:
    """无 LLM 面板文案时的短句（无声刻度区）。"""
    lv = int(profile.get("trust_level", 3))
    if lv <= 1:
        return "她把你挡在门外——话到嘴边也咽回去，你的分量还轻得像一阵风。"
    if lv == 2:
        return "她在听与不信之间徘徊；再多几次同向的真心，天平才会慢慢偏过去。"
    if lv == 3:
        return "她愿意把你的话放进秤里称一称——未必立刻照做，却也不再当耳旁风。"
    if lv == 4:
        return "她把最软的一处也递过来了；接下来每一句话，都会在她心里留得更久。"
    return "信道那头的话，此刻成了她行动里最先参考的那一声。"
