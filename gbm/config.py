"""共享配置与常量。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

REPO = "CGandGameEngineLearner/goldbach-proofs"
SITE = "https://www.movan.tech/goldbach"
BOARD_URL = f"{SITE}/api/status?view=board-gzip"
RECORDS_URL = f"{SITE}/api/records?page="

DEFAULT_WORKDIR = Path(__file__).resolve().parent.parent
CACHE_DIR = DEFAULT_WORKDIR / ".gbm"
LEDGER_PATH = CACHE_DIR / "ledger.sqlite3"
BOARD_CACHE = CACHE_DIR / "board.json"

# 实测标定值：在 2 核 / 1.9 GiB 的虚拟机上一次 `import Mathlib` 的常驻内存
# 约 1.15 GiB；kernel 求值吞吐在有足够内存时约 2.0e5 单元/秒，内存不足时会
# 退化到 1e3 量级（换页）。这些数字用于可行性预判，不用于证明正确性。
MATHLIB_IMPORT_RSS_MB = 1150
_measured = os.environ.get("GBM_CELLS_PER_SEC")
KERNEL_CELLS_PER_SEC_HEALTHY = float(_measured) if _measured else 2.0e5
KERNEL_CELLS_PER_SEC_THRASH = 2.0e3

# 可行性门槛：留出 1.8 倍余量给 elaborator / 内核求值的中间结构
RAM_HEADROOM_FACTOR = 1.8


@dataclass(frozen=True)
class Thresholds:
    # 门槛按逻辑 CPU 计：虚拟机常把 Cores 报成 1，按物理核数判定会误杀
    min_logical_cpus: int = 2
    min_ram_mb: int = int(MATHLIB_IMPORT_RSS_MB * RAM_HEADROOM_FACTOR)
    min_disk_gb: float = 12.0
    # 单文件构建的告警阈值（秒）
    build_warn_s: float = 900.0
