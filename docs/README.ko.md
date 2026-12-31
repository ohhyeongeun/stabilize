# stabilize

[![CI](https://github.com/ohhyeongeun/stabilize/actions/workflows/ci.yml/badge.svg)](https://github.com/ohhyeongeun/stabilize/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-0-brightgreen.svg)](#설치)
[![Typed](https://img.shields.io/badge/typing-strict%20PEP%20561-3178c6.svg)](../src/stabilize/py.typed)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](../LICENSE)

[English](../README.md) · **한국어** · [简体中文](README.zh-CN.md)

**Python용 글리치-프리 자가조정 증분 연산(Self-Adjusting Computation) 엔진** — 동적 증분 DAG, 차분 전파 맵(`IncrMap`), 계층형 타이밍 휠(`TimingWheel`), Patience Diff, 스냅샷 기대치 테스트, Perfetto/HTML 프로파일링 및 인터랙티브 웹 워크벤치를 제공합니다.

[Jane Street (`github.com/janestreet`)](https://github.com/janestreet)의 오픈소스 엔지니어링 철학에서 영감을 받아, **외부 런타임 의존성 0개**의 순수 엄격 타입 Python 3.10+로 구현했습니다.

---

## 라이브 인터랙티브 웹 워크벤치

브라우저에서 실제 Python `stabilize` 엔진이 구동되는 5개 워크벤치(한국어·영어·중국어 실시간 전환 지원)를 바로 체험해 볼 수 있습니다:

- **라이브 사이트:** https://stabilize-workbench-4t5wmjiylq-de.a.run.app/?lang=ko

1. **DAG · 포트폴리오 리스크**: 블랙-숄즈 옵션 Greeks DAG, 허용 오차 `Cutoff` 노이즈 차단, 동적 `bind` 레짐 전환 및 무유령(phantom-free) 테스트, 높이 계층 SVG 인스펙터, Graphviz DOT·Perfetto JSON 내보내기
2. **L2 오더북 (`IncrMap`)**: $O(|\Delta|)$ 호가 업데이트, 근접 구간 `subrange`, `unordered_fold` 불균형 집계
3. **타이밍 휠 · 가상 시계**: 다계층 휠 슬롯 점유 시각화, $O(1)$ 알람 등록/취소 및 시간 전진 발화 로그
4. **Patience Diff 비교기**: 유일행 LIS 앵커 정렬 및 단어 단위 세분화 비교기
5. **실시간 벤치마크**: 증분 엔진 vs 전체 재계산 속도를 서버에서 실시간 측정

---

## `github.com/janestreet` 아키텍처 계보

| `stabilize` 모듈 | Jane Street 영감 | 핵심 알고리즘 |
|---|---|---|
| [`engine.py`](../src/stabilize/engine.py), [`heaps.py`](../src/stabilize/heaps.py), [`scope.py`](../src/stabilize/scope.py), [`cutoff.py`](../src/stabilize/cutoff.py) | [`janestreet/incremental`](https://github.com/janestreet/incremental) | 높이 버킷 intrusive $O(1)$ `RecomputeHeap`, 동적 `bind` 스코프 높이 불변식(`lhs_change.height < rhs_node.height`) 및 자동 무효화, `AdjustHeightsHeap` 높이 복구·순환 탐지(`CycleError`), `Observer` 필요성 추적, `Cutoff`, `freeze`, 주기적 드리프트 리셋 `unordered_array_fold`, `check_invariants()` |
| [`incr_map.py`](../src/stabilize/incr_map.py) | [`janestreet/incr_map`](https://github.com/janestreet/incr_map) | `_dirty_keys` 기반 전체 복사 없는 $O(|\Delta|)$ 델타 전파 (`map_values`, `filter_map`, `merge`, `unordered_fold`, `subrange`, `index_by`, `lookup`) |
| [`timing_wheel.py`](../src/stabilize/timing_wheel.py), [`clock.py`](../src/stabilize/clock.py) | [`janestreet/core`](https://github.com/janestreet/core) (`Timing_wheel`) | 다계층 캐스케이딩 타이밍 휠($O(1)$ 분할상환) 및 결정론적 가상 시계(`at`, `after`, `at_intervals`, `step_function`, `snapshot`) |
| [`trace.py`](../src/stabilize/trace.py) | [`janestreet/magic-trace`](https://github.com/janestreet/magic-trace) | 링버퍼 `Tracer`, Perfetto/Chrome Trace JSON, Graphviz DOT, 독립형 인터랙티브 HTML DAG 인스펙터 |
| [`patdiff.py`](../src/stabilize/patdiff.py), [`expect.py`](../src/stabilize/expect.py) | [`janestreet/patdiff`](https://github.com/janestreet/patdiff) & [`ppx_expect`](https://github.com/janestreet/ppx_expect) | 유일행 Patience Sorting LIS 앵커 기반 Patience Diff + 단어 단위 세분화 및 `.corrected` 기대치 테스트 |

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

# 벤치마크 실행
stabilize bench

# 실시간 멀티에셋 포트폴리오 리스크 데모
stabilize demo

# Graphviz DOT, Perfetto Trace JSON, HTML 리포트 내보내기
stabilize trace --html report.html --chrome trace.json --dot dag.dot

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
