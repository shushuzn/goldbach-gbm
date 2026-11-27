"""单元测试：不触网，全部用本地快照与合成数据。"""

from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gbm import board as board_mod          # noqa: E402
from gbm import config, preflight, probe as probe_mod, rank as rank_mod, report  # noqa: E402
from gbm.board import Gap                   # noqa: E402
from gbm.build import BuildResult, classify  # noqa: E402
from gbm.ledger import Ledger               # noqa: E402

SNAPSHOT = Path(__file__).resolve().parent.parent / "work" / "board.json"


def make_gap(gid: str, statement: str, points: int, proved: bool = False) -> Gap:
    return Gap(
        id=gid,
        statement=statement,
        file=f"lean/Conjectures/Goldbach/{gid}.lean",
        module=f"Conjectures.Goldbach.{gid}",
        points=points,
        imports=[],
        proved=proved,
    )


def test_decode_board_accepts_gzip_and_plain() -> None:
    payload = {"gaps": [], "counts": {"open": 1}}
    raw = json.dumps(payload).encode()
    assert board_mod.decode_board(raw) == payload
    assert board_mod.decode_board(gzip.compress(raw)) == payload


def test_parse_gaps_and_open_filter() -> None:
    board = {
        "gaps": [
            {"id": "a", "statement": "s1", "points": 5, "proved": False},
            {"id": "b", "statement": "s2", "points": 9, "proved": True},
            {"id": "c", "statement": "s3", "proved": False},
        ]
    }
    gaps = board_mod.parse_gaps(board)
    assert [g.id for g in gaps] == ["a", "b", "c"]
    opened = board_mod.open_gaps(gaps)
    assert [g.id for g in opened] == ["a", "c"]  # 按分值降序，0 分在后
    assert opened[0].points == 5 and opened[1].points == 0


@pytest.mark.skipif(not SNAPSHOT.exists(), reason="缺少本地题单快照")
def test_snapshot_is_consistent() -> None:
    board = board_mod.load_cache(SNAPSHOT)
    gaps = board_mod.parse_gaps(board)
    counts = board_mod.counts(board)
    assert len(gaps) > 500
    opened = board_mod.open_gaps(gaps)
    assert len(opened) == counts["open"]
    assert all(not g.proved for g in opened)
    assert opened == sorted(opened, key=lambda g: (-g.points, g.id))


def test_rank_prefers_finite_statements() -> None:
    finite = make_gap(
        "L-x-finite",
        "∀ a : ℕ, a < 510510 → Even a → ∃ p ∈ ({3,5,7} : Finset ℕ), Nat.Coprime a p",
        40,
    )
    analytic = make_gap(
        "L-x-analytic",
        "let E := fun x : ℝ => Complex.exp (((2*Real.pi*x:ℝ):ℂ)*Complex.I); "
        "intervalIntegral (fun t => ‖E t‖) 0 1 MeasureTheory.volume ≤ Real.log 2",
        40,
    )
    rows = rank_mod.rank([finite, analytic], [], top=2)
    assert rows[0].gap.id == "L-x-finite"
    assert rows[0].score > rows[1].score
    assert rows[1].factors["analytic_penalty"] < 0.5


def test_rank_uses_small_sibling_as_advantage() -> None:
    gap = make_gap("L-y", "∀ n : ℕ, 4 ≤ n → Even n → ∃ p, Nat.Prime p ∧ p ≤ n", 30)
    sibling = make_gap("L-y-old", "∀ n : ℕ, 4 ≤ n → Even n → ∃ p, Nat.Prime p ∧ p ≤ n + 1", 30, True)
    small = rank_mod.rank([gap], [sibling], {"L-y": 150}, top=1)[0]
    large = rank_mod.rank([gap], [sibling], {"L-y": 8000}, top=1)[0]
    assert small.score > large.score
    assert small.sibling == "L-y-old"


def test_estimate_kernel_cells() -> None:
    stmt = "∀ a : ℕ, a < 510510 → Even a → ∃ p, Nat.Coprime ((a+510510-p)%510510) 510510"
    assert rank_mod.estimate_kernel_cells(stmt) == 255255
    assert rank_mod.estimate_kernel_cells("∀ n, n = n") == 0


def test_rank_full_snapshot_is_fast() -> None:
    """回归：朴素逐对字符级 difflib 在真实快照上要 400 s 以上，必须压到秒级。"""
    import time

    if not SNAPSHOT.exists():
        pytest.skip("缺少本地题单快照")
    gaps = board_mod.parse_gaps(board_mod.load_cache(SNAPSHOT))
    opened = board_mod.open_gaps(gaps)
    accepted = [g for g in gaps if g.proved]
    assert len(opened) > 100 and len(accepted) > 500

    started = time.perf_counter()
    rows = rank_mod.rank(opened, accepted, top=12)
    elapsed = time.perf_counter() - started
    assert len(rows) == 12
    assert elapsed < 10.0, f"排序耗时 {elapsed:.1f}s，超过 10s 预算"


