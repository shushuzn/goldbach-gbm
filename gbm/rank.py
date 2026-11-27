"""开放题排序：分值 x 可推进性。

刚才两次踩坑的共同点：只按分值挑题（976 / 812 分），没有先估"能不能推"。
这里把可推进性拆成可解释的因子，输出每一分的来源，便于复核。
"""

from __future__ import annotations

import difflib
import re
from pathlib import Path
from dataclasses import dataclass, field

from .board import Gap

# 出现这些算子说明命题是纯有限/算术判定，可用 decide 一类手段收尾
_FINITE_MARKERS = (
    "Nat.Coprime",
    "primeFactorsList",
    "Finset.range",
    "Finset.Icc",
    "Nat.Prime",
    "%",
)
# 出现这些说明是解析数论/复分析估计，基本不可能在本机内形式化完成
_ANALYTIC_MARKERS = (
    "Real.log",
    "Complex.exp",
    "intervalIntegral",
    "MeasureTheory.integral",
    "DirichletCharacter",
    "ArithmeticFunction.vonMangoldt",
    "Real.pi",
)


@dataclass
class Scored:
    gap: Gap
    score: float
    factors: dict[str, float] = field(default_factory=dict)
    sibling: str = ""
    sibling_lines: int = 0
    note: str = ""
    tier: int = 2

    @property
    def tier_label(self) -> str:
        return {0: "可推进", 1: "待评估", 2: "高风险"}.get(self.tier, "高风险")

    def as_dict(self) -> dict:
        return {
            "id": self.gap.id,
            "points": self.gap.points,
            "score": round(self.score, 3),
            "tier": self.tier,
            "tier_label": self.tier_label,
            "factors": {k: round(v, 3) for k, v in self.factors.items()},
            "sibling": self.sibling,
            "sibling_lines": self.sibling_lines,
            "note": self.note,
        }


def analytic_weight(statement: str) -> float:
    hits = sum(1 for m in _ANALYTIC_MARKERS if m in statement)
    return hits


def finite_weight(statement: str) -> float:
    hits = sum(1 for m in _FINITE_MARKERS if m in statement)
    return hits


class AcceptedIndex:
    """已证命题的相似度索引。

    朴素写法对 160 个开放题 x 806 个已证命题逐对做字符级 difflib，
    实测单对最长 0.058 s、全量约 422 s，命令行直接卡死。
    这里分三层：
      1. 长度上界剪枝：ratio <= 2*min/(la+lb)，达不到下限的配对直接丢弃；
      2. 词集 Jaccard 取前 shortlist 个候选（纯 C 层集合运算，微秒级）；
      3. 只对短名单做精确 difflib（词级序列，不是字符级）。
    剪枝下限取 0.5：相似度因子只在 ratio > 0.8 时才起作用，
    因此低于 0.5 的配对无论精确值多少都不影响评分，只影响"迁移来源"的展示。
    """

    def __init__(self, accepted: list[Gap], shortlist: int = 12, floor: float = 0.5) -> None:
        self.shortlist = max(1, shortlist)
        self.floor = floor
        self.items: list[tuple[int, frozenset[str], list[str], Gap]] = []
        for gap in accepted:
            tokens = gap.statement.split()
            self.items.append((len(tokens), frozenset(tokens), tokens, gap))

    def nearest(self, statement: str) -> tuple[Gap | None, float]:
        tokens = statement.split()
        count = len(tokens)
        if not count or not self.items:
            return None, 0.0
        token_set = frozenset(tokens)
        candidates: list[tuple[float, Gap, list[str]]] = []
        for other_count, other_set, other_tokens, gap in self.items:
            if not other_count:
                continue
            if 2.0 * min(other_count, count) / (other_count + count) < self.floor:
                continue
            inter = len(token_set & other_set)
            union = len(token_set) + len(other_set) - inter
            candidates.append((inter / union if union else 0.0, gap, other_tokens))
        if not candidates:
            return None, 0.0
        candidates.sort(key=lambda item: -item[0])
        best: Gap | None = None
        best_ratio = 0.0
        for _, gap, other_tokens in candidates[: self.shortlist]:
            ratio = difflib.SequenceMatcher(None, other_tokens, tokens).ratio()
            if ratio > best_ratio:
                best, best_ratio = gap, ratio
        return best, best_ratio


