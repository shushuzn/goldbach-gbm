"""环境预检：把"能不能开工"变成一组可复现的断言。

每一项返回 Check(name, ok, detail, severity)。severity=blocker 时不允许进入
claim，避免领了租约才发现环境不可用（此前就发生过：领完才发现构建机内存不够）。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from . import config


@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    severity: str = "blocker"

    def as_dict(self) -> dict:
        return {"name": self.name, "ok": self.ok, "detail": self.detail, "severity": self.severity}


def _run(cmd: list[str], cwd: Path | None = None, timeout: int = 30) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            cmd, cwd=str(cwd) if cwd else None, capture_output=True, text=True, timeout=timeout
        )
        return proc.returncode, (proc.stdout or proc.stderr).strip()
    except FileNotFoundError:
        return 127, "not found"
    except subprocess.SubprocessError as exc:  # pragma: no cover - 环境相关
        return 1, str(exc)


def check_tool(name: str, argv: list[str]) -> Check:
    path = shutil.which(argv[0])
    if not path:
        return Check(f"{name} 可执行文件", False, f"{argv[0]} 不在 PATH")
    code, out = _run(argv)
    if code != 0:
        return Check(f"{name} 可执行文件", False, out or f"exit {code}")
    return Check(f"{name} 可执行文件", True, out.splitlines()[0] if out else path)


def check_gh_auth() -> Check:
    if not shutil.which("gh"):
        return Check("gh 登录", False, "gh 未安装")
    code, out = _run(["gh", "auth", "status", "--hostname", "github.com"])
    if code != 0:
        return Check("gh 登录", False, out or "未登录")
    code2, login = _run(["gh", "api", "user", "--jq", ".login"])
    if code2 != 0:
        return Check("gh 登录", False, "无法读取当前账号")
    return Check("gh 登录", True, f"账号 {login}")


def check_repo(workdir: Path) -> list[Check]:
    checks: list[Check] = []
    if not (workdir / ".git").exists():
        return [Check("仓库存在", False, f"{workdir} 不是 git 仓库"), Check("工作区干净", False, "跳过")]
    code, branch = _run(["git", "branch", "--show-current"], cwd=workdir)
    checks.append(Check("仓库存在", code == 0, branch or "detached"))
    code, status = _run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=workdir)
    clean = code == 0 and not status
    checks.append(
        Check("工作区干净", clean, "clean" if clean else f"{len(status.splitlines())} 项改动"),
    )
    return checks


def check_lean(lean_dir: Path) -> list[Check]:
    checks: list[Check] = []
    toolchain = lean_dir / "lean-toolchain"
    if not toolchain.exists():
        return [Check("lean 工程", False, f"{lean_dir}/lean-toolchain 缺失")]

    want = toolchain.read_text(encoding="utf-8").strip()
    lake = shutil.which("lake")
    elan_lake = Path.home() / ".elan" / "bin" / ("lake.exe" if os.name == "nt" else "lake")
    if not lake and elan_lake.exists():
        lake = str(elan_lake)
    if not lake:
        checks.append(Check("lake 可用", False, "lake 不在 PATH，且 ~/.elan/bin 下也没有"))
        return checks

    code, out = _run([lake, "--version"], cwd=lean_dir, timeout=120)
    checks.append(Check("lake 可用", code == 0, out.splitlines()[0] if out else ""))

    actual = ""
    code2, out2 = _run([lake, "env", "lean", "--version"], cwd=lean_dir, timeout=180)
    if code2 == 0 and out2:
        actual = out2.strip()
    match = bool(actual) and want.split(":")[-1].split("v")[-1] in actual
    checks.append(
        Check(
            "Lean 版本匹配",
            match,
            f"需要 {want}，实际 {actual or '未取得'}",
        )
    )

    manifest = lean_dir / "lake-manifest.json"
    if manifest.exists():
        data = json.loads(manifest.read_text(encoding="utf-8"))
        pkgs = {p.get("name"): p.get("rev", "")[:12] for p in data.get("packages", [])}
        checks.append(
            Check("Mathlib 已锁定", "mathlib" in pkgs, f"rev {pkgs.get('mathlib', 'n/a')}")
        )
    else:
        checks.append(Check("Mathlib 已锁定", False, "lake-manifest.json 缺失"))

    build = lean_dir / ".lake" / "packages" / "mathlib" / ".lake" / "build" / "lib" / "lean"
    oleans = sum(1 for _ in build.rglob("*.olean")) if build.exists() else 0
    checks.append(
        Check(
            "Mathlib 缓存就绪",
            oleans > 5000,
            f"{oleans} 个 olean（{build}）" if build.exists() else "未取缓存：lake exe cache get",
        )
    )
    return checks


def run_all(workdir: Path | None = None, lean_dir: Path | None = None) -> list[Check]:
    workdir = Path(workdir) if workdir else config.DEFAULT_WORKDIR
    lean_dir = Path(lean_dir) if lean_dir else workdir / "lean"
    checks: list[Check] = []
    checks.append(check_tool("git", ["git", "--version"]))
    checks.append(check_tool("python", ["python", "--version"]))
    checks.append(check_gh_auth())
    checks.extend(check_repo(workdir))
    checks.extend(check_lean(lean_dir))
    return checks


def summarize(checks: list[Check]) -> dict:
    blockers = [c for c in checks if not c.ok and c.severity == "blocker"]
    warnings = [c for c in checks if not c.ok and c.severity != "blocker"]
    return {
        "ok": not blockers,
        "blockers": [c.name for c in blockers],
        "warnings": [c.name for c in warnings],
        "passed": sum(1 for c in checks if c.ok),
        "total": len(checks),
    }
