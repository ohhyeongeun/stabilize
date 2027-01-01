# stabilize

[![CI](https://github.com/ohhyeongeun/stabilize/actions/workflows/ci.yml/badge.svg)](https://github.com/ohhyeongeun/stabilize/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-0-brightgreen.svg)](#설치)
[![Typed](https://img.shields.io/badge/typing-strict%20PEP%20561-3178c6.svg)](../src/stabilize/py.typed)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](../LICENSE)

[English](../README.md) · **한국어** · [简体中文](README.zh-CN.md)

**Python용 글리치-프리 자가조정 증분 연산(Self-Adjusting Computation) 엔진** — 동적 증분 DAG, 차분 전파 L2/L3 오더북(`IncrMap` · `L3BookBuilder`), 계층형 타이밍 휠(`TimingWheel`), 타입 안전 Python Alert DSL · 메타 알람, 결정론적 구조적 동시성(`corral`), 지배 자원 공정성 스케줄러(`Cook` DRF), SHA-256 내용 주소 프로비넌스 · FastFreeze 체크포인트(`memento`), 맥락 진단 단언(`marbles`), 고신뢰 메시지 브로커(`blazingmq`), 고수위 메모리 프로파일러 · 예산 가드(`memray`), 비정상성 시계열 인과 DAG 탐색(`causal`), Patience Diff, 스냅샷 기대치 테스트, 실시간 금융 API 스트리밍 및 10-탭 인터랙티브 웹 워크벤치를 제공합니다.

[Jane Street (`github.com/janestreet`)](https://github.com/janestreet), [Hudson River Trading (`github.com/hudson-trading`)](https://github.com/hudson-trading), [Two Sigma (`github.com/twosigma`)](https://github.com/twosigma), [Bloomberg (`github.com/bloomberg`)](https://github.com/bloomberg), [IMC Trading (`github.com/imc-trading`)](https://github.com/imc-trading)의 오픈소스 엔지니어링 철학과 Millennium Execution Services의 알고리즘 체결·TCA 연구 개념을 통합하여, **외부 런타임 의존성 0개**의 순수 엄격 타입 Python 3.10+로 구현했습니다.

---

## 라이브 인터랙티브 웹 워크벤치

브라우저에서 실제 Python `stabilize` 엔진과 [`ohhyeongeun/open-data-api-hub`](https://github.com/ohhyeongeun/open-data-api-hub)의 무인증 공식 금융 API 실시간 스트림이 구동되는 12개 워크벤치(한국어·영어·중국어 실시간 전환 지원)를 바로 체험해 볼 수 있습니다:

- **라이브 사이트:** https://stabilize-workbench-4t5wmjiylq-de.a.run.app/?lang=ko

1. **실시간 API 피드 (`open-data-api-hub` SSE)**: Deribit 실시간 BTC/ETH L2 오더북(`IncrMap` $O(|\Delta|)$)·옵션 내재변동성, 뉴욕연은 EFFR, ECB 환율(`USD/KRW`·`USD/JPY`)·10년물 국채 수익률, 캐나다은행 `USD/CAD`, Binance(지역 제한 투명 표시) 실시간 SSE 스트리밍 및 포트폴리오 DAG 동기화
2. **DAG · 포트폴리오 리스크**: 블랙-숄즈 옵션 Greeks DAG, 허용 오차 `Cutoff` 노이즈 차단, 동적 `bind` 레짐 전환 및 무유령(phantom-free) 테스트, 높이 계층 SVG 인스펙터, Graphviz DOT·Perfetto·Speedscope JSON·VCD 파형 내보내기
3. **L2 / L3 오더북 (`IncrMap` + `L3BookBuilder`)**: $O(|\Delta|)$ 호가 집계, 근접 구간 `subrange`, 개별 주문 FIFO 대기열(`ADD`/`MODIFY`/`EXECUTE`/`DELETE`) 실시간 동기화
4. **타이밍 휠 · 가상 시계**: 다계층 휠 슬롯 점유 시각화, $O(1)$ 알람 등록/취소 및 시간 전진 발화 로그
5. **Alert DSL · 메타 알람**: 타입 안전 Python 표현식을 MetricsQL + 증분 DAG로 컴파일(`for_cycles` 히스테리시스) 및 플래핑·알림 폭주 메타 알람 감시
6. **구조적 동시성 (`Corral`)**: `TimingWheel` 가상 틱 기반 `any_of` 게이트웨이 레이스, 자동 형제 태스크 취소(누수 0건), 실시간 SVG 간트 타임라인
7. **공정 스케줄러 · 프로비넌스 (`Cook` · `Memento` · `FastFreeze`)**: CPU/RAM/GPU 지배 자원 공정성(DRF) 스케줄링·선점 시뮬레이터, SHA-256 내용 주소 메모이제이션(진동 입력 캐시 적중), FastFreeze DAG 체크포인트 동결/복원 및 Patience Diff 롤백 비교
8. **메시지 큐 · 메모리 · 인과 DAG (`BlazingMQ` · `Memray` · `Causal-TS`)**: 우선순위 페일오버·팬아웃·독약 메시지 격리·배압 브로커, 피크 고수위·누수·예산 가드 메모리 프로파일러, `CDNOTS` 비정상성 보정 시계열 인과 그래프 탐색 및 라이브 `State` DAG 충격 예측
9. **Patience Diff 비교기**: 유일행 LIS 앵커 정렬 및 단어 단위 세분화 비교기
10. **실시간 벤치마크**: 증분 엔진 vs 전체 재계산 속도를 서버에서 실시간 측정

---

## `janestreet`, `hudson-trading`, `twosigma` & `bloomberg` 아키텍처 계보

### Jane Street (`github.com/janestreet`)

| `stabilize` 모듈 | Jane Street 영감 | 핵심 알고리즘 |
|---|---|---|
| [`engine.py`](../src/stabilize/engine.py), [`heaps.py`](../src/stabilize/heaps.py), [`scope.py`](../src/stabilize/scope.py), [`cutoff.py`](../src/stabilize/cutoff.py) | [`janestreet/incremental`](https://github.com/janestreet/incremental) | 높이 버킷 intrusive $O(1)$ `RecomputeHeap`, 동적 `bind` 스코프 높이 불변식(`lhs_change.height < rhs_node.height`) 및 자동 무효화, `AdjustHeightsHeap` 높이 복구·순환 탐지(`CycleError`), `Observer` 필요성 추적, `Cutoff`, `freeze`, 주기적 드리프트 리셋 `unordered_array_fold`, `check_invariants()` |
| [`incr_map.py`](../src/stabilize/incr_map.py) | [`janestreet/incr_map`](https://github.com/janestreet/incr_map) | `_dirty_keys` 기반 전체 복사 없는 $O(|\Delta|)$ 델타 전파 (`map_values`, `filter_map`, `merge`, `unordered_fold`, `subrange`, `index_by`, `lookup`) |
| [`timing_wheel.py`](../src/stabilize/timing_wheel.py), [`clock.py`](../src/stabilize/clock.py) | [`janestreet/core`](https://github.com/janestreet/core) (`Timing_wheel`) | 다계층 캐스케이딩 타이밍 휠($O(1)$ 분할상환) 및 결정론적 가상 시계(`at`, `after`, `at_intervals`, `step_function`, `snapshot`) |
| [`trace.py`](../src/stabilize/trace.py) | [`janestreet/magic-trace`](https://github.com/janestreet/magic-trace) | 링버퍼 `Tracer`, Perfetto/Chrome Trace JSON, Graphviz DOT, 독립형 인터랙티브 HTML DAG 인스펙터 |
| [`patdiff.py`](../src/stabilize/patdiff.py), [`expect.py`](../src/stabilize/expect.py) | [`janestreet/patdiff`](https://github.com/janestreet/patdiff) & [`ppx_expect`](https://github.com/janestreet/ppx_expect) | 유일행 Patience Sorting LIS 앵커 기반 Patience Diff + 단어 단위 세분화 및 `.corrected` 기대치 테스트 |

### Hudson River Trading (`github.com/hudson-trading`)

| `stabilize` 모듈 | Hudson River Trading 영감 | 핵심 알고리즘 |
|---|---|---|
| [`bookbuilder.py`](../src/stabilize/bookbuilder.py) | [`hudson-trading/wwhrt-bookbuilder-workshop`](https://github.com/hudson-trading/wwhrt-bookbuilder-workshop) | 개별 주문 단위 Level-3 `L3BookBuilder` (`ADD`/`MODIFY`/`EXECUTE`/`DELETE`), $O(1)$ 주문 조회 및 가격-시간 FIFO 우선순위 규칙, `IncrMap` 실시간 동기화 |
| [`alerts.py`](../src/stabilize/alerts.py) | [`hudson-trading/heracles-ql`](https://github.com/hudson-trading/heracles-ql) | 타입 안전 Python Alerting DSL (`Metric`, `abs`, `rolling_avg`, `delta`), MetricsQL 렌더링, `for_cycles` 히스테리시스 DAG 컴파일 및 플래핑/폭주 감시 메타 알람 |
| [`corral.py`](../src/stabilize/corral.py) | [`hudson-trading/corral`](https://github.com/hudson-trading/corral) | `TimingWheel` 가상 시계 위 결정론적 구조적 동시성 (`Scheduler`, `sleep_for`, `all_of`, `any_of`, `most_of`), 자동 형제 취소 및 제로 누수 보장 |
| [`trace.py`](../src/stabilize/trace.py) (`export_speedscope`, `export_vcd`) | [`hudson-trading/chronon`](https://github.com/hudson-trading/chronon) & [`wavetools`](https://github.com/hudson-trading/wavetools) | Speedscope JSON (`speedscope.app`) 및 GTKWave/`wavetools` 호환 IEEE 1364 `.vcd` 하드웨어 파형 내보내기 |

### Two Sigma (`github.com/twosigma`)

| `stabilize` 모듈 | Two Sigma 영감 | 핵심 알고리즘 |
|---|---|---|
| [`cook.py`](../src/stabilize/cook.py) | [`twosigma/Cook`](https://github.com/twosigma/Cook) | 지배 자원 공정성(DRF) 다중 자원 스케줄러 (`CookScheduler`, CPU/RAM/GPU `ResourcePool`), 최저 지배 점유율 사용자 우선 배정 및 고우선순위 작업 선점(preemption)으로 헤드오브라인 기아 방지 |
| [`memento.py`](../src/stabilize/memento.py) | [`twosigma/memento`](https://github.com/twosigma/memento), [`uberjob`](https://github.com/twosigma/uberjob) & [`fastfreeze`](https://github.com/twosigma/fastfreeze) | 정규화 SHA-256 `(함수명, 버전, 입력)` 내용 주소 프로비넌스 캐시 (`MementoStore`, `memento_map`, `memento_map2`, 선택적 JSON 디스크 영속화) 및 `CheckpointManager` (`freeze` / `restore` + Patience Diff) |
| [`marbles.py`](../src/stabilize/marbles.py) | [`twosigma/marbles`](https://github.com/twosigma/marbles) | `Note` · `Context` · `Expected`/`Actual` · 자동 Patience Diff를 결합한 맥락 진단 단언 (`assert_marble`, `assert_dag_invariant`, `MarbleAssertionError`) |

### Bloomberg (`github.com/bloomberg`)

| `stabilize` 모듈 | Bloomberg 영감 | 핵심 알고리즘 |
|---|---|---|
| [`blazingmq.py`](../src/stabilize/blazingmq.py) | [`bloomberg/blazingmq`](https://github.com/bloomberg/blazingmq) | 우선순위(`PRIORITY`) 페일오버·다중 앱 팬아웃(`FANOUT`)·브로드캐스트(`BROADCAST`) 라우팅, `dedup_key` 중복 제거, 고/저수위 배압, 독약 메시지(`dead_letters`) 격리 및 `State` DAG 지표 바인딩 |
| [`memray.py`](../src/stabilize/memray.py) | [`bloomberg/memray`](https://github.com/bloomberg/memray) & [`pytest-memray`](https://github.com/bloomberg/pytest-memray) | 외부 의존성 없는 `tracemalloc` 기반 피크 고수위·GC 후 잔존 누수 감지·로그 할당 히스토그램·상위 핫스팟 프로파일러 (`MemoryProfiler`, `profile_stabilize`, `assert_memory_limit`) |
| [`causal.py`](../src/stabilize/causal.py) | [`bloomberg/causal-ts`](https://github.com/bloomberg/causal-ts) | 시차 편상관·그레인저 F-검정 및 `CDNOTS` 비정상성 시간 인덱스 보정으로 공통 추세 허위 인과를 억제하고 라이브 `State` 예측 DAG로 컴파일 (`discover_causal_graph`, `compile_causal_dag`) |

---

## 설치

Python 3.10+ 필요, 런타임 의존성 0개:

```bash
git clone https://github.com/ohhyeongeun/stabilize.git
cd stabilize
pip install -e ".[dev]"
```

---

## 빠른 시작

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

# 같은 사이클에서 denom=0과 가드 비활성화가 동시에 발생해도
# bind.lhs_change가 먼저 실행되어 inv_denom을 무효화하므로 ZeroDivisionError가 발생하지 않습니다.
denom.set(0.0)
use_inverse.set(False)
state.stabilize()
assert obs.value() == 0.0
state.check_invariants()
```

---

## 실측 벤치마크

`python -m stabilize bench` 기준(Python 3.12, 단일 코어, 순수 Python):

| 벤치마크 | 워크로드 | 증분 (`stabilize`) | 전체 재계산 | 가속 배수 | 수치 오차 |
|---|---|---:|---:|---:|---:|
| **옵션 포트폴리오 Greeks DAG** | 옵션 1,000개, 기초자산 50개, 500틱 | **104.8 ms** (11,500회) | 2,280.4 ms (500,000회) | **21.8배** | `0.00e+00` |
| **`IncrMap` L2 오더북** | 호가 5,000레벨, 1,000틱 | **26.5 ms** | 399.9 ms | **15.1배** | `1.12e-08` |
| **계층형 `TimingWheel`** | 알람 20,000건 등록·캐스케이드 | **총 82.2 ms** | — | **초당 243,385건** | 정확한 틱 순서 |

---

## CLI 사용법

```bash
# 로컬 인터랙티브 웹 워크벤치 실행 (EN / 한국어 / 简体中文 지원)
stabilize serve --port 8080

# 터미널에서 open-data-api-hub 실시간 금융 API 스트리밍
stabilize live --ticks 3 --interval 2.0 --instrument BTC-PERPETUAL

# 벤치마크 실행
stabilize bench

# 실시간 멀티에셋 포트폴리오 리스크 데모
stabilize demo

# Graphviz DOT, Perfetto JSON, Speedscope JSON, VCD 파형, HTML 리포트 내보내기
stabilize trace --html report.html --chrome trace.json --speedscope trace.speedscope.json --vcd trace.vcd --dot dag.dot

# 두 파일 간 Patience Diff 계산
stabilize diff old.txt new.txt --color
```

## 검증 및 라이선스

```bash
pytest -v
mypy --strict src tests examples main.py
ruff check src tests examples main.py
```

상세 내부 불변식과 알고리즘 설계는 [`ARCHITECTURE.md`](../ARCHITECTURE.md)를 참고하세요. 라이선스는 MIT([`LICENSE`](../LICENSE))입니다.