def nearest_accepted(gap: Gap, accepted: list[Gap]) -> tuple[Gap | None, float]:
    """兼容入口：单次查询，内部临时建索引。批量场景请复用 AcceptedIndex。"""
    return AcceptedIndex(accepted).nearest(gap.statement)


def score_gap(
    gap: Gap,
    index: AcceptedIndex,
    sibling_lines: int = 0,
) -> Scored:
    factors: dict[str, float] = {}
    factors["points"] = max(gap.points, 1)

    # 命题规模：越长越难形式化
    size_penalty = 1.0 if len(gap.statement) <= 400 else (0.5 if len(gap.statement) <= 900 else 0.2)
    factors["size"] = size_penalty

    # 分析型算子是硬墙
    aw = analytic_weight(gap.statement)
    factors["analytic_penalty"] = 1.0 / (1.0 + 2.0 * aw)

    # 有限判定型算子加分
    factors["finite_bonus"] = 1.0 + 0.15 * finite_weight(gap.statement)

    # 无附加导入：只需 Mathlib，减少依赖风险
    factors["import_bonus"] = 1.0 if not gap.imports else 0.85

    # 与已证命题的相似度 + 同类文件行数（越小越可迁移）
    sibling, ratio = index.nearest(gap.statement)
    factors["similarity"] = 1.0 + max(0.0, ratio - 0.8) * 3.0
    if sibling_lines:
        factors["sibling_cost"] = 1.0 if sibling_lines <= 400 else (0.6 if sibling_lines <= 1500 else 0.3)
    else:
        factors["sibling_cost"] = 0.9

    score = 1.0
    for value in factors.values():
        score *= value

    note = ""
    if aw:
        note = f"含 {aw} 个解析算子，形式化风险高"
    elif len(gap.statement) <= 400 and finite_weight(gap.statement) >= 2:
        note = "有限/算术判定型，适合内核求值"

    # 分层：分值再高，形式化不可行就没有意义
    if aw >= 1:
        tier = 2
    elif len(gap.statement) > 900:
        tier = 1
    else:
        tier = 0
    return Scored(
        gap=gap,
        score=score,
        factors=factors,
        sibling=sibling.id if sibling else "",
        sibling_lines=sibling_lines,
        note=note,
        tier=tier,
    )


def rank(
    gaps: list[Gap],
    accepted: list[Gap],
    line_counts: dict[str, int] | None = None,
    top: int = 15,
    shortlist: int = 12,
) -> list[Scored]:
    line_counts = line_counts or {}
    index = AcceptedIndex(accepted, shortlist=shortlist)
    scored = [score_gap(g, index, line_counts.get(g.id, 0)) for g in gaps]
    # 先按可推进性分层，再按评分；避免"分值高但根本推不动"的题占据前列
    scored.sort(key=lambda s: (s.tier, -s.score))
    return scored[:top]


def line_counts_from_repo(gaps: list[Gap], repo: "Path | str") -> dict[str, int]:
    """从本地 checkout 统计各引理对应文件行数，作为迁移成本信号。"""
    root = Path(repo)
    counts: dict[str, int] = {}
    for gap in gaps:
        path = root / gap.file
        if not path.is_file():
            continue
        try:
            with path.open("r", encoding="utf-8", errors="replace") as handle:
                counts[gap.id] = sum(1 for _ in handle)
        except OSError:
            continue
    return counts


def estimate_kernel_cells(statement: str) -> int:
    """粗估内核求值规模：有限覆盖类命题按模数量级估。"""
    m = re.search(r"(\d{3,})", statement)
    if "Even" in statement or "Coprime" in statement:
        base = 255255
        if m:
            modulus = int(m.group(1))
            base = max(1000, modulus // 2)
        return base
    return 0
