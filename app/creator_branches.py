"""
创作者支线：仅存于会话 narrative_state；AI 不自动开辟，仅做入口条件检测与提示。
"""

from __future__ import annotations

import uuid
from typing import Any


def ensure_creator_branches(ns: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(ns, dict):
        return []
    br = ns.setdefault("creator_branches", [])
    if not isinstance(br, list):
        ns["creator_branches"] = []
        return ns["creator_branches"]
    return br


def _new_branch_id() -> str:
    return "b_" + uuid.uuid4().hex[:10]


def create_creator_branch(
    ns: dict[str, Any],
    *,
    name: str,
    premise: str = "",
    conflict: str = "",
    direction: str = "",
    required_seed_directions: list[str] | None = None,
    entry_point_beat: int | None = None,
) -> dict[str, Any]:
    br = ensure_creator_branches(ns)
    req = [str(x).strip() for x in (required_seed_directions or []) if str(x).strip()]
    row = {
        "id": _new_branch_id(),
        "name": (name or "未命名支线").strip()[:120],
        "premise": (premise or "").strip()[:800],
        "conflict": (conflict or "").strip()[:800],
        "direction": (direction or "").strip()[:400],
        "required_seed_directions": req[:24],
        "entry_point_beat": entry_point_beat,
        "status": "inactive",
        "created_ts": int(__import__("time").time()),
    }
    br.append(row)
    if len(br) > 32:
        del br[:-32]
    return row


def set_active_creator_branch(ns: dict[str, Any], branch_id: str | None) -> dict[str, Any] | None:
    """将一条支线标为 active，其余 inactive；branch_id None 表示只清主线。"""
    br = ensure_creator_branches(ns)
    found = None
    for row in br:
        if not isinstance(row, dict):
            continue
        if branch_id and str(row.get("id")) == str(branch_id):
            row["status"] = "active"
            found = row
        else:
            if row.get("status") == "active":
                row["status"] = "inactive"
    if branch_id:
        ns["active_creator_branch_id"] = str(branch_id)
    else:
        ns.pop("active_creator_branch_id", None)
    return found


def find_branch(ns: dict[str, Any], branch_id: str) -> dict[str, Any] | None:
    for row in ensure_creator_branches(ns):
        if isinstance(row, dict) and str(row.get("id")) == str(branch_id):
            return row
    return None


def _seed_matches_required(seed: dict[str, Any], required: list[str]) -> bool:
    if not required:
        return False
    d = str(seed.get("direction", "")) + " " + str(seed.get("content", ""))
    d = d.strip().lower()
    if not d:
        return False
    for req in required:
        r = str(req).strip().lower()
        if len(r) < 2:
            continue
        if r in d:
            return True
        upper = max(0, len(r) - 3)
        for i in range(0, upper + 1):
            if r[i : i + 4] in d:
                return True
    return False


def list_branch_entry_candidates(ns: dict[str, Any], ready_seeds: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """成熟种子与某条 inactive 支线的入口方向有交集 → 提示创作者（不自动切入）。"""
    if not ready_seeds:
        return []
    candidates: list[dict[str, Any]] = []
    for row in ensure_creator_branches(ns):
        if not isinstance(row, dict):
            continue
        if row.get("status") == "active":
            continue
        req = row.get("required_seed_directions") or []
        if not isinstance(req, list) or not req:
            continue
        matched: list[dict[str, Any]] = []
        for s in ready_seeds:
            if not isinstance(s, dict) or s.get("harvested"):
                continue
            if _seed_matches_required(s, [str(x) for x in req if str(x).strip()]):
                matched.append(
                    {
                        "seed_id": str(s.get("id", "")),
                        "content": str(s.get("content", ""))[:120],
                        "direction": str(s.get("direction", ""))[:100],
                    }
                )
        if matched:
            candidates.append(
                {
                    "branch_id": str(row.get("id", "")),
                    "branch_name": str(row.get("name", "")),
                    "premise": str(row.get("premise", ""))[:200],
                    "matched_seeds": matched[:6],
                }
            )
    return candidates
