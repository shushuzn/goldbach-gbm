"""设备能力探测与可行性判定。

失败教训：在 2 核 / 1.9 GiB 的机器上跑 `import Mathlib` + 大规模 `decide +kernel`，
进程常驻 1.15 GiB 后即进入换页，CPU 利用率掉到 8%，1001 个单元的判定跑了 5 分钟
仍未结束。因此可行性必须先用本模块判定，再决定构建规模。
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import config


@dataclass
class Device:
    host: str
    os_name: str
    cores: int
    logical_cpus: int
    ram_total_mb: int
    ram_available_mb: int
    swap_total_mb: int
    disk_free_gb: float
    notes: list[str] = field(default_factory=list)

    @property
    def ram_gb(self) -> float:
        return round(self.ram_total_mb / 1024.0, 1)

    def as_dict(self) -> dict:
        d = asdict(self)
        d["ram_gb"] = self.ram_gb
        return d


def _read_meminfo() -> dict[str, int]:
    """Linux: /proc/meminfo -> kB 字典。"""
    info: dict[str, int] = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, _, rest = line.partition(":")
            parts = rest.split()
            if parts and parts[0].isdigit():
                info[key.strip()] = int(parts[0])
    except OSError:
        pass
    return info


def _windows_memory() -> tuple[int, int, int]:
    """返回 (total_mb, available_mb, swap_mb)。"""
    ps = (
        "$cs=Get-CimInstance Win32_ComputerSystem;"
        "$os=Get-CimInstance Win32_OperatingSystem;"
        "'{0} {1}' -f $cs.TotalPhysicalMemory,$os.FreePhysicalMemory"
    )
    try:
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return 0, 0, 0
    nums = [int(x) for x in out.split() if x.strip().isdigit()]
    if len(nums) < 2:
        return 0, 0, 0
    total_mb = nums[0] // (1024 * 1024)
    # FreePhysicalMemory 单位是 KB
    avail_mb = nums[1] // 1024
    return total_mb, avail_mb, 0


def probe(workdir: Path | None = None) -> Device:
    workdir = Path(workdir) if workdir else config.DEFAULT_WORKDIR
    notes: list[str] = []
    os_name = f"{platform.system()} {platform.release()}"

    if os.name == "nt":
        total_mb, avail_mb, swap_mb = _windows_memory()
        cores = int(os.environ.get("NUMBER_OF_PROCESSORS", "1") or 1)
        logical = cores
    else:
        mem = _read_meminfo()
        total_mb = mem.get("MemTotal", 0) // 1024
        avail_mb = mem.get("MemAvailable", 0) // 1024
        swap_mb = mem.get("SwapTotal", 0) // 1024
        logical = os.cpu_count() or 1
        try:
            cores = sum(
                1
                for line in Path("/proc/cpuinfo").read_text().splitlines()
                if line.startswith("physical id")
            )
            cores = max(1, cores)
        except OSError:
            cores = logical

    try:
        free = shutil.disk_usage(str(workdir))
        disk_free_gb = round(free.free / (1024**3), 1)
    except OSError:
        disk_free_gb = 0.0

    if swap_mb == 0 and os.name != "nt":
        notes.append("无 swap：构建时一旦越过内存上限会被 OOM killer 直接杀掉")
    if cores * 2 < logical:
        notes.append(
            f"物理核 {cores} 远小于逻辑 CPU {logical}：虚拟化环境上报的核数不可靠，"
            "可行性按逻辑 CPU 判定"
        )
    if avail_mb < config.MATHLIB_IMPORT_RSS_MB:
        notes.append(
            f"可用内存 {avail_mb} MiB 低于实测 Mathlib 载入占用 "
            f"{config.MATHLIB_IMPORT_RSS_MB} MiB"
        )
    if disk_free_gb < config.Thresholds.min_disk_gb:
        notes.append(f"磁盘余量 {disk_free_gb} GiB 不足 {config.Thresholds.min_disk_gb} GiB")

    return Device(
        host=platform.node(),
        os_name=os_name,
        cores=cores,
        logical_cpus=logical,
        ram_total_mb=total_mb,
        ram_available_mb=avail_mb,
        swap_total_mb=swap_mb,
        disk_free_gb=disk_free_gb,
        notes=notes,
    )


def feasibility(dev: Device, cells: int, thr: config.Thresholds | None = None) -> dict:
    """给定内核求值单元数，判定能否在本机完成，并给出预计耗时。"""
    thr = thr or config.Thresholds()
    reasons: list[str] = []
    blocking = False

    if dev.logical_cpus < thr.min_logical_cpus:
        reasons.append(f"逻辑 CPU {dev.logical_cpus} < {thr.min_logical_cpus}")
        blocking = True
    if dev.ram_total_mb < thr.min_ram_mb:
        reasons.append(f"总内存 {dev.ram_total_mb} MiB < 门槛 {thr.min_ram_mb} MiB")
        blocking = True
    if dev.disk_free_gb < thr.min_disk_gb:
        reasons.append(f"磁盘 {dev.disk_free_gb} GiB < {thr.min_disk_gb} GiB")
        blocking = True

    healthy = dev.ram_available_mb >= config.MATHLIB_IMPORT_RSS_MB
    rate = (
        config.KERNEL_CELLS_PER_SEC_HEALTHY
        if healthy
        else config.KERNEL_CELLS_PER_SEC_THRASH
    )
    if not healthy:
        reasons.append("可用内存不足以容纳 Mathlib，内核求值将进入换页，吞吐按 1% 估算")

    est_s = cells / rate if rate else float("inf")
    verdict = "blocked" if blocking else ("degraded" if not healthy else "ok")
    return {
        "verdict": verdict,
        "cells": cells,
        "estimated_seconds": est_s,
        "estimated_human": human_seconds(est_s),
        "assumed_cells_per_sec": rate,
        "reasons": reasons,
        "recommendation": recommend(verdict, est_s, thr),
    }


def recommend(verdict: str, est_s: float, thr: config.Thresholds) -> str:
    if verdict == "blocked":
        return "换机器：本机连 Mathlib 载入都放不下，构建不可行"
    if verdict == "degraded":
        return "内存不足：需扩容或改用具备足够内存的构建机，否则耗时不可控"
    if est_s > thr.build_warn_s:
        return f"预计 {human_seconds(est_s)} 超过告警阈值，建议拆分求值块或换更快的机器"
    return "可行：直接构建并计时留档"


def human_seconds(seconds: float) -> str:
    if seconds != seconds or seconds == float("inf"):
        return "不可估"
    s = int(round(seconds))
    if s < 60:
        return f"{s} 秒"
    m, s = divmod(s, 60)
    if m < 60:
        return f"{m} 分 {s} 秒"
    h, m = divmod(m, 60)
    return f"{h} 小时 {m} 分"
