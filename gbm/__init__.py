"""gbm - Goldbach 仓库/证明流程管理（本地工具包）。

模块划分：
  probe      设备能力探测与可行性判定
  preflight  环境预检（git / gh / lean / Mathlib 缓存 / 仓库状态）
  board      研究台题单抓取与缓存
  rank       开放题排序（分值 x 可推进性）
  build      带计时与内存采样的构建执行器
  ledger     SQLite 台账
  report     HTML 报告生成
"""

__version__ = "0.1.0"
