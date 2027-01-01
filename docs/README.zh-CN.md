# stabilize

[![CI](https://github.com/ohhyeongeun/stabilize/actions/workflows/ci.yml/badge.svg)](https://github.com/ohhyeongeun/stabilize/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-0-brightgreen.svg)](#安装)
[![Typed](https://img.shields.io/badge/typing-strict%20PEP%20561-3178c6.svg)](../src/stabilize/py.typed)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](../LICENSE)

[English](../README.md) · [한국어](README.ko.md) · **简体中文**

**面向 Python 的无毛刺自适应增量计算 (Self-Adjusting Computation) 引擎** — 提供动态增量 DAG、增量差分 L2/L3 订单簿 (`IncrMap` / `L3BookBuilder`)、分层时间轮 (`TimingWheel`)、类型安全 Python 告警 DSL 与元告警、确定性结构化并发 (`corral`)、主导资源公平调度器 (`Cook` DRF)、SHA-256 内容寻址血缘缓存与 FastFreeze 快照 (`memento`)、上下文诊断断言 (`marbles`)、高可靠消息队列代理 (`blazingmq`)、高水位内存分析与预算守卫 (`memray`)、非平稳时间序列因果发现 (`causal`)、Patience Diff、快照期望测试、实时金融 API 流与 10 标签交互式 Web 工作台。

融合 [Jane Street (`github.com/janestreet`)](https://github.com/janestreet)、[Hudson River Trading (`github.com/hudson-trading`)](https://github.com/hudson-trading)、[Two Sigma (`github.com/twosigma`)](https://github.com/twosigma) 、[Bloomberg (`github.com/bloomberg`)](https://github.com/bloomberg)、[IMC Trading (`github.com/imc-trading`)](https://github.com/imc-trading) 的开源工程体系以及 Millennium Execution Services 的算法执行与 TCA 研究理念，采用纯 Python 3.10+ 严格类型实现，**零第三方运行时依赖**。

---

## 在线交互式 Web 工作台

可直接在浏览器中体验由真实 Python `stabilize` 引擎与 [`ohhyeongeun/open-data-api-hub`](https://github.com/ohhyeongeun/open-data-api-hub) 免密钥官方金融 API 实时流驱动的 10 大交互式模块（支持 English / 한국어 / 简体中文 实时切换）：

- **在线地址：** https://stabilize-workbench-4t5wmjiylq-de.a.run.app/?lang=zh

1. **实时 API 行情流 (`open-data-api-hub` SSE)**：实时流式接入 Deribit BTC/ETH L2 订单簿 (`IncrMap` $O(|\Delta|)$) 与期权隐含波动率、纽约联储 EFFR、欧央行汇率 (`USD/KRW` / `USD/JPY`) 与 10 年期国债收益率、加拿大央行 `USD/CAD` 及 Binance（区域限制透明呈现），支持一键同步 EFFR 至组合 DAG
2. **DAG 与期权组合风险**：实时 Black-Scholes 期权 Greeks DAG、容差 `Cutoff` 剪枝、动态 `bind` 状态切换与无幻影安全除法测试、按高度分层的交互式 SVG 拓扑图、Graphviz DOT / Perfetto / Speedscope JSON / VCD 波形导出
3. **L2 / L3 订单簿 (`IncrMap` + `L3BookBuilder`)**：$O(|\Delta|)$ 盘口报价更新、近端区间 `subrange` 与逐笔委托 FIFO 优先队列 (`ADD`/`MODIFY`/`EXECUTE`/`DELETE`) 实时同步
4. **分层时间轮与虚拟时钟**：多级时间轮槽位占用可视化、$O(1)$ 定时器注册/取消与按序触发日志
5. **告警 DSL 与元告警**：类型安全 Python 告警表达式编译为 MetricsQL 与增量 DAG（支持 `for_cycles` 迟滞），并通过元告警自动发现规则抖动与持续告警风暴
6. **结构化并发 (`Corral`)**：基于 `TimingWheel` 虚拟时钟的 `any_of` 网关连接竞态、自动取消兄弟任务（零任务泄漏）与实时 SVG 甘特时间轴
7. **公平调度与血缘快照 (`Cook` · `Memento` · `FastFreeze`)**：CPU/RAM/GPU 主导资源公平性 (DRF) 调度与抢占模拟器、SHA-256 内容寻址血缘缓存（震荡输入零重算命中）、FastFreeze DAG 状态冻结/回滚及 Patience Diff 差异对比
8. **消息队列 · 内存 · 因果图 (`BlazingMQ` · `Memray` · `Causal-TS`)**：优先级故障转移/多应用扇出/毒丸消息隔离/高水位背压代理、峰值高水位与泄漏检测内存分析器、`CDNOTS` 非平稳因果 DAG 发现与实时 `State` 冲击传导预测
9. **Patience Diff 对比器**：唯一行 LIS 锚点对齐及词级精细高亮对比
10. **实时性能基准**：在服务端实时对比增量稳定化与全量重算的真实加速倍率

---

## 源自 `janestreet`、`hudson-trading`、`twosigma` 与 `bloomberg` 的核心设计

### Jane Street (`github.com/janestreet`)

| `stabilize` 模块 | Jane Street 对应项目 | 核心算法特性 |
|---|---|---|
| [`engine.py`](../src/stabilize/engine.py), [`heaps.py`](../src/stabilize/heaps.py), [`scope.py`](../src/stabilize/scope.py), [`cutoff.py`](../src/stabilize/cutoff.py) | [`janestreet/incremental`](https://github.com/janestreet/incremental) | 按高度分桶的侵入式 $O(1)$ `RecomputeHeap`（严格无毛刺拓扑求值）、动态 `bind` 词法作用域高度不变量 (`lhs_change.height < rhs_node.height`) 与自动失效、`AdjustHeightsHeap` 高度修复与环检测 (`CycleError`)、`Observer` 必要性引用计数、`Cutoff`、`freeze`、定期消除浮点漂移的 `unordered_array_fold` 与 `check_invariants()` |
| [`incr_map.py`](../src/stabilize/incr_map.py) | [`janestreet/incr_map`](https://github.com/janestreet/incr_map) | 基于 `_dirty_keys` 的零全量拷贝 $O(|\Delta|)$ 差分传播 (`map_values`、`filter_map`、`merge`、`unordered_fold`、`subrange`、`index_by`、`lookup`) |
| [`timing_wheel.py`](../src/stabilize/timing_wheel.py), [`clock.py`](../src/stabilize/clock.py) | [`janestreet/core`](https://github.com/janestreet/core) (`Timing_wheel`) | 多级级联时间轮（均摊 $O(1)$）及确定性虚拟时钟 (`at`、`after`、`at_intervals`、`step_function`、`snapshot`) |
| [`trace.py`](../src/stabilize/trace.py) | [`janestreet/magic-trace`](https://github.com/janestreet/magic-trace) | 环形缓冲飞行记录器 `Tracer`、Perfetto/Chrome Trace JSON、Graphviz DOT 与零依赖交互式 HTML DAG 检查器 |
| [`patdiff.py`](../src/stabilize/patdiff.py), [`expect.py`](../src/stabilize/expect.py) | [`janestreet/patdiff`](https://github.com/janestreet/patdiff) & [`ppx_expect`](https://github.com/janestreet/ppx_expect) | 唯一行 Patience Sorting LIS 锚点对齐、词级细化及 `.corrected` 期望快照测试 |

### Hudson River Trading (`github.com/hudson-trading`)

| `stabilize` 模块 | Hudson River Trading 对应项目 | 核心算法特性 |
|---|---|---|
| [`bookbuilder.py`](../src/stabilize/bookbuilder.py) | [`hudson-trading/wwhrt-bookbuilder-workshop`](https://github.com/hudson-trading/wwhrt-bookbuilder-workshop) | 逐笔委托 Level-3 `L3BookBuilder` (`ADD`/`MODIFY`/`EXECUTE`/`DELETE`)、$O(1)$ 委托索引、价格时间 FIFO 优先队列（减量保优先、加量移队尾）并实时同步至 `IncrMap` |
| [`alerts.py`](../src/stabilize/alerts.py) | [`hudson-trading/heracles-ql`](https://github.com/hudson-trading/heracles-ql) | 类型安全 Python 告警 DSL (`Metric`、`abs`、`rolling_avg`、`delta`)、MetricsQL 表达式渲染、`for_cycles` 迟滞编译至 DAG 以及元告警抖动/风暴检测 |
| [`corral.py`](../src/stabilize/corral.py) | [`hudson-trading/corral`](https://github.com/hudson-trading/corral) | 基于 `TimingWheel` 虚拟时钟的确定性结构化并发 (`Scheduler`、`sleep_for`、`all_of`、`any_of`、`most_of`)，自动取消兄弟任务、零泄漏 |
| [`trace.py`](../src/stabilize/trace.py) (`export_speedscope`, `export_vcd`) | [`hudson-trading/chronon`](https://github.com/hudson-trading/chronon) & [`wavetools`](https://github.com/hudson-trading/wavetools) | 导出 Speedscope JSON (`speedscope.app`) 及兼容 GTKWave / `wavetools` 的 IEEE 1364 `.vcd` 硬件波形 |

### Two Sigma (`github.com/twosigma`)

| `stabilize` 模块 | Two Sigma 对应项目 | 核心算法特性 |
|---|---|---|
| [`cook.py`](../src/stabilize/cook.py) | [`twosigma/Cook`](https://github.com/twosigma/Cook) | 主导资源公平性 (DRF) 多资源调度器 (`CookScheduler`、CPU/RAM/GPU `ResourcePool`)，按最低主导份额分配集群算力并通过智能抢占 (preemption) 防止队头饥饿 |
| [`memento.py`](../src/stabilize/memento.py) | [`twosigma/memento`](https://github.com/twosigma/memento), [`uberjob`](https://github.com/twosigma/uberjob) & [`fastfreeze`](https://github.com/twosigma/fastfreeze) | 规范化 SHA-256 `(函数名, 版本, 输入)` 内容寻址血缘缓存 (`MementoStore`、`memento_map`、`memento_map2`，支持可选 JSON 磁盘持久化) 与 `CheckpointManager` (`freeze` / `restore` + Patience Diff) |
| [`marbles.py`](../src/stabilize/marbles.py) | [`twosigma/marbles`](https://github.com/twosigma/marbles) | 附带 `Note`、`Context`、`Expected`/`Actual` 及自动 Patience Diff 的上下文诊断断言 (`assert_marble`、`assert_dag_invariant`、`MarbleAssertionError`) |

### Bloomberg (`github.com/bloomberg`)

| `stabilize` 模块 | Bloomberg 对应项目 | 核心算法特性 |
|---|---|---|
| [`blazingmq.py`](../src/stabilize/blazingmq.py) | [`bloomberg/blazingmq`](https://github.com/bloomberg/blazingmq) | 高可靠消息代理 (`BlazingQueue`)，支持 `PRIORITY` 故障转移、多应用 `FANOUT` 与 `BROADCAST` 路由、`dedup_key` 去重、高低水位背压、毒丸消息 (`dead_letters`) 隔离并实时绑定 `State` DAG 指标 |
| [`memray.py`](../src/stabilize/memray.py) | [`bloomberg/memray`](https://github.com/bloomberg/memray) & [`pytest-memray`](https://github.com/bloomberg/pytest-memray) | 零依赖 `tracemalloc` 内存分析器 (`MemoryProfiler`、`profile_stabilize`、`assert_memory_limit`)，追踪峰值高水位、GC 后净驻留泄漏信号、对数分布直方图、热点行定位及内存预算断言 |
| [`causal.py`](../src/stabilize/causal.py) | [`bloomberg/causal-ts`](https://github.com/bloomberg/causal-ts) | 多变量时间序列滞后偏相关与格兰杰 F 检验因果发现 (`discover_causal_graph`)，支持 `CDNOTS` 时间索引条件化剔除伪趋势边并直接编译为实时 `State` 预测 DAG (`compile_causal_dag`) |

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

# 在终端实时拉取 open-data-api-hub 金融 API 行情流
stabilize live --ticks 3 --interval 2.0 --instrument BTC-PERPETUAL

# 运行性能基准
stabilize bench

# 运行多资产期权风险实时演示
stabilize demo

# 导出 Graphviz DOT、Perfetto JSON、Speedscope JSON、VCD 波形与交互式 HTML 报告
stabilize trace --html report.html --chrome trace.json --speedscope trace.speedscope.json --vcd trace.vcd --dot dag.dot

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
