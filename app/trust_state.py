from __future__ import annotations

from typing import Any

from app.trust_levels import (
    clamp_trust_level,
    composite_variant_trusted_from_level,
    migrate_jgr_to_level,
    trust_label,
)

# 后续场次若出现这些措辞，视为「剧情印证了观众先前的判断」
_VERIFY_MARKERS = ("果然", "确实如此", "被你说中", "应验了", "你说得对", "真让你说中", "没看错")
_FALSIFY_MARKERS = ("误会了", "搞错了", "冤枉", "不是那样", "想多了", "弄错了")


def clamp_delta_level(v: int, lo: int = -2, hi: int = 2) -> int:
    return max(lo, min(hi, int(v)))


def _ensure_trust_level_field(st: dict[str, Any]) -> None:
    """保证 st['trust_level'] 为 1–5；兼容旧 j/g/r 存档。"""
    if "trust_level" in st:
        try:
            tl = int(st["trust_level"])
            if 1 <= tl <= 5:
                return
        except (TypeError, ValueError):
            pass
    j = int(st.get("judgment", 30)) if st.get("judgment") is not None else 30
    g = int(st.get("goodwill", 50)) if st.get("goodwill") is not None else 50
    r = int(st.get("reliability", 20)) if st.get("reliability") is not None else 20
    st["trust_level"] = migrate_jgr_to_level(j, g, r)


def initial_trust_from_character(char: dict[str, Any]) -> dict[str, Any]:
    ti = char.get("trust_initial")
    if isinstance(ti, dict):
        if ti.get("trust_level") is not None:
            try:
                return {"trust_level": clamp_trust_level(int(ti["trust_level"])), "history": []}
            except (TypeError, ValueError):
                pass
        if any(k in ti for k in ("judgment", "goodwill", "reliability")):
            j = int(ti.get("judgment", 30))
            g = int(ti.get("goodwill", 50))
            r = int(ti.get("reliability", 20))
            return {"trust_level": migrate_jgr_to_level(j, g, r), "history": []}
    return {"trust_level": 3, "history": []}


def ensure_trust_state(session: Any, character_id: str, char: dict[str, Any]) -> dict[str, Any]:
    store: dict[str, Any] = session.trust_by_character
    if character_id not in store:
        store[character_id] = initial_trust_from_character(char)
    st = store[character_id]
    _ensure_trust_level_field(st)
    return st


def sync_audience_trusted_from_selection(session: Any, character_id: str, char: dict[str, Any]) -> None:
    st = ensure_trust_state(session, character_id, char)
    session.audience_trusted = composite_variant_trusted_from_level(int(st["trust_level"]))


def append_trust_history(
    st: dict[str, Any],
    *,
    seq: int,
    user_input: str,
    trust_level_delta: int,
    reason: str,
) -> None:
    hist = st.setdefault("history", [])
    if not isinstance(hist, list):
        st["history"] = []
        hist = st["history"]
    snap = f"L{st.get('trust_level', 3)}"
    hist.append(
        {
            "seq": seq,
            "input": (user_input or "")[:240],
            "deltas": {"trust_level_delta": trust_level_delta},
            "reason": (reason or "")[:200],
            "after": snap,
        }
    )
    if len(hist) > 100:
        hist[:] = hist[-100:]


def set_trust_level_absolute(
    session: Any,
    character_id: str,
    char: dict[str, Any],
    level: int,
    *,
    reason: str,
    seq: int,
) -> None:
    st = ensure_trust_state(session, character_id, char)
    old = int(st["trust_level"])
    st["trust_level"] = clamp_trust_level(level)
    append_trust_history(
        st,
        seq=seq,
        user_input="",
        trust_level_delta=int(st["trust_level"]) - old,
        reason=reason,
    )
    sync_audience_trusted_from_selection(session, character_id, char)


def apply_trust_level_delta(
    session: Any,
    character_id: str,
    char: dict[str, Any],
    d_level: int,
    *,
    user_input: str,
    reason: str,
    seq: int,
) -> None:
    st = ensure_trust_state(session, character_id, char)
    old = int(st["trust_level"])
    st["trust_level"] = clamp_trust_level(old + clamp_delta_level(d_level))
    append_trust_history(
        st,
        seq=seq,
        user_input=user_input,
        trust_level_delta=int(st["trust_level"]) - old,
        reason=reason,
    )
    sync_audience_trusted_from_selection(session, character_id, char)


