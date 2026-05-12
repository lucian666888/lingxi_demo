from __future__ import annotations

import copy
import json
import logging
import re
from collections import Counter
from typing import Any

logger = logging.getLogger(__name__)

from app.deepseek_settings_store import effective_llm_max_tokens_and_temperature
from app.llm_deepseek import call_deepseek_chat, deepseek_configured, parse_llm_json
from app.parser import Beat
from app.upload_storage import _script_sha256

# 单次 API 发送「整部剧本」的体量上限（字符）；超出则按场次分多块，模型逐块阅读后再合并
FULL_SINGLE_CALL_CHARS = 100_000
CHUNK_BUDGET_MIN = 38_000
CHUNK_BUDGET_MAX = 70_000
MAX_CHUNK_CALLS = 18

_INFER_SYSTEM = """你是剧本分析助手，只做结构化提取，不续写、不改写剧情正文。
你必须基于用户给出的剧本文本（可能是整部）识别适合作为「观众在信道私信对象」的角色：在剧中有明确身份或立场、可被想象为正在读信的人。
输出必须是单个 JSON 对象（不要 Markdown 代码块，不要其它说明文字），结构如下：
{
  "characters": [
    {
      "id": "拉丁小写标识，如 cui_yuan",
      "name": "中文称呼",
      "role": "主角|配角|君主|叙述者等",
      "persona": "仅据小说正文可支撑的一句话：气质、内在矛盾与典型说话方式（不写剧情流水账、不罗列场次）",
      "boundary_notes": "观众与其对话时，该角色不应轻易做的事（结合身份与剧情）",
      "keywords_trust": ["可选", "若干"],
      "keywords_distrust": ["可选"],
      "trust_initial": {"trust_level": 1-5},
      "local_memory": "第三人称摘要：仅依据剧本可推出的、故事开局时该角色已知的事实、人物关系、处境与情绪；120 字以内；不得编造剧本未出现的情节"
    }
  ],
  "default_character_id": "与 characters 中某一项 id 相同"
}

硬性规则：
1. characters 长度 1～6；优先选对白多或推动冲突的角色。
2. 每个 id 必须匹配 ^[a-z][a-z0-9_]{1,31}$ ，全剧本 id 不重复。
3. keywords 可为空数组；persona、boundary_notes、local_memory 不可为空字符串。
4. trust_initial 可选：{"trust_level":1-5} 表示开局对观众的信任度（1 完全不信任 … 5 完全信任）；缺省时由系统用默认值 3（中立）。
5. 若剧本几乎无角色名，可输出 1 人 id 为 narrator ，name 为「剧中人」，local_memory 概括已读到的情境。
6. **name 只能是剧中称呼/姓名本身（通常 2～8 个汉字，可含间隔号「·」），严禁把动作、神态、对白续写写进 name**（错误示例：「林微当时慌了神」；正确：「林微」）。动作描写请只写在 persona 或 local_memory。**下游会原样使用你输出的 name 作为界面人名，不会替你截断或改写；请务必一次写对。**
"""

_PARTIAL_SYSTEM = """你是剧本角色抽取助手。用户会给你**同一部长剧本中的一个连续片段**（按顺序的第 i 部分）。
请你**完整阅读该片段**，列出其中出现的、适合作为「观众可在信道私信」的角色（有对白或明确在场、可被想象为读信的人）。
输出**单个 JSON**（不要 Markdown）：{"candidates":[{"name":"仅姓氏+名或常用称呼，不要动作描写","role_hint":"一句话定位"}]}
若无合适人选则 candidates 为空数组。只输出 JSON。name 字段禁止出现「当时」「咬了」「沉默」等叙事用语。"""

_MERGE_SYSTEM = """你是剧本角色统筹助手。用户会给你同一剧本多个顺序片段中分别抽取的候选角色结果（模型原始输出拼接），并附开篇/末尾摘录。
这些片段按顺序合起来覆盖整部剧本。请合并去重（同名合并），结合全部信息输出**一份**最终 JSON（不要 Markdown），结构如下：
{
  "characters": [
    {
      "id": "拉丁小写标识",
      "name": "中文称呼",
      "role": "主角|配角等",
      "persona": "仅据小说正文可支撑的气质、矛盾与说话方式（不作剧情复述列举）",
      "boundary_notes": "观众对话时不应强迫其做的事",
      "keywords_trust": [],
      "keywords_distrust": [],
      "trust_initial": {"trust_level": 1-5},
      "local_memory": "第三人称：开局时该角色已知事实与处境；勿编造未出现情节"
    }
  ],
  "default_character_id": "与 characters 中某一项 id 相同"
}
硬性规则：characters 长度 1～6；id 匹配 ^[a-z][a-z0-9_]{1,31}$ 且不重复；persona、boundary_notes、local_memory 非空；**name 仅人名或称呼（2～8 字为宜），不得含叙事、动作、对白片段**。
"""

# 附在用户消息末尾，强化「name 字段」契约（由模型遵守，服务端不改写模型返回的 name）
_NAME_FIELD_USER_REMINDER = (
    "\n\n【输出前自检】JSON 里每条角色的 name（以及分片抽取里 candidates 的 name）"
    "只能是剧中如何称呼此人（如「林微」「张局」），不得写入动作、对白或剧情句；"
    "叙事内容请放在 persona、local_memory、boundary_notes 或 role_hint。"
)

