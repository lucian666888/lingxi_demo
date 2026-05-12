from __future__ import annotations

import copy
import re
from typing import Any

from app.deepseek_settings_store import effective_llm_max_tokens_and_temperature
from app.llm_deepseek import call_deepseek_chat_with_creator_constraints, deepseek_configured, parse_llm_json
from app.parser import Beat

MAX_BEATS_IN_PROMPT = 36
MAX_BODY_SNIPPET = 200

_TREE_SYSTEM = """你是叙事结构分析助手。根据用户给出的「场次列表与摘录」，生成：
1) 一棵**剧情递进树**（从开端到后场，体现顺序；若某场含 VARIANT 分支语法，可在该节点下挂两条子线表示信任/不信任走向）；
2) 若干**分支转折点**说明（与剧本中实际可分叉处对应，勿编造剧本没有的抉择）。

输出**单个 JSON 对象**（不要 Markdown 代码块，不要其它文字），结构严格如下：
{
  "tree": {
    "id": "root",
    "label": "string 全剧或开篇概括（≤24字）",
    "beat_index": null,
    "kind": "root",
    "children": [ 子节点，递归同结构 ]
  },
  "branch_points": [
    {
      "id": "bp1",
      "after_beat_index": 0,
      "title": "string 转折点短标题",
      "description": "string 说明观众信道对话/态度如何与此处衔接（≤120字）",
      "branches": [
        {"key": "trusted", "label": "string 信任向含义"},
        {"key": "not_trusted", "label": "string 不信任向含义"}
      ]
    }
  ]
}

子节点字段：
- id: 小写字母数字下划线，全树唯一
- label: 根据全文概括该段的叙事要点（不必照搬场次标题）
- beat_index: **一律填 null**（此树仅梳理剧情脉络，不与正文场次跳转绑定）
- kind: root | beat | branch | outcome 之一
- children: 数组，可空

规则：
- 依据「场次摘要 + 剧本文本」整合叙事走向；勿依赖场次编号做界面锚点。
- branch_points 仅描述剧本中确有分叉潜力之处（例如含 VARIANT、或你判断的戏剧转折）；若无则 branch_points 可为 []。
- 树以**一条主线递进**为主，分支用 children 表达，不要生成循环。
"""


def _beats_summary(beats: list[Beat]) -> str:
    lines: list[str] = []
    n = min(len(beats), MAX_BEATS_IN_PROMPT)
    for b in beats[:n]:
        flag = " [含VARIANT分支语法]" if "{{VARIANT:" in (b.body or "") else ""
        sn = (b.body or "").replace("\r", "").replace("\n", " ").strip()[:MAX_BODY_SNIPPET]
        lines.append(f"场次 [{b.index}] 《{b.title}》{flag}\n  摘录：{sn}")
    if len(beats) > n:
        lines.append(f"… 共 {len(beats)} 场，此处仅列前 {n} 场。")
    return "\n".join(lines)


def _heuristic_tree(beats: list[Beat]) -> dict[str, Any]:
    """线性递进 + VARIANT 处生成分支点说明。"""
    branch_points: list[dict[str, Any]] = []
    if not beats:
        return {
            "tree": {
                "id": "root",
                "label": "（无场次）",
                "beat_index": None,
                "kind": "root",
                "children": [],
            },
            "branch_points": [],
        }

    def chain_from(i: int) -> dict[str, Any]:
        b = beats[i]
        kids: list[dict[str, Any]] = []
        if i < len(beats) - 1:
            kids.append(chain_from(i + 1))
        if "{{VARIANT:" in (b.body or ""):
            branch_points.append(
                {
                    "id": f"bp_{b.index}",
                    "after_beat_index": b.index,
                    "title": f"{b.title} · 叙事分支",
                    "description": "本场正文含 VARIANT 块；在信道与角色对话形成的信任倾向，将决定后续呈现信任向或不信任向段落。",
                    "branches": [
                        {"key": "trusted", "label": "呈现信任向 VARIANT"},
                        {"key": "not_trusted", "label": "呈现不信任向 VARIANT"},
                    ],
                }
            )
        return {
            "id": f"beat_{b.index}",
            "label": b.title,
            "beat_index": b.index,
            "kind": "beat",
            "children": kids,
        }

    root_child = chain_from(0)
    return {
        "tree": {
            "id": "root",
            "label": "剧情递进",
            "beat_index": None,
            "kind": "root",
            "children": [root_child],
        },
        "branch_points": branch_points,
    }


