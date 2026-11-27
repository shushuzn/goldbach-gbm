"""带计时与内存采样的构建执行器。

要点（都由前面的失败直接推出）：
  1. 必须记录墙钟时间与峰值常驻内存，否则"卡住"与"在算"无法区分；
  2. 必须同时采样 CPU 利用率，低 CPU + 高 swap 就是换页特征；
  3. 必须能超时中断，而不是无限等。
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Sample:
    t: float
    rss_mb: float
    cpu_pct: float


@dataclass
class BuildResult:
    command: str
    exit_code: int
    wall_s: float
    peak_rss_mb: float
    avg_cpu_pct: float
    samples: list[Sample] = field(default_factory=list)
    tail: str = ""
    verdict: str = "unknown"
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "command": self.command,
            "exit_code": self.exit_code,
            "wall_s": round(self.wall_s, 1),
            "peak_rss_mb": round(self.peak_rss_mb, 1),
            "avg_cpu_pct": round(self.avg_cpu_pct, 1),
            "verdict": self.verdict,
            "notes": self.notes,
            "tail": self.tail[-2000:],
        }


def _read_rss_mb(pid: int) -> float:
    """Linux: /proc/<pid>/status 的 VmRSS。"""
    try:
        text = Path(f"/proc/{pid}/status").read_text()
    except OSError:
        return 0.0
    for line in text.splitlines():
        if line.startswith("VmRSS:"):
            parts = line.split()
            if len(parts) >= 2:
                return int(parts[1]) / 1024.0
    return 0.0


def _tree_rss_mb(pid: int) -> float:
    if os.name == "nt":  # pragma: no cover - Windows 分支由集成脚本验证
        try:
            out = subprocess.check_output(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], text=True, timeout=15
            )
            field = out.split(",")[-1].strip().strip('"').replace(" K", "").replace(",", "")
            return float(field) / 1024.0
        except (OSError, subprocess.SubprocessError, ValueError):
            return 0.0
    return _read_rss_mb(pid)


def _cpu_seconds(pid: int) -> float:
    """累计 CPU 时间（秒）。跨平台取累计值，再由采样差分得到利用率。"""
    if os.name == "nt":  # pragma: no cover
        script = (
            f"$p=Get-Process -Id {pid} -ErrorAction SilentlyContinue;"
            "if($p){$p.CPU}else{''}"
        )
        try:
            out = subprocess.check_output(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                text=True,
                timeout=20,
            ).strip()
            return float(out) if out else 0.0
        except (OSError, subprocess.SubprocessError, ValueError):
            return 0.0
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        after = stat[stat.rindex(")") + 2 :].split()
        ticks = int(after[11]) + int(after[12])  # utime + stime
        return ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError):
        return 0.0


def classify(result: BuildResult, warn_s: float = 900.0) -> str:
    """把结果归类成可操作的判定。"""
    if result.exit_code == 0:
        return "ok"
    if result.exit_code in (124, -9):
        return "timeout"
    if result.peak_rss_mb > 0 and result.avg_cpu_pct < 12 and result.wall_s > 60:
        return "thrashing"
    return "error"


def run(
    command: list[str],
    cwd: Path | str,
    timeout: float = 1800.0,
    interval: float = 1.0,
    env: dict[str, str] | None = None,
) -> BuildResult:
    started = time.time()
    full_env = dict(os.environ)
    if env:
        full_env.update(env)
    proc = subprocess.Popen(
        command,
        cwd=str(cwd),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        env=full_env,
    )

    samples: list[Sample] = []
    stop = threading.Event()
    logical = os.cpu_count() or 1

    def sampler() -> None:
        prev_t = started
        prev_cpu = _cpu_seconds(proc.pid)
        while not stop.is_set():
            stop.wait(interval)
            now = time.time()
            rss = _tree_rss_mb(proc.pid)
            cpu_now = _cpu_seconds(proc.pid)
            dt = max(now - prev_t, 1e-6)
            pct = max(0.0, 100.0 * (cpu_now - prev_cpu) / (dt * logical))
            samples.append(Sample(now - started, rss, min(pct, 100.0)))
            prev_t, prev_cpu = now, cpu_now

    thread = threading.Thread(target=sampler, daemon=True)
    thread.start()

    timed_out = False
    try:
        out, _ = proc.communicate(timeout=timeout)
        code = proc.returncode
    except subprocess.TimeoutExpired:
        timed_out = True
        if os.name == "nt":  # pragma: no cover
            proc.kill()
        else:
            proc.send_signal(signal.SIGKILL)
        out, _ = proc.communicate()
        code = 124

    stop.set()
    thread.join(timeout=5)
    wall = time.time() - started

    peak = max((s.rss_mb for s in samples), default=0.0)
    cpu_values = [s.cpu_pct for s in samples if s.cpu_pct > 0]
    avg_cpu = sum(cpu_values) / len(cpu_values) if cpu_values else 0.0

    result = BuildResult(
        command=" ".join(command),
        exit_code=code,
        wall_s=wall,
        peak_rss_mb=peak,
        avg_cpu_pct=avg_cpu,
        samples=samples,
        tail=(out or "").strip(),
    )
    if timed_out:
        result.notes.append(f"超过 {timeout:.0f} 秒被强制终止")
    result.verdict = classify(result)
    if result.verdict == "thrashing":
        result.notes.append(
            f"峰值内存 {peak:.0f} MiB 且平均 CPU {avg_cpu:.0f}% 偏低，判定为换页而非计算"
        )
    return result