_BRIDGE_ADJUDICATOR_SYSTEM = """你是剧本「接通对象」裁定助手。用户会给你一段剧本文摘，以及若干候选对象（每条有 id 与 name）。
请**只依据剧本**判断：其中哪些 name 表示**适合观众在信道私信的对象**——包括
- 剧中人物的真实姓名或稳定称呼；
- 无全名也可指认的职业/机构角色（如警方、医生、班长、张教授）。

必须**剔除**：家具与器物、纯环境地点、抽象情绪或性格词、叙事意象、从对白里误切出来的非人名片段等。
典型错误 name（对应 id **不得**出现在 keep）：如「衣柜」「固执」「走廊」「真相」——它们是物件或抽象词，不是可私信的人物。

输出**单个 JSON**（不要 Markdown，不要其它说明）：{"keep":["id1","id2",...]}
- keep 中的每个字符串**必须**与输入候选里的某个 id **完全一致**（逐字相同），顺序表示推荐优先级（越靠前越适合作为默认接通对象）。
- keep 长度须在 1～6 之间；若无人适合接通，输出 {"keep":[]}。
"""

_DEEPSEEK_DISPLAY_NAME_BATCH_SYSTEM = """你是剧本人物「界面展示称呼」裁定助手。用户会给你剧本文摘和一组 {id, name}：
- name 可能来自本地启发式、也可能来自上游模型；可能是叙事句、舞台说明、对白碎片，或已经正确的姓名/头衔。
你的任务：**只依据剧本**，为每个 id 给出观众在接通列表里应看到的称呼——真实姓名、昵称或简短头衔（如「张教授」「警方」），长度 2～10 个汉字，可含间隔号「·」。若当前 name 已经是合格称呼且与剧本一致，可保持不变。
输出**单个 JSON 对象**（不要 Markdown）：{"names":[{"id":"…","name":"…"}, …]}。
必须**恰好**覆盖用户给出的全部 id：不可增删 id、不可改 id 字符串；顺序不限。
每条 name 不得含逗号、句号、分号或引号；不得描写动作或剧情句。
必须是剧中人物姓名、常用称呼，或「警方」「李教授」类可对话的职业/机构称呼；不要输出家具、抽象情绪、纯环境词（如衣柜、固执、走廊）。"""


def _sanitize_id(raw: str, fallback: str) -> str:
    x = re.sub(r"[^a-z0-9_]+", "_", (raw or "").lower().strip("_"))
    x = re.sub(r"_+", "_", x).strip("_")
    if not x or not ("a" <= x[0] <= "z"):
        return fallback
    return x[:32] if len(x) <= 32 else x[:32]


def _as_str_list(v: Any) -> list[str]:
    if not isinstance(v, list):
        return []
    out: list[str] = []
    for it in v:
        s = str(it).strip()
        if s:
            out.append(s)
    return out[:24]


def character_display_name_violates_contract(name: str) -> bool:
    """人名/称呼契约：含逗句号或典型叙事块则视为无效（需模型纠错或更好启发式）。"""
    s = (name or "").strip()
    if not s:
        return False
    if len(s) > 12:
        return True
    if re.search(r"[，。；、]", s):
        return True
    # 仅当整段 name 较长时再命中叙事短语（避免误判「指尖」等二字）
    if len(s) >= 5 and re.search(
        r"(眼睛一亮|就在这时|摇了摇头|连忙追问|温柔地说|低声|发颤|轻声说|缓缓|骤然|下意识|"
        r"声音从身后|笑了笑|冷冷|怒吼|喃喃|身体一|心脏骤|指尖开始|回过头)",
        s,
    ):
        return True
    return False


# 明显不是「接通对象」的物体、抽象词、场景碎片（启发式频次与模型偶发误检）
_BRIDGE_CHARACTER_DENYLIST: frozenset[str] = frozenset(
    {
        "衣柜", "固执", "走廊", "地下室", "储物柜", "笔记本", "真相", "秘密", "照片", "阳光",
        "脚步", "声音", "心里", "指尖", "沉默", "灯光", "门牌", "钥匙", "手机", "电梯",
        "天台", "窗口", "窗帘", "口罩", "手套", "现场", "线索", "证据", "监控", "日记",
        "失踪", "实验", "午休", "三天", "一阵", "一声", "一股", "一把", "一张", "一封",
        "一种", "一直", "一次", "一句", "一定", "一旁", "一段", "一件", "笔记",
        "下室", "地底", "物柜", "储物", "张教", "突然", "然后", "但是", "因为",
        "所以", "如果", "已经", "还是", "可以", "知道", "没有", "不是", "什么", "怎么",
        "这样", "那样", "自己", "他们", "她们", "他的", "她的", "心里", "脸上", "身上",
    }
)

# 无姓氏也可作为接通对象的机构/职业称呼（整词匹配，2～4 字）
_STANDALONE_ROLE_LABELS: frozenset[str] = frozenset(
    {
        "警方", "校方", "院方", "医生", "护士", "律师", "记者", "法医", "保安", "司机",
        "警官", "狱警", "教练", "门卫", "宿管", "班长", "校长", "书记", "村长", "群主",
        "母亲", "父亲", "哥哥", "姐姐", "弟弟", "妹妹", "外公", "外婆", "爷爷", "奶奶",
        "房东", "鬼魂", "恶灵", "怨灵",
    }
)

