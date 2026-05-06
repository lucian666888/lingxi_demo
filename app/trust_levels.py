"""五档信任度：单一刻度，影响对白服从度与 VARIANT 综合位。"""

from __future__ import annotations

# 1–5 与界面、模型提示一致
TRUST_LEVEL_LABELS: tuple[str, ...] = (
    "完全不信任",
    "不信任",
    "中立",
    "信任",
    "完全信任",
)


def clamp_trust_level(v: int) -> int:
    return max(1, min(5, int(v)))


def trust_label(level: int) -> str:
    lv = clamp_trust_level(level)
    return TRUST_LEVEL_LABELS[lv - 1]


def composite_variant_trusted_from_level(level: int) -> bool:
    """≥「信任」时视为 VARIANT trusted 一侧更易成立。"""
    return clamp_trust_level(level) >= 4


def migrate_jgr_to_level(j: int, g: int, r: int) -> int:
    """旧存档三维度 0–100 → 五档（按均值映射）。"""
    s = (int(j) + int(g) + int(r)) / 300.0
    return clamp_trust_level(int(round(1 + s * 4)))