def test_accepted_index_matches_bruteforce_threshold() -> None:
    """短名单近似只允许影响展示用 sibling，不允许改变 0.8 的评分判定。"""
    import difflib

    if not SNAPSHOT.exists():
        pytest.skip("缺少本地题单快照")
    gaps = board_mod.parse_gaps(board_mod.load_cache(SNAPSHOT))
    accepted = [g for g in gaps if g.proved]
    opened = board_mod.open_gaps(gaps)[::17][:8]
    index = rank_mod.AcceptedIndex(accepted)
    tokens = {g.id: g.statement.split() for g in accepted}
    for gap in opened:
        mine = gap.statement.split()
        exact = max(
            (difflib.SequenceMatcher(None, tokens[a.id], mine).ratio() for a in accepted),
            default=0.0,
        )
        _, approx = index.nearest(gap.statement)
        assert (approx > 0.8) == (exact > 0.8), f"{gap.id}: 近似 {approx:.4f} vs 精确 {exact:.4f}"


def test_feasibility_degraded_on_small_box() -> None:
    dev = probe_mod.Device(
        host="vm", os_name="linux", cores=2, logical_cpus=2,
        ram_total_mb=1963, ram_available_mb=1500, swap_total_mb=0, disk_free_gb=40.0,
    )
    feas = probe_mod.feasibility(dev, 255255)
    assert feas["verdict"] == "degraded" or feas["verdict"] == "blocked"
    assert feas["estimated_seconds"] > 0


def test_feasibility_ok_on_large_box() -> None:
    dev = probe_mod.Device(
        host="ws", os_name="windows", cores=1, logical_cpus=18,
        ram_total_mb=15872, ram_available_mb=9000, swap_total_mb=0, disk_free_gb=457.0,
    )
    feas = probe_mod.feasibility(dev, 255255)
    assert feas["verdict"] == "ok"
    assert feas["estimated_seconds"] == pytest.approx(255255 / config.KERNEL_CELLS_PER_SEC_HEALTHY, rel=0.01)
    assert "可行" in feas["recommendation"]


def test_feasibility_blocked_when_ram_below_threshold() -> None:
    dev = probe_mod.Device(
        host="tiny", os_name="linux", cores=1, logical_cpus=1,
        ram_total_mb=1024, ram_available_mb=500, swap_total_mb=0, disk_free_gb=40.0,
    )
    feas = probe_mod.feasibility(dev, 1000)
    assert feas["verdict"] == "blocked"
    assert "换机器" in feas["recommendation"]


def test_human_seconds() -> None:
    assert probe_mod.human_seconds(45) == "45 秒"
    assert probe_mod.human_seconds(125) == "2 分 5 秒"
    assert probe_mod.human_seconds(7300) == "2 小时 1 分"
    assert probe_mod.human_seconds(float("inf")) == "不可估"


def test_classify_build_outcomes() -> None:
    ok = BuildResult("lean f.lean", 0, 12.0, 900.0, 95.0)
    assert classify(ok) == "ok"
    timeout = BuildResult("lean f.lean", 124, 1800.0, 1500.0, 90.0)
    assert classify(timeout) == "timeout"
    thrash = BuildResult("lean f.lean", 1, 300.0, 1180.0, 8.0)
    assert classify(thrash) == "thrashing"
    err = BuildResult("lean f.lean", 1, 30.0, 700.0, 80.0)
    assert classify(err) == "error"


def test_ledger_roundtrip(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "l.sqlite3")
    ledger.record("build", ref="f.lean", status="ok", wall_s=12.5, peak_mb=900, cpu_pct=95)
    ledger.record("build", ref="g.lean", status="thrashing", wall_s=300, peak_mb=1180, cpu_pct=8)
    events = ledger.events("build")
    assert len(events) == 2
    assert events[0]["ref"] == "g.lean"          # 倒序
    summary = ledger.summary()
    assert summary["events"] == 2
    assert summary["builds"] == {"ok": 1, "thrashing": 1}

    ledger.put_lease("L-x", "goldbach/L-x/abcd", 1000.0, 2000.0)
    active = ledger.active_leases()
    assert len(active) == 1 and active[0]["gap_id"] == "L-x"
    ledger.close_lease("L-x")
    assert ledger.active_leases() == []


def test_preflight_summary_blocks_on_failure() -> None:
    checks = [
        preflight.Check("git", True, "git version 2"),
        preflight.Check("gh 登录", False, "未登录"),
        preflight.Check("工作区干净", True, "clean"),
    ]
    summary = preflight.summarize(checks)
    assert summary["ok"] is False
    assert summary["blockers"] == ["gh 登录"]
    assert summary["passed"] == 2


def test_report_html_contains_sections() -> None:
    dev = probe_mod.Device(
        host="ws", os_name="windows", cores=1, logical_cpus=18,
        ram_total_mb=15872, ram_available_mb=9000, swap_total_mb=0, disk_free_gb=457.0,
    )
    feas = probe_mod.feasibility(dev, 255255)
    gaps = [
        make_gap("L-open", "∀ a : ℕ, a < 510510 → Even a → ∃ p, Nat.Coprime a p", 44),
        make_gap("L-done", "∀ n, n = n", 1, proved=True),
    ]
    rows = rank_mod.rank(board_mod.open_gaps(gaps), [g for g in gaps if g.proved], top=5)
    html_text = report.build_html(dev, feas, gaps, {"open": 1, "published": 2, "accepted": 1},
                                 rows, [])
    assert "L-open" in html_text
    assert "设备与可行性" in html_text
    assert "候选排序" in html_text
    assert "<table>" in html_text