# 「姓/称谓 + 职业后缀」：至少比后缀多一个字（如 张教授、李警官）
_ROLE_TITLE_SUFFIXES: tuple[str, ...] = (
    "教授", "老师", "警官", "警察", "局长", "所长", "队长", "部长", "主任", "校长",
    "班主任", "班长", "同学", "医生", "护士", "记者", "律师", "法医", "保安", "司机",
    "教练", "狱警", "书记", "村长", "总长", "门卫", "宿管", "院长", "护士长",
    "探长", "警员", "辅警", "法官", "庭长", "翻译", "导游", "店员",
)

# 常见单姓（用于接受二字「姓+名」；减少「固执」等形容词入列）
_COMMON_SURNAMES_ONE: frozenset[str] = frozenset(
    "赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜戚谢邹喻柏水窦章云苏潘葛范彭郎鲁韦昌马苗凤花方俞任袁柳酆鲍史唐费廉岑薛雷贺倪汤滕殷罗毕郝邬安常乐于时傅皮卞齐康伍余元卜顾孟平黄穆萧尹姚邵湛汪祁毛禹狄米贝明臧计伏成戴谈宋茅庞熊纪舒屈项祝董梁杜阮蓝闵席季麻强贾路娄危江童颜郭梅盛林刁钟徐邱骆高夏蔡田樊胡凌霍虞万支柯昝管卢莫经房裘缪干解应宗丁宣邓郁杭洪包诸左石崔程嵇邢裴陆荣翁荀羊惠甄芮羿储靳汲郗班仰秋仲伊宫仇甘钭厉戎闾丘司徒尉迟皇甫南宫诸葛东方西门"
)

_COMPOUND_SURNAMES_2: frozenset[str] = frozenset(
    {
        "欧阳", "司马", "上官", "诸葛", "司徒", "司空", "尉迟", "公孙", "慕容", "令狐",
        "宇文", "长孙", "东方", "南宫", "皇甫", "东郭", "南门", "西门",
    }
)


def is_plausible_bridge_character_label(name: str) -> bool:
    """
    接通对象展示名：须像「人名」或「无全名时的职业/机构称呼」，过滤物体、抽象形容词、叙事碎片。
    用于启发式频次与模型 JSON 归一化后的二次校验（DeepSeek 裁定名仍会再走契约，但可挡明显错类）。
    """
    s = (name or "").strip()
    if len(s) < 2 or len(s) > 12:
        return False
    if character_display_name_violates_contract(s):
        return False
    if s in _BRIDGE_CHARACTER_DENYLIST:
        return False
    if s in _STANDALONE_ROLE_LABELS:
        return True
    if s in _COMPOUND_SURNAMES_2:
        return True
    for suf in _ROLE_TITLE_SUFFIXES:
        ls = len(suf)
        if len(s) > ls and s.endswith(suf):
            return True
    if len(s) == 2:
        if s[0] in _COMMON_SURNAMES_ONE:
            return True
        return False
    if 3 <= len(s) <= 8:
        if not re.fullmatch(r"[\u4e00-\u9fff·]+", s):
            return False
        if any(x in s for x in ("的", "了", "着", "地", "得")):
            return False
        # 短串若以常见物件/场所语素结尾，多为环境描写而非人
        if len(s) <= 4 and re.search(r"(柜|梯|室|廊|道|窗|床|箱|包|门|灯|锁|墙)$", s):
            return False
        return True
    return False


