# stabilize

[![CI](https://github.com/ohhyeongeun/stabilize/actions/workflows/ci.yml/badge.svg)](https://github.com/ohhyeongeun/stabilize/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-0-brightgreen.svg)](#安装)
[![Typed](https://img.shields.io/badge/typing-strict%20PEP%20561-3178c6.svg)](../src/stabilize/py.typed)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](../LICENSE)

[English](../README.md) · [한국어](README.ko.md) · **简体中文**

**面向 Python 的无毛刺自适应增量计算 (Self-Adjusting Computation) 引擎** — 提供动态增量 DAG、增量差分映射 (`IncrMap`)、分层时间轮 (`TimingWheel`)、Patience Diff、快照期望测试、Perfetto/HTML 性能追踪与交互式 Web 工作台。

灵感源自 [Jane Street (`github.com/janestreet`)](https://github.com/janestreet) 的开源工程体系，采用纯 Python 3.10+ 严格类型实现，**零第三方运行时依赖**。

---

## 在线交互式 Web 工作台

可直接在浏览器中体验由真实 Python `stabilize` 引擎驱动的 5 大交互式模块（支持 English / 한국어 / 简体中文 实时切换）：

- **在线地址：** https://stabilize-workbench-4t5wmjiylq-de.a.run.app/?lang=zh

1. **DAG 与期权组合风险**：实时 Black-Scholes 期权 Greeks DAG、容差 `Cutoff` 剪枝、动态 `bind` 状态切换与无幻影安全除法测试、按高度分层的交互式 SVG 拓扑图、Graphviz DOT / Perfetto JSON 导出
2. **L2 订单簿 (`IncrMap`)**：$O(|\Delta|)$ 盘口报价更新、近端区间 `subrange` 与 `unordered_fold` 失衡度增量聚合
3. **分层时间轮与虚拟时钟**：多级时间轮槽位占用可视化、$O(1)$ 定时器注册/取消与按序触发日志
4. **Patience Diff 对比器**：唯一行 LIS 锚点对齐及词级精细高亮对比
5. **实时性能基准**：在服务端实时对比增量稳定化与全量重算的真实加速倍率

---

## 源自 `github.com/janestreet` 的核心设计

| `stabilize` 模块 | Jane Street 对应项目 | 核心算法特性 |
|---|---|---|
| [`engine.py`](../src/stabilize/engine.py), [`heaps.py`](../src/stabilize/heaps.py), [`scope.py`](../src/stabilize/scope.py), [`cutoff.py`](../src/stabilize/cutoff.py) | [`janestreet/incremental`](https://github.com/janestreet/incremental) | 按高度分桶的侵入式 $O(1)$ `RecomputeHeap`（严格无毛刺拓扑求值）、动态 `bind` 词法作用域高度不变量 (`lhs_change.height < rhs_node.height`) 与自动失效、`AdjustHeightsHeap` 高度修复与环检测 (`CycleError`)、`Observer` 必要性引用计数、`Cutoff`、`freeze`、定期消除浮点漂移的 `unordered_array_fold` 与 `check_invariants()` |
| [`incr_map.py`](../src/stabilize/incr_map.py) | [`janestreet/incr_map`](https://github.com/janestreet/incr_map) | 基于 `_dirty_keys` 的零全量拷贝 $O(|\Delta|)$ 差分传播 (`map_values`、`filter_map`、`merge`、`unordered_fold`、`subrange`、`index_by`、`lookup`) |
| [`timing_wheel.py`](../src/stabilize/timing_wheel.py), [`clock.py`](../src/stabilize/clock.py) | [`janestreet/core`](https://github.com/janestreet/core) (`Timing_wheel`) | 多级级联时间轮（均摊 $O(1)$）及确定性虚拟时钟 (`at`、`after`、`at_intervals`、`step_function`、`snapshot`) |
| [`trace.py`](../src/stabilize/trace.py) | [`janestreet/magic-trace`](https://github.com/janestreet/magic-trace) | 环形缓冲飞行记录器 `Tracer`、Perfetto/Chrome Trace JSON、Graphviz DOT 与零依赖交互式 HTML DAG 检查器 |
| [`patdiff.py`](../src/stabilize/patdiff.py), [`expect.py`](../src/stabilize/expect.py) | [`janestreet/patdiff`](https://github.com/janestreet/patdiff) & [`ppx_expect`](https://github.com/janestreet/ppx_expect) | 唯一行 Patience Sorting LIS 锚点对齐、词级细化及 `.corrected` 期望快照测试 |

---

## 安装

需要 Python 3.10+，无任何第三方运行时依赖：

```bash
git clone https://github.com/ohhyeongeun/stabilize.git
cd stabilize
pip install -e ".[dev]"
```

---

## 快速上手

```python
from stabilize import Cutoff, Incr, State

state = State()
denom = state.var(2.0, label="denom")
use_inverse = state.var(True, label="use_inverse")

def safe_branch(enabled: bool) -> Incr[float]:
    if not enabled:
        return state.const(0.0, label="fallback")
    return denom.watch().map(lambda d: 1.0 / d, label="inv_denom")

safe_div = state.bind(use_inverse.watch(), safe_branch, label="safe_div")
scaled = safe_div.map(lambda x: x * 100.0, cutoff=Cutoff.abs_tol(1e-6))

obs = state.observe(scaled)
state.stabilize()
assert obs.value() == 50.0

# 即使在同一周期内同时将 denom 设为 0.0 并关闭守卫，
# bind.lhs_change 也会先于 inv_denom 执行并回收旧分支，彻底杜绝幻影除零错误。
denom.set(0.0)
use_inverse.set(False)
state.stabilize()
assert obs.value() == 0.0
state.check_invariants()
```

---

## 实测性能基准

使用 `python -m stabilize bench` 实测（Python 3.12，单核，纯 Python）：

| 基准项目 | 负载规模 | 增量引擎 (`stabilize`) | 全量重算 | 加速倍率 | 数值误差 |
|---|---|---:|---:|---:|---:|
| **期权组合 Greeks DAG** | 1,000 期权，50 标的，500 次行情 | **104.8 ms** (11,500 次节点求值) | 2,280.4 ms (500,000 次) | **21.8x** | `0.00e+00` |
| **`IncrMap` L2 订单簿** | 5,000 价格档位，1,000 次更新 | **26.5 ms** | 399.9 ms | **15.1x** | `1.12e-08` |
| **分层 `TimingWheel`** | 20,000 个定时器注册并级联触发 | **总计 82.2 ms** | — | **243,385 次/秒** | 严格按刻度有序 |

---

## 命令行工具

```bash
# 启动本地交互式 Web 工作台（支持 EN / 한국어 / 简体中文）
stabilize serve --port 8080

# 运行性能基准
stabilize bench

# 运行多资产期权风险实时演示
stabilize demo

# 导出 Graphviz DOT、Perfetto Trace JSON 与交互式 HTML 报告
stabilize trace --html report.html --chrome trace.json --dot dag.dot

# 对比两个文件的 Patience Diff
stabilize diff old.txt new.txt --color
```

## 测试验证与协议

```bash
pytest -v
mypy --strict src tests examples main.py
ruff check src tests examples main.py
```

详细算法与不变量证明请参阅 [`ARCHITECTURE.md`](../ARCHITECTURE.md)。本项目采用 MIT 开源协议（[`LICENSE`](../LICENSE)）。
