"""
观众对话 → 种子池：入池、发酵、成熟阈值、收割（与支线入口检测配合）。
"""

from __future__ import annotations

import re
import uuid
from typing import Any

READINESS_THRESHOLD = 75
READINESS_MATCH_SCENE = 20
READINESS_RELATED_BOOST = 10
READINESS_DECAY = 5
READINESS_NEW_DEFAULT = 18
READINESS_SAME_DIRECTION_BOOST = 15


def _norm(s: str) -> str:
    t = (s or "").strip().lower()
    t = re.sub(r"\s+", " ", t)
    return t


def ensure_seed_pool(ns: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(ns, dict):
        return []
    sp = ns.setdefault("seed_pool", [])
    if not isinstance(sp, list):
        ns["seed_pool"] = []
        return ns["seed_pool"]
    return sp


def _direction_related(a: str, b: str) -> bool:
    a, b = _norm(a), _norm(b)
    if len(a) < 2 or len(b) < 2:
        return False
    if a in b or b in a:
        return True
    sa, sb = set(a), set(b)
    if not sa or not sb:
        return False
    inter = len(sa & sb)
    return inter / max(len(sa), len(sb)) >= 0.42


def _scene_matches_trigger(scene: str, cond: str) -> bool:
    scene_n = _norm(scene).replace(" ", "")
    cond_n = _norm(cond).replace(" ", "")
    if len(cond_n) < 2:
        return False
    if cond_n in scene_n:
        return True
    if len(cond_n) >= 4:
        for i in range(0, len(cond_n) - 3):
            chunk = cond_n[i : i + 4]
            if chunk in scene_n:
                return True
    return False


def _new_seed_id() -> str:
    return "s_" + uuid.uuid4().hex[:10]


def normalize_seed_from_llm(
    raw: dict[str, Any] | None,
    *,
    character_id: str,
    beat_index: int,
    source_input: str,
) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    content = str(raw.get("content") or raw.get("summary") or "").strip()
    if len(content) < 4:
        return None
    trig = str(raw.get("trigger_condition") or raw.get("trigger") or "与当前剧情推进相关时").strip()[:200]
    urg = str(raw.get("urgency") or "medium").strip().lower()
    if urg not in ("low", "medium", "high"):
        urg = "medium"
    direction = str(raw.get("direction") or content[:80]).strip()[:160]
    return {
        "id": _new_seed_id(),
        "content": content[:400],
        "trigger_condition": trig,
        "urgency": urg,
        "direction": direction,
        "created_round": int(beat_index),
        "created_ts": int(__import__("time").time()),
        "character_id": str(character_id),
        "source_inputs": [str(source_input or "")[:240]],
        "readiness": READINESS_NEW_DEFAULT,
        "related_seeds": [],
        "harvested": False,
    }


def add_seed_to_pool(ns: dict[str, Any], seed: dict[str, Any]) -> dict[str, Any]:
    pool = ensure_seed_pool(ns)
    for existing in pool:
        if not isinstance(existing, dict) or existing.get("harvested"):
            continue
        if _direction_related(str(existing.get("direction", "")), str(seed.get("direction", ""))):
            rs = existing.setdefault("related_seeds", [])
            if isinstance(rs, list) and seed["id"] not in rs:
                rs.append(seed["id"])
            rs2 = seed.setdefault("related_seeds", [])
            if isinstance(rs2, list) and existing.get("id") not in rs2:
                rs2.append(str(existing.get("id")))
            try:
                existing["readiness"] = min(100, int(existing.get("readiness", 0)) + READINESS_SAME_DIRECTION_BOOST)
            except (TypeError, ValueError):
                existing["readiness"] = READINESS_SAME_DIRECTION_BOOST
            try:
                seed["readiness"] = min(100, int(seed.get("readiness", 0)) + READINESS_SAME_DIRECTION_BOOST // 2)
            except (TypeError, ValueError):
                seed["readiness"] = READINESS_NEW_DEFAULT
    pool.append(seed)
    if len(pool) > 40:
        pool[:] = pool[-40:]
    return seed


def ferment_seeds(ns: dict[str, Any], scene_text: str) -> None:
    pool = ensure_seed_pool(ns)
    by_id = {str(s.get("id")): s for s in pool if isinstance(s, dict) and s.get("id")}
    for seed in pool:
        if not isinstance(seed, dict) or seed.get("harvested"):
            continue
        try:
            r = int(seed.get("readiness", 0))
        except (TypeError, ValueError):
            r = 0
        if _scene_matches_trigger(scene_text, str(seed.get("trigger_condition", ""))):
            r = min(100, r + READINESS_MATCH_SCENE)
        rel = seed.get("related_seeds") or []
        if isinstance(rel, list):
            for rid in rel:
                other = by_id.get(str(rid))
                if other and not other.get("harvested"):
                    r = min(100, r + READINESS_RELATED_BOOST)
                    break
        r = max(0, r - READINESS_DECAY)
        seed["readiness"] = r


def get_ready_seeds(pool: list[dict[str, Any]], threshold: int = READINESS_THRESHOLD) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for s in pool:
        if not isinstance(s, dict) or s.get("harvested"):
            continue
        try:
            if int(s.get("readiness", 0)) >= threshold:
                out.append(s)
        except (TypeError, ValueError):
            continue
    return out


def bump_seed_readiness_for_activation(ns: dict[str, Any], activated_seed_id: str | None) -> None:
    if not activated_seed_id or not isinstance(ns, dict):
        return
    aid = str(activated_seed_id).strip()
    for s in ensure_seed_pool(ns):
        if isinstance(s, dict) and str(s.get("id")) == aid and not s.get("harvested"):
            try:
                s["readiness"] = min(100, int(s.get("readiness", 0)) + 22)
            except (TypeError, ValueError):
                s["readiness"] = 22
            break


def mark_seeds_harvested(pool: list[dict[str, Any]], ids: list[str]) -> None:
    idset = {str(i) for i in ids}
    for s in pool:
        if isinstance(s, dict) and str(s.get("id")) in idset:
            s["harvested"] = True
            s["readiness"] = 0


def seeds_for_character(pool: list[dict[str, Any]], character_id: str) -> list[dict[str, Any]]:
    cid = str(character_id)
    return [s for s in pool if isinstance(s, dict) and str(s.get("character_id", cid)) == cid]


def format_seeds_for_prompt(pool: list[dict[str, Any]], character_id: str, limit: int = 8) -> str:
    rows = seeds_for_character(pool, character_id)
    rows = sorted(rows, key=lambda x: int(x.get("readiness", 0) or 0), reverse=True)[:limit]
    if not rows:
        return "（尚无沉淀念头；若本句有可发酵的驱动力，可种下新种子。）"
    lines = []
    for s in rows:
        hid = str(s.get("id", ""))
        lines.append(
            f"- [{hid}] readiness={int(s.get('readiness', 0))} | {s.get('content', '')[:120]}"
            f" | 触发联想：{str(s.get('trigger_condition', ''))[:80]}"
        )
    return "\n".join(lines)


def seed_pool_preview_for_api(pool: list[dict[str, Any]], character_id: str, limit: int = 12) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for s in seeds_for_character(pool, character_id)[:limit]:
        if not isinstance(s, dict):
            continue
        out.append(
            {
                "id": str(s.get("id", "")),
                "content": str(s.get("content", ""))[:160],
                "readiness": int(s.get("readiness", 0) or 0),
                "urgency": str(s.get("urgency", "medium")),
                "harvested": bool(s.get("harvested")),
                "direction": str(s.get("direction", ""))[:100],
            }
        )
    return out
