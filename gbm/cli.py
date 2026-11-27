"""命令行入口：python -m gbm <子命令>。"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

from . import board as board_mod
from . import build as build_mod
from . import config, preflight, probe as probe_mod, rank as rank_mod, report
from .ledger import Ledger


def _print_json(data) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def cmd_probe(args) -> int:
    dev = probe_mod.probe(Path(args.workdir) if args.workdir else None)
    cells = args.cells
    feas = probe_mod.feasibility(dev, cells)
    if args.json:
        _print_json({"device": dev.as_dict(), "feasibility": feas})
        return 0
    print(f"主机      {dev.host}  ({dev.os_name})")
    print(f"核心      {dev.cores} 物理 / {dev.logical_cpus} 逻辑")
    print(f"内存      {dev.ram_gb} GiB 总，{dev.ram_available_mb} MiB 可用")
    print(f"交换      {dev.swap_total_mb} MiB")
    print(f"磁盘余量  {dev.disk_free_gb} GiB")
    for note in dev.notes:
        print(f"注意      {note}")
    print()
    print(f"可行性    {feas['verdict']}")
    print(f"规模      {feas['cells']:,} 内核单元")
    print(f"预计耗时  {feas['estimated_human']}（按 {feas['assumed_cells_per_sec']:,.0f} 单元/秒）")
    print(f"建议      {feas['recommendation']}")
    for reason in feas["reasons"]:
        print(f"原因      {reason}")
    Ledger().record("probe", ref=dev.host, status=feas["verdict"],
                    payload=json.dumps(feas, ensure_ascii=False))
    return 0


def cmd_preflight(args) -> int:
    workdir = Path(args.workdir) if args.workdir else config.DEFAULT_WORKDIR
    checks = preflight.run_all(workdir, Path(args.lean) if args.lean else None)
    summary = preflight.summarize(checks)
    if args.json:
        _print_json({"checks": [c.as_dict() for c in checks], "summary": summary})
    else:
        for c in checks:
            mark = "OK  " if c.ok else "FAIL"
            print(f"[{mark}] {c.name:<22} {c.detail}")
        print()
        print(f"通过 {summary['passed']}/{summary['total']}，阻塞项 {summary['blockers'] or '无'}")
    Ledger().record("preflight", status="ok" if summary["ok"] else "error",
                    payload=json.dumps(summary, ensure_ascii=False))
    return 0 if summary["ok"] else 2


def _load_board(args):
    if args.offline:
        return board_mod.load_cache(Path(args.offline))
    board = board_mod.fetch_board()
    board_mod.save_cache(board)
    return board


def cmd_board(args) -> int:
    board = _load_board(args)
    gaps = board_mod.parse_gaps(board)
    counts = board_mod.counts(board)
    opened = board_mod.open_gaps(gaps, args.min_points)
    if args.json:
        _print_json({"counts": counts, "open": [g.id for g in opened]})
        return 0
    print(f"已发布 {counts.get('published')}，已通过 {counts.get('accepted')}，"
          f"未解 {counts.get('open')}")
    print(f"本地快照年龄 {board_mod.cache_age_seconds():.0f} 秒")
    for gap in opened[: args.top]:
        print(f"{gap.points:>5}  {gap.id}")
    Ledger().record("board", status="ok", payload=json.dumps(counts))
    return 0


def cmd_rank(args) -> int:
    started = time.time()
    board = _load_board(args)
    gaps = board_mod.parse_gaps(board)
    accepted = [g for g in gaps if g.proved]
    opened = board_mod.open_gaps(gaps, args.min_points)
    line_counts = (
        rank_mod.line_counts_from_repo(gaps, args.repo) if getattr(args, "repo", None) else None
    )
    rows = rank_mod.rank(opened, accepted, line_counts=line_counts, top=args.top)
    elapsed = time.time() - started
    if args.json:
        _print_json({"elapsed_s": round(elapsed, 3), "rows": [r.as_dict() for r in rows]})
        return 0
    print(f"{'分值':>5} {'评分':>8} {'分层':<6} 引理")
    for r in rows:
        print(f"{r.gap.points:>5} {r.score:>8.2f} {r.tier_label:<6} {r.gap.id}")
        if r.sibling:
            print(f"{'':>13}  迁移来源 {r.sibling}（{r.sibling_lines or '?'} 行）{r.note}")
    print(f"\n候选 {len(opened)} 个开放 / {len(accepted)} 个已证，排序耗时 {elapsed:.2f} s")
    Ledger().record("rank", status="ok", payload=json.dumps([r.as_dict() for r in rows],
                                                            ensure_ascii=False))
    return 0


def cmd_build(args) -> int:
    if not args.cmd:
        print("用法: python -m gbm build --cwd DIR -- <命令...>", file=sys.stderr)
        return 2
    result = build_mod.run(
        args.cmd, cwd=Path(args.cwd), timeout=args.timeout, interval=args.interval
    )
    print(f"命令      {result.command}")
    print(f"退出码    {result.exit_code}")
    print(f"墙钟      {probe_mod.human_seconds(result.wall_s)}")
    print(f"峰值内存  {result.peak_rss_mb:.0f} MiB")
    print(f"平均 CPU  {result.avg_cpu_pct:.0f}%")
    print(f"判定      {result.verdict}")
    for note in result.notes:
        print(f"注意      {note}")
    if result.tail:
        print("---- 输出尾部 ----")
        print(result.tail[-1500:])
    Ledger().record(
        "build",
        ref=" ".join(args.cmd)[:200],
        status=result.verdict,
        wall_s=result.wall_s,
        peak_mb=result.peak_rss_mb,
        cpu_pct=result.avg_cpu_pct,
        payload=json.dumps(result.as_dict(), ensure_ascii=False)[:4000],
    )
    return 0 if result.exit_code == 0 else 1


def cmd_claim(args) -> int:
    workdir = Path(args.workdir) if args.workdir else config.DEFAULT_WORKDIR
    ledger = Ledger()
    pre = preflight.run_all(workdir)
    summary = preflight.summarize(pre)
    if not summary["ok"]:
        print(f"预检未通过，拒绝领取：{summary['blockers']}", file=sys.stderr)
        ledger.record("claim", ref=args.gap_id, status="blocked",
                      payload=json.dumps(summary, ensure_ascii=False))
        return 2
    cmd = [sys.executable, "tools/goldbach.py", "claim"]
    if args.gap_id:
        cmd.append(args.gap_id)
    proc = subprocess.run(cmd, cwd=str(workdir), capture_output=True, text=True)
    if proc.returncode != 0:
        print(proc.stdout.strip() or proc.stderr.strip(), file=sys.stderr)
        ledger.record("claim", ref=args.gap_id or "auto", status="error")
        return 1
    payload = json.loads(proc.stdout)
    gap_id = payload["gap"]["id"]
    expires = float(payload["expires_at"])
    ledger.put_lease(gap_id, payload.get("branch", ""), time.time(), expires)
    ledger.record("claim", ref=gap_id, status="ok",
                  payload=json.dumps(payload, ensure_ascii=False))
    print(f"已领取 {gap_id}")
    print(f"分支   {payload.get('branch')}")
    print(f"截止   {time.strftime('%H:%M:%S', time.localtime(expires))}"
          f"（剩余 {probe_mod.human_seconds(expires - time.time())}）")
    print(f"文件   {payload['gap']['file']}")
    return 0


def cmd_leases(args) -> int:
    rows = Ledger().active_leases()
    if not rows:
        print("无活动租约")
        return 0
    for row in rows:
        left = row["expires_at"] - time.time()
        state = "已过期" if left < 0 else f"剩 {probe_mod.human_seconds(left)}"
        print(f"{row['gap_id']}  {state}  {row['branch']}")
    return 0


def cmd_verdict(args) -> int:
    """轮询正式裁决 Check。"""
    deadline = time.time() + args.wait
    cmd = [
        "gh", "api", f"repos/{config.REPO}/commits/{args.sha}/check-runs",
        "--jq",
        '.check_runs[] | select(.app.id == 5932842) | {name, status, conclusion, html_url}',
    ]
    while True:
        proc = subprocess.run(cmd, capture_output=True, text=True)
        out = (proc.stdout or "").strip()
        if proc.returncode == 0 and out:
            print(out)
            Ledger().record("verdict", ref=args.sha, status="ok", payload=out[:2000])
            return 0
        if time.time() > deadline:
            print("等待超时，裁决尚未回写", file=sys.stderr)
            Ledger().record("verdict", ref=args.sha, status="timeout")
            return 1
        time.sleep(args.interval)


def cmd_report(args) -> int:
    workdir = Path(args.workdir) if args.workdir else config.DEFAULT_WORKDIR
    board = _load_board(args)
    gaps = board_mod.parse_gaps(board)
    accepted = [g for g in gaps if g.proved]
    opened = board_mod.open_gaps(gaps)
    line_counts = (
        rank_mod.line_counts_from_repo(gaps, args.repo) if getattr(args, "repo", None) else None
    )
    rows = rank_mod.rank(opened, accepted, line_counts=line_counts, top=args.top)
    dev = probe_mod.probe(workdir)
    feas = probe_mod.feasibility(dev, args.cells)
    ledger = Ledger()
    html_text = report.build_html(
        dev, feas, gaps, board_mod.counts(board), rows, ledger.events(limit=30)
    )
    out = Path(args.out)
    report.write(out, html_text)
    print(f"报告已写出 {out}")
    print(f"台账摘要 {ledger.summary()}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="gbm", description="Goldbach 仓库/证明流程管理")
    sub = parser.add_subparsers(dest="action", required=True)

    p = sub.add_parser("probe", help="设备能力与可行性")
    p.add_argument("--workdir")
    p.add_argument("--cells", type=int, default=255255, help="预计内核求值单元数")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_probe)

    p = sub.add_parser("preflight", help="环境预检")
    p.add_argument("--workdir")
    p.add_argument("--lean")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_preflight)

    p = sub.add_parser("board", help="题单快照")
    p.add_argument("--offline", help="使用本地 JSON 快照")
    p.add_argument("--min-points", type=int, default=0)
    p.add_argument("--top", type=int, default=10)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_board)

    p = sub.add_parser("rank", help="开放题排序")
    p.add_argument("--offline", help="使用本地 JSON 快照")
    p.add_argument("--min-points", type=int, default=0)
    p.add_argument("--top", type=int, default=12)
    p.add_argument("--repo", help="本地 checkout，用于统计同类文件行数")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_rank)

    p = sub.add_parser("build", help="带计时与内存采样的构建")
    p.add_argument("--cwd", default=".")
    p.add_argument("--timeout", type=float, default=1800.0)
    p.add_argument("--interval", type=float, default=1.0)
    p.add_argument("cmd", nargs=argparse.REMAINDER)
    p.set_defaults(func=cmd_build)

    p = sub.add_parser("claim", help="预检通过后领取引理")
    p.add_argument("gap_id", nargs="?")
    p.add_argument("--workdir")
    p.set_defaults(func=cmd_claim)

    p = sub.add_parser("leases", help="查看活动租约")
    p.set_defaults(func=cmd_leases)

    p = sub.add_parser("verdict", help="轮询正式裁决")
    p.add_argument("sha")
    p.add_argument("--wait", type=float, default=600.0)
    p.add_argument("--interval", type=float, default=30.0)
    p.set_defaults(func=cmd_verdict)

    p = sub.add_parser("report", help="生成 HTML 报告")
    p.add_argument("--offline", help="使用本地 JSON 快照")
    p.add_argument("--workdir")
    p.add_argument("--out", default=str(config.CACHE_DIR / "report.html"))
    p.add_argument("--top", type=int, default=12)
    p.add_argument("--cells", type=int, default=255255)
    p.add_argument("--repo", help="本地 checkout，用于统计同类文件行数")
    p.set_defaults(func=cmd_report)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