def filter_bridge_character_rows(rows: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """
    移除 name 不符合「接通对象」契约的行（家具、抽象性格词、叙事碎片等），顺序不变。
    用于磁盘缓存恢复、模型二次裁定之后：模型只按 id 筛选时仍可能保留误标 name，须再挡一层。
    """
    out: list[dict[str, Any]] = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        nm = str(r.get("name") or "").strip()
        if not nm or not is_plausible_bridge_character_label(nm):
            continue
        out.append(r)
    return out


def _deepseek_batch_normalize_display_names(
    chars: list[dict[str, Any]], script_text: str
) -> list[dict[str, Any]] | None:
    """调用 DeepSeek：仅根据剧本统一裁定每个 id 的展示用 name；失败返回 None。"""
    if not chars or not deepseek_configured():
        return None
    excerpt = (script_text or "").strip()
    if len(excerpt) > 14000:
        excerpt = excerpt[:7000] + "\n……（中略）……\n" + excerpt[-7000:]
    payload = [{"id": str(c.get("id") or ""), "name": str(c.get("name") or "")} for c in chars if c.get("id")]
    if len(payload) != len(chars):
        return None
    _te, _mt = effective_llm_max_tokens_and_temperature("article_gen", budget_max_tokens=1200)
    raw = call_deepseek_chat(
        _DEEPSEEK_DISPLAY_NAME_BATCH_SYSTEM,
        "请根据剧本摘录，为下列每个 id 裁定规范的界面展示称呼，并输出 JSON names 数组。\n\n【剧本摘录】\n"
        + excerpt
        + "\n\n【当前 id 与暂定 name】\n"
        + json.dumps(payload, ensure_ascii=False),
        timeout=120.0,
        max_tokens=_mt,
        temperature=_te,
    )
    parsed = parse_llm_json(raw) if raw else None
    if not isinstance(parsed, dict):
        return None
    arr = parsed.get("names")
    if not isinstance(arr, list) or len(arr) < len(chars):
        return None
    by_id: dict[str, str] = {}
    for it in arr:
        if not isinstance(it, dict) or not it.get("id"):
            continue
        cid = str(it["id"])
        nm = str(it.get("name") or "").strip()
        if not nm or character_display_name_violates_contract(nm) or not is_plausible_bridge_character_label(nm):
            return None
        by_id[cid] = nm
    need = {str(c.get("id")) for c in chars if c.get("id")}
    if need != set(by_id.keys()):
        return None
    out: list[dict[str, Any]] = []
    for c in chars:
        cc = dict(c)
        cid = str(cc.get("id") or "")
        cc["name"] = by_id[cid]
        out.append(cc)
    return out


def _apply_deepseek_display_names_if_configured(
    chars: list[dict[str, Any]],
    script_text: str,
    meta: dict[str, Any],
    *,
    tag: str,
    force: bool = False,
) -> list[dict[str, Any]]:
    """
    force=False：仅当本地契约判定 name 有问题时才调用 DeepSeek（用于上游已做过全文角色推断时省一次请求）。
    force=True：只要配置了密钥就调用 DeepSeek 裁定展示称呼（用于启发式/兜底列表，把人名评判交给模型）。
    """
    if not chars or not deepseek_configured():
        return chars
    if len(chars) == 1 and str(chars[0].get("id") or "") == "narrator":
        return chars
    if not force and not any(
        character_display_name_violates_contract(str(c.get("name") or "")) for c in chars
    ):
        return chars
    fixed = _deepseek_batch_normalize_display_names(chars, script_text)
    if fixed:
        note = str(meta.get("note") or "").strip()
        meta["note"] = (note + "；" if note else "") + f"人物称呼已由 DeepSeek 裁定（{tag}）"
        return fixed
    note = str(meta.get("note") or "").strip()
    if force:
        meta["note"] = (note + "；" if note else "") + "DeepSeek 称呼裁定未返回有效结果，沿用本地推测"
    else:
        meta["note"] = (note + "；" if note else "") + "name 未通过契约校验且 DeepSeek 纠错未成功，请检查剧本或密钥"
    return chars


def _maybe_repair_character_names(
    chars: list[dict[str, Any]], script_text: str, meta: dict[str, Any], *, tag: str
) -> list[dict[str, Any]]:
    return _apply_deepseek_display_names_if_configured(chars, script_text, meta, tag=tag, force=False)


def _deepseek_adjudicate_bridge_targets(
    script_text: str, rows: list[dict[str, Any]]
) -> list[dict[str, Any]] | None:
    """
    用 DeepSeek 在候选角色行上做「是否适合作为接通对象」的二次裁定（按 id 筛选并重排）。
    失败或返回空 keep 时返回 None，由调用方保留原列表。
    """
    if not rows or not deepseek_configured():
        return None
    if len(rows) == 1 and str(rows[0].get("id") or "") == "narrator":
        return None
    excerpt = (script_text or "").strip()
    if len(excerpt) > 12000:
        excerpt = excerpt[:6000] + "\n……（中略）……\n" + excerpt[-6000:]
    by_id: dict[str, dict[str, Any]] = {}
    payload: list[dict[str, str]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        rid = str(r.get("id") or "").strip()
        if not rid:
            continue
        nm = str(r.get("name") or "").strip()
        by_id[rid] = r
        payload.append({"id": rid, "name": nm})
    if not payload:
        return None
    _te, _mt = effective_llm_max_tokens_and_temperature("article_gen", budget_max_tokens=900)
    raw = call_deepseek_chat(
        _BRIDGE_ADJUDICATOR_SYSTEM,
        "【剧本摘录】\n"
        + excerpt
        + "\n\n【候选 id 与 name】\n"
        + json.dumps(payload, ensure_ascii=False),
        timeout=90.0,
        max_tokens=_mt,
        temperature=_te,
    )
    if not raw:
        logger.warning("bridge_character_adjudication: DeepSeek 无返回（密钥/网络/超时），沿用候选列表")
        return None
    parsed = parse_llm_json(raw) if raw else None
    if not isinstance(parsed, dict):
        logger.warning("bridge_character_adjudication: JSON 解析失败，模型片段：%s", (raw or "")[:200])
        return None
    keep = parsed.get("keep")
    if not isinstance(keep, list) or not keep:
        logger.warning("bridge_character_adjudication: keep 为空或无效，沿用候选列表")
        return None
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in keep:
        rid = str(item).strip() if not isinstance(item, dict) else str((item or {}).get("id") or "").strip()
        if not rid or rid in seen or rid not in by_id:
            continue
        seen.add(rid)
        row = copy.deepcopy(by_id[rid])
        nm = str(row.get("name") or "").strip()
        if not is_plausible_bridge_character_label(nm):
            continue
        out.append(row)
        if len(out) >= 6:
            break
    return out if out else None


def _bridge_targets_order_from_disk_cache(
    script_text: str, chars0: list[dict[str, Any]], meta: dict[str, Any]
) -> list[dict[str, Any]] | None:
    """
    characters.json 已写入 bridge_keep_ids + bridge_adj_script_sha256 且与当前剧本、角色 id 集合一致时，
    跳过接通对象裁定 API，仅按缓存顺序重排（新建/删故事线、切换线加载磁盘时避免重复计费）。
    """
    keep_cached = meta.get("bridge_keep_ids")
    sha_cached = meta.get("bridge_adj_script_sha256")
    if not isinstance(keep_cached, list) or not keep_cached:
        return None
    if not isinstance(sha_cached, str) or not sha_cached.strip():
        return None
    cur_sha = _script_sha256(script_text)
    if sha_cached != cur_sha:
        return None
    by_id: dict[str, dict[str, Any]] = {}
    for c in chars0:
        if not isinstance(c, dict):
            continue
        rid = str(c.get("id") or "").strip()
        if rid:
            by_id[rid] = c
    ids_chars = set(by_id.keys())
    ids_cached = {str(x).strip() for x in keep_cached if str(x).strip()}
    if ids_chars != ids_cached:
        return None
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in keep_cached:
        rid = str(item).strip()
        if not rid or rid in seen or rid not in by_id:
            continue
        seen.add(rid)
        out.append(copy.deepcopy(by_id[rid]))
    return out if out else None


def _maybe_adjudicate_bridge_targets_with_llm(
    script_text: str, chars: list[dict[str, Any]], meta: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """在已配置 DeepSeek 时，对最终角色行做一次「接通对象」列表裁定。"""
    chars0 = filter_bridge_character_rows(chars)
    if not chars0:
        t = (script_text or "").strip()
        chars0 = _heuristic_characters(t) if t else []
    if not chars0:
        return []
    if not deepseek_configured():
        return chars0
    if len(chars0) == 1 and str(chars0[0].get("id") or "") == "narrator":
        return chars0
    meta_mut = meta if meta is not None else {}
    cached_order = _bridge_targets_order_from_disk_cache(script_text, chars0, meta_mut)
    if cached_order is not None:
        from app.llm_deepseek import write_api_using_bendi

        write_api_using_bendi(
            "bridge_adjudicate_cache",
            "接通对象裁定命中本地缓存（bridge_keep_ids + 剧本 SHA），未向 DeepSeek 发送 HTTP。",
            detail="按 characters.json / character_inference 中已保存的 keep 顺序重排接通列表。",
            extra={
                "candidate_count": len(chars0),
                "keep_ids": [str(c.get("id") or "") for c in cached_order],
                "script_sha256": _script_sha256(script_text),
            },
        )
        return cached_order
    adj = _deepseek_adjudicate_bridge_targets(script_text, chars0)
    if not adj:
        return chars0
    adj = filter_bridge_character_rows(adj)
    if not adj:
        return chars0
    if meta is not None:
        n0 = str(meta.get("note") or "").strip()
        meta["note"] = (n0 + "；" if n0 else "") + "接通对象已由模型二次裁定（仅保留适合私信的人物或职业角色）。"
        meta["bridge_keep_ids"] = [str(c.get("id") or "").strip() for c in adj if c.get("id")]
        meta["bridge_adj_script_sha256"] = _script_sha256(script_text)
    d0 = str(meta.get("default_character_id") or "").strip() if meta is not None else ""
    kept_ids = {str(c.get("id") or "") for c in adj}
    if meta is not None and d0 and d0 not in kept_ids:
        meta["default_character_id"] = str(adj[0].get("id") or "").strip() or d0
    return adj


_BIGRAM_STOP = {
    "这个",
    "一个",
    "她的",
    "他的",
    "他们",
    "她们",
    "自己",
    "起来",
    "下去",
    "心里",
    "这样",
    "那样",
    "什么",
    "怎么",
    "如果",
    "已经",
    "还是",
    "可以",
    "知道",
    "没有",
    "不是",
    "因为",
    "所以",
    "但是",
    "然后",
    "直到",
    "突然",
    "手里",
    "身后",
    "脸上",
    "身上",
    "嘴里",
    "地上",
    "眼里",
    "面前",
    "问到",
    "想起",
    "走到",
    "拿起",
    "放下",
    "看着",
    "看到",
    "听到",
    "回到",
    "不能",
    "不敢",
    "不知",
    "不会",
    "不该",
    "还有",
    "只要",
    "只是",
    "只能",
    "阳光",
    "实验",
    "照片",
    "警方",
    "笔记本",
    "地下室",
    "储物柜",
    "储物",
    "物柜",
    "走廊",
    "学校",
    "声音",
    "脚步",
    "三天",
    "后来",
    "午休",
    "走进",
    "走出",
    "坐在",
    "站在",
    "实验",
    "秘密",
    "真相",
    "地下",
    "指尖",
    "猛地",
    "再也",
    "大声",
    "连忙",
    "笔记",
    "记本",
    "教授",
    "张教",
    "下室",
    "地底",
    "一种",
    "一直",
    "一次",
    "一句",
    "一定",
    "一声",
    "一阵",
    "一股",
    "一把",
    "一张",
    "一封",
    "一件",
    "一段",
    "一旁",
}


def _han_bigram_ok(bg: str) -> bool:
    if len(bg) != 2:
        return False
    if bg in _BIGRAM_STOP:
        return False
    second_bad = set("的地得着了过与及或的在是有就也不很没对被把让从向给的和与对还")
    if bg[1] in second_bad or bg[0] in "这那其每各整该被":
        return False
    return True


def _names_from_script_frequency(script_text: str, *, limit: int = 6) -> list[str]:
    """小说体剧本：从高频 2～3 字汉字串推测主要人物称呼（启发式，无模型时）。"""
    t = re.sub(r"[\s\n\r\u3000]", "", script_text or "")
    if len(t) < 20:
        return []
    c3: Counter[str] = Counter()
    for i in range(len(t) - 2):
        w = t[i : i + 3]
        if all("\u4e00" <= w[j] <= "\u9fff" for j in range(3)):
            c3[w] += 1
    c2: Counter[str] = Counter()
    for i in range(len(t) - 1):
        w = t[i : i + 2]
        if "\u4e00" <= w[0] <= "\u9fff" and "\u4e00" <= w[1] <= "\u9fff":
            c2[w] += 1
    picked: list[str] = []

    def add_name(w: str) -> None:
        if not w or w in picked or len(picked) >= limit:
            return
        if not is_plausible_bridge_character_label(w):
            return
        # 去掉已被本条完全包含的较短候选（如先有「张教」再收「张教授」）
        picked[:] = [p for p in picked if p not in w]
        if any(w in p for p in picked):
            return
        picked.append(w)

    # 先三字头衔（避免「张教授」被拆成高频二字碎片）
    for w, n in c3.most_common(40):
        if n < 3:
            break
        if len(w) > 5 or "的" in w or "了" in w or "地" in w:
            continue
        if w.endswith(("教授", "警察")) or (w.endswith("班长") and len(w) <= 4) or w.endswith("同学"):
            add_name(w)

    # 再二字人名：先满足高频核心角色；超出 4 人后再收录须明显提高频次，减少「失踪」「有一」等叙事词
    for w, n in c2.most_common(80):
        if not _han_bigram_ok(w):
            continue
        thresh = 5 if len(picked) < 4 else 12
        if n < thresh:
            break
        add_name(w)

    return picked


def _normalize_char_list(raw_list: list[Any], default_id: Any) -> tuple[list[dict[str, Any]], str | None]:
    used: set[str] = set()
    out: list[dict[str, Any]] = []
    for i, item in enumerate(raw_list[:8]):
        if not isinstance(item, dict):
            continue
        raw_nm = str(item.get("name") or "").strip()
        if raw_nm and not is_plausible_bridge_character_label(raw_nm):
            continue
        name = raw_nm or f"角色{i + 1}"
        base = _sanitize_id(str(item.get("id") or ""), f"c{i}")
        cid = base
        n = 0
        while cid in used:
            n += 1
            cid = f"{base}_{n}"[:32]
        used.add(cid)
        persona = str(item.get("persona") or "谨慎、有戒心。").strip()
        boundary = str(item.get("boundary_notes") or "拒绝明显违背身份与现场安全的指令。").strip()
        mem = str(item.get("local_memory") or "").strip()
        if not mem:
            mem = f"（开局）{name}身处当前戏情之中，对神秘信道尚不了解。"
        role = str(item.get("role") or "角色").strip()
        row: dict[str, Any] = {
            "id": cid,
            "name": name,
            "role": role,
            "persona": persona,
            "boundary_notes": boundary,
            "keywords_trust": _as_str_list(item.get("keywords_trust")),
            "keywords_distrust": _as_str_list(item.get("keywords_distrust")),
            "local_memory": mem[:400],
        }
        ti = item.get("trust_initial")
        if isinstance(ti, dict):
            try:
                if ti.get("trust_level") is not None:
                    row["trust_initial"] = {"trust_level": max(1, min(5, int(ti.get("trust_level", 3))))}
                elif any(k in ti for k in ("judgment", "goodwill", "reliability")):
                    from app.trust_levels import migrate_jgr_to_level

                    row["trust_initial"] = {
                        "trust_level": migrate_jgr_to_level(
                            int(ti.get("judgment", 30)),
                            int(ti.get("goodwill", 50)),
                            int(ti.get("reliability", 20)),
                        )
                    }
            except (TypeError, ValueError):
                pass
        out.append(row)
    if not out:
        return [], None
    dflt = str(default_id or "").strip()
    if dflt not in used:
        dflt = out[0]["id"]
    return out, dflt


def _beat_chunks(beats: list[Beat], budget: int) -> list[str]:
    if not beats:
        return []
    out: list[str] = []
    buf: list[str] = []
    size = 0
    for b in beats:
        piece = f"## {b.title}\n{b.body}\n"
        if size + len(piece) > budget and buf:
            out.append("\n".join(buf))
            buf = [piece]
            size = len(piece)
        else:
            buf.append(piece)
            size += len(piece)
    if buf:
        out.append("\n".join(buf))
    return out


def _fallback_split(script_text: str, budget: int) -> list[str]:
    t = script_text or ""
    if len(t) <= budget:
        return [t]
    chunks: list[str] = []
    start = 0
    while start < len(t):
        end = min(start + budget, len(t))
        if end < len(t):
            nl = t.rfind("\n", start + budget // 3, end)
            if nl > start:
                end = nl + 1
        chunks.append(t[start:end])
        start = end
    return chunks


def _chunk_budget(script_len: int) -> int:
    if script_len <= FULL_SINGLE_CALL_CHARS:
        return script_len
    est_parts = max(1, min(MAX_CHUNK_CALLS, script_len // CHUNK_BUDGET_MIN + 1))
    return max(CHUNK_BUDGET_MIN, min(CHUNK_BUDGET_MAX, script_len // est_parts + 1024))


def _deepseek_infer_chars(
    script_text: str, beats: list[Beat] | None
) -> tuple[list[dict[str, Any]], dict[str, Any]] | None:
    meta: dict[str, Any] = {"source": "deepseek", "note": None}
    text = script_text or ""
    bt = beats or []

    if len(text) <= FULL_SINGLE_CALL_CHARS:
        _te, _mt = effective_llm_max_tokens_and_temperature("article_gen", budget_max_tokens=4500)
        raw = call_deepseek_chat(
            _INFER_SYSTEM,
            f"以下为**完整剧本文本**（共约 {len(text)} 字）。请先通读全文，再输出 JSON：\n\n{text}{_NAME_FIELD_USER_REMINDER}",
            timeout=240.0,
            max_tokens=_mt,
            temperature=_te,
        )
        parsed = parse_llm_json(raw) if raw else None
        if isinstance(parsed, dict):
            raw_chars = parsed.get("characters")
            if isinstance(raw_chars, list) and raw_chars:
                chars, dflt = _normalize_char_list(raw_chars, parsed.get("default_character_id"))
                if chars:
                    meta["default_character_id"] = dflt
                    meta["note"] = "已通读全文（单次请求）"
                    chars = _maybe_repair_character_names(chars, text, meta, tag="全文推断")
                    chars = _maybe_adjudicate_bridge_targets_with_llm(text, chars, meta)
                    return chars, meta
        return None

    budget = _chunk_budget(len(text))
    chunks = _beat_chunks(bt, budget) if bt else _fallback_split(text, budget)
    if not chunks:
        chunks = [text]
    if len(chunks) > MAX_CHUNK_CALLS:
        budget = len(text) // MAX_CHUNK_CALLS + 2048
        chunks = _beat_chunks(bt, budget) if bt else _fallback_split(text, budget)

    use = chunks[:MAX_CHUNK_CALLS]
    partials: list[str] = []
    for i, ch in enumerate(use):
        _te, _mt = effective_llm_max_tokens_and_temperature("article_gen", budget_max_tokens=2400)
        raw_p = call_deepseek_chat(
            _PARTIAL_SYSTEM,
            f"（整部剧本的第 {i + 1}/{len(use)} 部分，约 {len(ch)} 字符）\n\n{ch}{_NAME_FIELD_USER_REMINDER}",
            timeout=180.0,
            max_tokens=_mt,
            temperature=_te,
        )
        partials.append(raw_p or "{}")

    bundle = "\n\n---下一片段抽取---\n\n".join(partials)
    head = text[:8000]
    tail = text[-8000:] if len(text) > 16000 else ""
    merge_user = (
        f"整部剧本约 {len(text)} 字；模型共分 {len(use)} 段阅读。以下为各段抽取的原始输出：\n\n{bundle}\n\n"
        f"开篇摘录：\n{head}\n\n"
        + (f"末尾摘录：\n{tail}\n" if tail else "")
        + _NAME_FIELD_USER_REMINDER
    )
    _te_m, _mt_m = effective_llm_max_tokens_and_temperature("article_gen", budget_max_tokens=4800)
    raw_m = call_deepseek_chat(_MERGE_SYSTEM, merge_user, timeout=240.0, max_tokens=_mt_m, temperature=_te_m)
    parsed_m = parse_llm_json(raw_m) if raw_m else None
    if isinstance(parsed_m, dict):
        raw_chars = parsed_m.get("characters")
        if isinstance(raw_chars, list) and raw_chars:
            chars, dflt = _normalize_char_list(raw_chars, parsed_m.get("default_character_id"))
            if chars:
                meta["default_character_id"] = dflt
                meta["note"] = f"已分 {len(use)} 段通读后合并"
                chars = _maybe_repair_character_names(chars, text, meta, tag="分片合并")
                chars = _maybe_adjudicate_bridge_targets_with_llm(text, chars, meta)
                return chars, meta
    return None


def heuristic_characters_fallback(script_text: str) -> list[dict[str, Any]]:
    """无模型或推断失败时由会话层显式调用的本地抽取。"""
    return _heuristic_characters(script_text)


def _heuristic_characters(script_text: str) -> list[dict[str, Any]]:
    """无模型时：严格「短称呼+冒号+引号」与【名】；不足时用高频 2/3 字串补人物（避免小说体叙事+：误判）。"""
    text = script_text.replace("\r\n", "\n")
    names: list[str] = []

    strict_line = re.compile(
        r"(?m)^\s*([^，。\n\s：:]{2,10})\s*[：:]\s*(?:[\x22\x27\u201c\u2018\u300c])"
    )
    for m in strict_line.finditer(text):
        n = m.group(1).strip()
        if (
            n
            and n not in names
            and not character_display_name_violates_contract(n)
            and is_plausible_bridge_character_label(n)
        ):
            names.append(n)

    for m in re.finditer(r"【([^，】\n]{2,8})】", text):
        n = m.group(1).strip()
        if (
            n
            and n not in names
            and not character_display_name_violates_contract(n)
            and is_plausible_bridge_character_label(n)
        ):
            names.append(n)

    if len(names) < 2:
        for n in _names_from_script_frequency(text):
            if n and n not in names and is_plausible_bridge_character_label(n):
                names.append(n)
            if len(names) >= 6:
                break

    names = [n for n in names if is_plausible_bridge_character_label(n)]

    if not names:
        snippet = text.strip()[:280].replace("\n", " ")
        return [
            {
                "id": "narrator",
                "name": "剧中人",
                "role": "叙述焦点",
                "persona": "对突发信息警惕，话少但会掂量利弊。",
                "boundary_notes": "拒绝侮辱性指令与明显场外剧透；可要求对方说明来意。",
                "trust_initial": {"trust_level": 3},
                "keywords_trust": ["帮你", "一起", "说实话", "别怕"],
                "keywords_distrust": ["威胁", "骗子", "闭嘴"],
                "local_memory": f"（本地推断）当前可读到的开篇情境摘要：{snippet or '剧本信息较少，仅知正身处一段未完的叙事中。'}",
            }
        ]

    out: list[dict[str, Any]] = []
    for i, name in enumerate(names[:6]):
        cid = f"u{i}"
        out.append(
            {
                "id": cid,
                "name": name,
                "role": "剧中人",
                "persona": "依据对白推断：话风随场而变，对陌生信道保持戒备。",
                "boundary_notes": "不服从明显违背身份与安全的要求；拒绝把观众臆测当事实。",
                "trust_initial": {"trust_level": 3},
                "keywords_trust": ["信任", "帮你", "一起", "说实话"],
                "keywords_distrust": ["威胁", "骗子", "滚"],
                "local_memory": f"（本地推断）{name}在已出现的对白与行为中露面；尚未与观众建立私下约定，仅知戏内已发生之事。",
            }
        )
    return out


def _infer_characters_from_script_impl(
    script_text: str,
    beats: list[Beat] | None = None,
    *,
    use_llm: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if not use_llm:
        ch = _heuristic_characters(script_text or "")
        meta0: dict[str, Any] = {"source": "heuristic", "note": None}
        ch = _apply_deepseek_display_names_if_configured(
            ch, script_text or "", meta0, tag="启发式（未跑全文推断）", force=True
        )
        ch = _maybe_adjudicate_bridge_targets_with_llm(script_text or "", ch, meta0)
        did = ch[0]["id"] if ch else "narrator"
        return ch, {
            "source": "heuristic",
            "default_character_id": did,
            "note": meta0.get("note"),
        }

    meta: dict[str, Any] = {"source": "heuristic", "note": None}

    if deepseek_configured():
        got = _deepseek_infer_chars(script_text, beats)
        if got:
            return got
        meta["note"] = "模型未返回有效角色 JSON（含全文或分块通读），已改用本地规则推断。"

    chars = _heuristic_characters(script_text or "")
    meta["default_character_id"] = chars[0]["id"] if chars else "narrator"
    chars = _apply_deepseek_display_names_if_configured(
        chars, script_text or "", meta, tag="启发式推测后", force=True
    )
    chars = _maybe_adjudicate_bridge_targets_with_llm(script_text or "", chars, meta)
    return chars, meta


def infer_characters_from_script(
    script_text: str,
    beats: list[Beat] | None = None,
    *,
    use_llm: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """
    返回 (角色列表, meta)。
    meta: source deepseek|heuristic, note 可选说明（含是否全文/分块通读）。

    展示用人名（name）在已配置 DeepSeek 时：
    - 走本地启发式或异常兜底后：会**再请求一次** API 专门裁定各 id 的称呼（见 _apply_deepseek_display_names_if_configured force=True）。
    - 全文/分片角色推断已成功：仅在本地契约发现 name 异常时再请求 API 纠错（省一次调用）；姓名字段本身仍主要来自首次推断 JSON。
    - 只要已配置 DeepSeek：在最终角色行确定后，会再调用一次 **接通对象二次裁定**（`_maybe_adjudicate_bridge_targets_with_llm`），由模型按剧本筛掉非人物项并重排。
    """
    try:
        return _infer_characters_from_script_impl(script_text, beats, use_llm=use_llm)
    except Exception:
        t = (script_text or "").strip()
        if not t:
            t = ".\n"
        meta_err: dict[str, Any] = {"source": "heuristic", "note": "解析过程异常，已使用本地兜底。"}
        ch = _heuristic_characters(t)
        ch = _apply_deepseek_display_names_if_configured(ch, t, meta_err, tag="异常兜底", force=True)
        ch = _maybe_adjudicate_bridge_targets_with_llm(t, ch, meta_err)
        meta_err["default_character_id"] = ch[0]["id"] if ch else "narrator"
        return ch, meta_err