def infer_rule_trust_level_delta(text: str, char: dict[str, Any]) -> tuple[int, str]:
    """无模型时的粗粒度启发式：返回信任档位变化（通常 -1、0、+1）。"""
    t = (text or "").strip()
    if not t:
        return 0, "（空输入）"
    d = 0
    reasons: list[str] = []

    pos_kw = [k for k in char.get("keywords_trust", []) if k and k in t]
    neg_kw = [k for k in char.get("keywords_distrust", []) if k and k in t]
    if pos_kw:
        d += 1
        reasons.append("对白含信任/合作向措辞")
    if neg_kw:
        d -= 1
        reasons.append("对白含戒备/抵触向措辞")

    empathy = ("理解", "难受", "我知道", "陪你", "不容易", "辛苦了", "别怕我在")
    if any(w in t for w in empathy):
        d += 1
        reasons.append("情感共鸣/共情")

    harsh = ("你必须", "你给我", "马上", "不准", "闭嘴听", "别废话")
    if any(w in t for w in harsh):
        d -= 1
        reasons.append("强硬命令式语气")

    sincere = ("建议", "不妨", "也许可以", "要不要试试", "为你着想", "担心你")
    if any(w in t for w in sincere) and not any(w in t for w in harsh):
        d += 1
        reasons.append("真诚建议而非强迫")

    if any(w in t for w in ("危险", "有问题", "别去", "别信", "小心他", "不对劲", "陷阱")):
        reasons.append("观众作出可验证的判断/预警（若后续场次印证，信任度可能再升）")
        d += 1

    if any(w in t for w in ("在的", "我一直", "随时", "陪你到底")):
        d += 1
        reasons.append("表达持续在场/可靠")

    if not reasons:
        reasons.append("规则未命中明显类型")
        d = 0

    return clamp_delta_level(d), "；".join(reasons)[:200]


def store_delayed_verification(session: Any, character_id: str, delayed: dict[str, Any] | None) -> None:
    if not delayed or not isinstance(delayed, dict):
        session.trust_delayed = None
        return
    jd_v = int(delayed.get("delta_if_verified") or delayed.get("judgment_delta_verified") or 0)
    jd_f = int(delayed.get("delta_if_falsified") or delayed.get("judgment_delta_falsified") or 0)
    if jd_v == 0 and jd_f == 0:
        session.trust_delayed = None
        return
    session.trust_delayed = {
        "character_id": character_id,
        "queued_at_beat": int(getattr(session, "beat_index", 0) or 0),
        "delta_if_verified": jd_v,
        "delta_if_falsified": jd_f,
        "claim": str(delayed.get("one_line_claim") or delayed.get("claim") or "")[:160],
        "attempts": 0,
    }


def resolve_trust_on_beat_advance(session: Any, new_beat_index: int, new_beat_body: str, char: dict[str, Any]) -> str | None:
    td = getattr(session, "trust_delayed", None)
    if not td or not isinstance(td, dict):
        return None
    cid = str(td.get("character_id") or "")
    if not cid:
        session.trust_delayed = None
        return None
    st = session.trust_by_character.get(cid)
    if not st:
        session.trust_delayed = None
        return None
    _ensure_trust_level_field(st)

    body = (new_beat_body or "").strip()
    jd_v = int(td.get("delta_if_verified", td.get("judgment_delta_verified", 0)) or 0)
    jd_f = int(td.get("delta_if_falsified", td.get("judgment_delta_falsified", 0)) or 0)

    note: str | None = None
    if jd_v and any(m in body for m in _VERIFY_MARKERS):
        bump = 1 if jd_v <= 15 else 2
        apply_trust_level_delta(
            session,
            cid,
            char,
            bump,
            user_input="[延迟：剧情印证判断]",
            reason=f"后续场次出现印证措辞；原摘要：{td.get('claim', '')}"[:200],
            seq=int(getattr(session, "trust_turn_seq", 0) or 0),
        )
        note = f"延迟信任：信任度 +{bump}（剧情印证）"
        session.trust_delayed = None
    elif jd_f and any(m in body for m in _FALSIFY_MARKERS):
        bump = -1 if jd_f >= -15 else -2
        apply_trust_level_delta(
            session,
            cid,
            char,
            bump,
            user_input="[延迟：剧情证伪判断]",
            reason=f"后续场次出现证伪措辞；原摘要：{td.get('claim', '')}"[:200],
            seq=int(getattr(session, "trust_turn_seq", 0) or 0),
        )
        note = f"延迟信任：信任度 {bump}（剧情证伪）"
        session.trust_delayed = None
    else:
        td["attempts"] = int(td.get("attempts", 0)) + 1
        if td["attempts"] >= 4:
            session.trust_delayed = None
            note = "延迟印证种子已过期（未在后续场次检测到印证/证伪措辞）"

    if cid == getattr(session, "selected_character_id", None):
        sync_audience_trusted_from_selection(session, cid, char)
    return note