def _clamp_beat_index(v: Any, max_idx: int) -> int | None:
    if v is None:
        return None
    try:
        i = int(v)
    except (TypeError, ValueError):
        return None
    if i < 0 or i > max_idx:
        return None
    return i


def _sanitize_tree_node(node: Any, max_beat: int, used_ids: set[str]) -> dict[str, Any] | None:
    if not isinstance(node, dict):
        return None
    raw_id = str(node.get("id") or "").strip() or "node"
    nid = re.sub(r"[^a-zA-Z0-9_]+", "_", raw_id).lower().strip("_")[:40] or "node"
    base = nid
    k = 0
    while nid in used_ids:
        k += 1
        nid = f"{base}_{k}"[:40]
    used_ids.add(nid)
    label = str(node.get("label") or node.get("title") or nid)[:80]
    kind = str(node.get("kind") or "beat").lower()
    if kind not in ("root", "beat", "branch", "outcome", "branch_arm"):
        kind = "beat"
    bi = _clamp_beat_index(node.get("beat_index"), max_beat)
    raw_children = node.get("children")
    children: list[dict[str, Any]] = []
    if isinstance(raw_children, list):
        for ch in raw_children[:24]:
            sn = _sanitize_tree_node(ch, max_beat, used_ids)
            if sn:
                children.append(sn)
    return {"id": nid, "label": label, "beat_index": bi, "kind": kind, "children": children}


def _sanitize_branch_points(raw: Any, max_beat: int) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for i, item in enumerate(raw[:12]):
        if not isinstance(item, dict):
            continue
        abi = _clamp_beat_index(item.get("after_beat_index"), max_beat)
        if abi is None:
            continue
        branches = item.get("branches")
        br_list: list[dict[str, str]] = []
        if isinstance(branches, list):
            for br in branches[:4]:
                if not isinstance(br, dict):
                    continue
                key = str(br.get("key") or "").strip()[:32]
                lab = str(br.get("label") or "").strip()[:60]
                if key and lab:
                    br_list.append({"key": key, "label": lab})
        if not br_list:
            br_list = [
                {"key": "trusted", "label": "分支 A"},
                {"key": "not_trusted", "label": "分支 B"},
            ]
        out.append(
            {
                "id": str(item.get("id") or f"bp_{abi}_{i}")[:32],
                "after_beat_index": abi,
                "title": str(item.get("title") or "分支转折")[:80],
                "description": str(item.get("description") or "")[:200],
                "branches": br_list,
            }
        )
    return out


def _sanitize_llm_payload(parsed: dict[str, Any], beats: list[Beat]) -> dict[str, Any] | None:
    max_b = max(0, len(beats) - 1)
    tree_raw = parsed.get("tree")
    if not isinstance(tree_raw, dict):
        return None
    used: set[str] = set()
    tree = _sanitize_tree_node(tree_raw, max_b, used)
    if not tree:
        return None
    bps = _sanitize_branch_points(parsed.get("branch_points"), max_b)
    return {"tree": tree, "branch_points": bps}


def heuristic_tree_payload(beats: list[Beat]) -> dict[str, Any]:
    """供会话层展示「仅场次递进」结构（与 _heuristic_tree 一致，便于从 session_store 引用）。"""
    return _heuristic_tree(beats)


def _tree_max_fanout(node: Any) -> int:
    """子节点数的最大值（用于检测是否出现「分叉」）。"""
    if not isinstance(node, dict):
        return 0
    ch = node.get("children")
    if not isinstance(ch, list):
        return 0
    n = len(ch)
    deeper = max((_tree_max_fanout(c) for c in ch), default=0)
    return max(n, deeper)


def _enforce_linear_story_tree(cleaned: dict[str, Any], beats: list[Beat], meta: dict[str, Any]) -> None:
    """无观众对话时：清空 branch_points；若树出现多叉则回退为场次单链。"""
    cleaned["branch_points"] = []
    tree = cleaned.get("tree")
    if isinstance(tree, dict) and _tree_max_fanout(tree) > 1:
        h = _heuristic_tree(beats)
        cleaned["tree"] = h["tree"]
        prev = str(meta.get("note") or "").strip()
        meta["note"] = (prev + " " if prev else "") + "已按「无观众对话」单链规则收束为场次递进。"


