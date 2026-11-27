# gbm — Goldbach 引理仓库与证明流程管理

把"领一条哥德巴赫引理、写证明、等裁决"这条流程里容易踩的坑，固化成可复现的命令。

工具本身不产生数学内容，它负责三件事：**先判定本机能不能算、再判定哪道题值得算、最后把每次构建的耗时与内存留档**。

## 为什么需要它

两次真实失败直接催生了这三个模块：

| 失败 | 现象 | 对应模块 |
|---|---|---|
| 只按分值选题 | 领了 976 分的解析数论题，含 `intervalIntegral` / `Complex.exp`，本机不可能形式化完成 | `rank` 先分"可推进/待评估/高风险"三层，再比分数 |
| 没核设备就开工 | 构建机 2 核 / 1.9 GiB，`import Mathlib` 常驻 1.15 GiB 后进入换页，CPU 掉到 8%，1001 个内核单元跑了 5 分钟没结束 | `probe` 用实测标定值做可行性判定 |
| 领完租约才发现环境不可用 | 租约有时限，环境问题应该在领之前暴露 | `claim` 前强制跑 `preflight`，有阻塞项直接拒绝 |

## 安装

```bash
pip install -e .        # 需要 Python >= 3.10，无第三方运行时依赖
python -m pytest -q     # 16 项测试，约 2 秒
```

## 命令

```bash
python -m gbm probe      --cells 255255          # 设备能力 + 可行性判定（ok / degraded / blocked）
python -m gbm preflight  --workdir ../goldbach-work   # 9 项环境断言，blocker 未过则退出码 2
python -m gbm board      --top 10                # 题单快照与统计（--offline 用本地 JSON）
python -m gbm rank       --top 12 --repo ../goldbach-work   # 分层排序 + 迁移来源 + 同类文件行数
python -m gbm claim L-goldbach-xxx               # 预检通过才领取；写入租约台账
python -m gbm leases                             # 活动租约与剩余时间
python -m gbm build --cwd ../goldbach-work/lean -- lake env lean Foo.lean
python -m gbm verdict <sha> --wait 900           # 轮询裁决 Check
python -m gbm report --out out/report.html       # 单页 HTML：设备、可行性、排序、台账
```

`build` 是唯一需要现场盯着的一步，它做三件事：按秒采样整棵进程树的 RSS 与 CPU、按墙钟给结论（`ok` / `slow` / `thrash` / `failed`）、把峰值内存写进台账。判定 `thrash` 的依据是峰值内存逼近物理上限而 CPU 利用率长期偏低，这正是换页的特征。

## 设计要点

**排序为什么不是纯分值。** `rank` 的可推进性由 5 个因子相乘：命题长度、解析算子惩罚、有限判定算子加分、附加导入惩罚、与已证命题的相似度。乘积之后再按 `tier` 分层排序，任何含解析算子的题无论多少分都落到"高风险"层。

**相似度为什么不暴力比。** 最初对 160 个开放题 × 806 个已证命题逐对做字符级 `difflib`，实测单对最长 0.058 s，全量约 422 s。现在改为三层：长度上界剪枝（`ratio ≤ 2·min/(la+lb)`，剪枝下限 0.5，因为相似度因子只在 `ratio > 0.8` 时生效）→ 词集 Jaccard 取前 12 → 只对短名单做词级 `difflib`。全量 0.71 s，抽 20 题与暴力解对比 top1 一致 19/20，`0.8` 阈值判定零翻转。

**可行性阈值来自实测，不是猜的。** `config.py` 里的 1.15 GiB 与 2.0e5 单元/秒是在 2 核 / 1.9 GiB 虚拟机上量出来的；换页场景按 1% 吞吐估算。这两个数字只用于预判，不参与任何正确性判断。

## 目录

```
gbm/config.py      常量与阈值（实测标定值集中在此）
gbm/probe.py       设备探测 + 可行性 + 人类可读时长
gbm/preflight.py   环境断言（git / python / gh / 仓库 / lake / 版本 / manifest / olean）
gbm/board.py       题单抓取、gzip 探测、缓存、开放题筛选
gbm/rank.py        分层排序 + AcceptedIndex 相似度索引
gbm/build.py       带采样与结论判定的子进程执行
gbm/ledger.py      SQLite 台账（事件 + 租约）
gbm/report.py      单页 HTML 报告
tests/test_gbm.py  合成数据 + 本地快照，不触网
```

## 边界

- 不生成、不验证数学证明；证明的正确性由仓库 CI 裁决，本工具只负责流程与观测。
- 题单快照 `work/board.json` 是某一时刻的公开数据，仅作测试夹具，会随上游变化而过期。
- 台账里的租约时间是本机时钟写入的，跨机器不共享。