def trust_snapshot(session: Any, character_id: str, char: dict[str, Any]) -> dict[str, Any]:
    from app.creator_branches import list_branch_entry_candidates
    from app.dialogue_profile import get_dialogue_profile
    from app.seed_pool import (
        ensure_seed_pool,
        get_ready_seeds,
        seed_pool_preview_for_api,
        seeds_for_character,
    )

    from app.narrative_engine import character_runtime_mood_for_prompt, character_runtime_stance_for_prompt

    st = ensure_trust_state(session, character_id, char)
    lv = int(st["trust_level"])
    ns = getattr(session, "narrative_state", None) or {}
    if not isinstance(ns, dict):
        ns = {}
    pool = ensure_seed_pool(ns)
    ready = get_ready_seeds(seeds_for_character(pool, str(character_id)))
    prof = get_dialogue_profile(lv)
    cid_snap = str(character_id or "").strip()
    return {
        "character_id": character_id,
        "trust_level": lv,
        "trust_label": trust_label(lv),
        "variant_trusted": composite_variant_trusted_from_level(lv),
        "recent_history": list(st.get("history") or [])[-6:],
        "character_mood": character_runtime_mood_for_prompt(session, cid_snap)[:120],
        "character_stance": character_runtime_stance_for_prompt(session, cid_snap)[:200],
        "pending_seeds": list(ns.get("pending_seeds") or [])[-5:],
        "trust_delayed_pending": bool(getattr(session, "trust_delayed", None)),
        "silent_scale_narrative": str(ns.get("silent_scale_narrative") or "")[:220],
        "last_inner_monologue": str(ns.get("last_inner_monologue") or "")[:120],
        "dialogue_posture": {
            "openness": int(prof.get("openness", 2)),
            "listen": str(prof.get("listen", ""))[:160],
            "emotional_tone": str(prof.get("emotional_tone", ""))[:120],
        },
        "seed_pool_preview": seed_pool_preview_for_api(pool, str(character_id)),
        "branch_entry_candidates": list_branch_entry_candidates(ns, ready),
    }


def parse_llm_trust_level_delta(parsed: dict[str, Any]) -> int:
    def _i(key: str) -> int:
        try:
            return int(parsed.get(key, 0))
        except (TypeError, ValueError):
            return 0

    d = _i("trust_level_delta")
    if d != 0:
        return clamp_delta_level(d)
    dj = _i("judgment_delta")
    dg = _i("goodwill_delta")
    dr = _i("reliability_delta")
    s = dj + dg + dr
    if s >= 12:
        return 2
    if s >= 4:
        return 1
    if s <= -12:
        return -2
    if s <= -4:
        return -1
    adj = str(parsed.get("trust_adjust", "neutral")).strip().lower()
    if adj == "increase":
        return 1
    if adj == "decrease":
        return -1
    return 0


def parse_delayed_block(parsed: dict[str, Any]) -> dict[str, Any] | None:
    raw = parsed.get("delayed_verification")
    if not isinstance(raw, dict):
        return None
    out = {
        "delta_if_verified": int(raw.get("delta_if_verified", raw.get("judgment_delta_verified", 12)) or 0),
        "delta_if_falsified": int(raw.get("delta_if_falsified", raw.get("judgment_delta_falsified", -6)) or 0),
        "one_line_claim": str(raw.get("one_line_claim") or raw.get("claim") or "").strip(),
    }
    if out["delta_if_verified"] == 0 and out["delta_if_falsified"] == 0:
        return None
    return out


# 兼容旧代码名
def composite_variant_trusted(j: int, g: int, r: int) -> bool:
    return composite_variant_trusted_from_level(migrate_jgr_to_level(j, g, r))


def set_trust_absolute(
    session: Any,
    character_id: str,
    char: dict[str, Any],
    j: int,
    g: int,
    r: int,
    *,
    reason: str,
    seq: int,
) -> None:
    """兼容旧三参接口：按 j+g+r 映射到五档后写入。"""
    set_trust_level_absolute(
        session,
        character_id,
        char,
        migrate_jgr_to_level(j, g, r),
        reason=reason,
        seq=seq,
    )


def apply_trust_deltas(
    session: Any,
    character_id: str,
    char: dict[str, Any],
    dj: int,
    dg: int,
    dr: int,
    *,
    user_input: str,
    reason: str,
    seq: int,
) -> None:
    s = int(dj) + int(dg) + int(dr)
    d = 0
    if s >= 12:
        d = 2
    elif s >= 4:
        d = 1
    elif s <= -12:
        d = -2
    elif s <= -4:
        d = -1
    apply_trust_level_delta(session, character_id, char, d, user_input=user_input, reason=reason, seq=seq)


def infer_rule_trust_deltas(text: str, char: dict[str, Any]) -> tuple[int, int, int, str]:
    """兼容旧返回类型：将档位变化折算为伪三维增量（仅规则路径仍可能读）。"""
    d, reason = infer_rule_trust_level_delta(text, char)
    spread = max(-8, min(8, d * 4))
    return spread, spread, spread, reason