def _sort_branch_points(payload: dict[str, Any]) -> None:
    bp = payload.get("branch_points")
    if not isinstance(bp, list):
        return
    payload["branch_points"] = sorted(
        bp,
        key=lambda x: (x.get("after_beat_index") is None, int(x.get("after_beat_index") or 0)),
    )


def infer_narrative_tree_payload(
    script_text: str,
    beats: list[Beat],
    *,
    use_llm: bool = True,
    linear_only: bool = False,
    session: Any | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """
    返回 (payload, meta)。payload 含 tree + branch_points；meta 含 source、note。
    linear_only：观众尚未在信道与角色对话时，要求单链主线（本地演示）。
    """
    meta: dict[str, Any] = {"source": "heuristic", "note": None}
    if not beats:
        h = _heuristic_tree(beats)
        _sort_branch_points(h)
        return h, meta

    summary = _beats_summary(beats)
    excerpt = (script_text or "").strip()
    if len(excerpt) > 10000:
        excerpt = excerpt[:10000] + "\n\n（…剧本文本已截断）"

    if use_llm and deepseek_configured():
        user = f"场次结构摘要：\n{summary}\n\n---\n剧本文本（可参考）：\n{excerpt}"
        if linear_only:
            user += (
                "\n\n【模式约束】观众尚未在信道与角色发送过消息。"
                "请 tree 为严格单链（除根外每个节点至多一个子节点），表示从首场到后场的主线递进；"
                "branch_points 必须为 []；不要生成平行抉择支或结局分叉。"
            )
        _te, _mt = effective_llm_max_tokens_and_temperature("clue_flow", budget_max_tokens=3200)
        raw = call_deepseek_chat_with_creator_constraints(
            _TREE_SYSTEM,
            user,
            session,
            timeout=120.0,
            max_tokens=_mt,
            temperature=_te,
        )
        parsed = parse_llm_json(raw) if raw else None
        if isinstance(parsed, dict):
            cleaned = _sanitize_llm_payload(parsed, beats)
            if cleaned and cleaned.get("tree"):
                meta["source"] = "deepseek"
                _sort_branch_points(cleaned)
                if linear_only:
                    _enforce_linear_story_tree(cleaned, beats, meta)
                return cleaned, meta
        meta["note"] = "模型未返回有效剧情树 JSON，已回退为本地结构。"

    h = _heuristic_tree(beats)
    _sort_branch_points(h)
    return h, meta


def _strip_tree_beat_navigation_links(node: Any) -> None:
    """剧情树仅作全文脉络梳理；剥离场次下标，避免前端与正文跳转绑定。"""
    if not isinstance(node, dict):
        return
    node["beat_index"] = None
    ch = node.get("children")
    if isinstance(ch, list):
        for c in ch:
            _strip_tree_beat_navigation_links(c)


def apply_narrative_tree_to_session(session: Any, *, use_llm: bool = True) -> None:
    """写入 session.narrative_tree / narrative_tree_meta。"""
    from app.session_store import has_audience_dialogue

    text = (getattr(session, "script_source_text", None) or "").strip()
    beats = list(getattr(session, "beats", []) or [])
    if not text and beats:
        text = "\n\n---\n\n".join(f"## {b.title}\n\n{b.body}" for b in beats)
    linear_only = not has_audience_dialogue(session)
    old_nt = getattr(session, "narrative_tree", None)
    old_dyn = old_nt.get("dynamic_branches") if isinstance(old_nt, dict) else None
    if not isinstance(old_dyn, list):
        old_dyn = []
    payload, meta = infer_narrative_tree_payload(
        text, beats, use_llm=use_llm, linear_only=linear_only, session=session
    )
    if not isinstance(payload.get("dynamic_branches"), list):
        payload["dynamic_branches"] = []
    if linear_only:
        payload["branch_points"] = []
        payload["dynamic_branches"] = []
    else:
        payload["dynamic_branches"] = copy.deepcopy(old_dyn)
    tree = payload.get("tree")
    if isinstance(tree, dict):
        _strip_tree_beat_navigation_links(tree)
    session.narrative_tree = payload
    session.narrative_tree_meta = meta
