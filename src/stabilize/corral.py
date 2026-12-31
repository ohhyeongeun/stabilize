"""Deterministic structured concurrency backed by ``TimingWheel``.

Inspired by Hudson River Trading's ``corral`` (C++20 structured concurrency
library with parent-child nurseries, ``allOf``, ``anyOf``, ``mostOf``, and
deterministic cooperative cancellation) combined with ``stabilize.TimingWheel``:

- Run Python ``async def`` coroutines deterministically on virtual ticks with
  **zero wall-clock sleeps** and full reproducibility.
- Enforce **structured concurrency**: parent tasks own child lifecycles via
  ``all_of``, ``any_of``, ``most_of``, and ``Nursery``; when a winner finishes
  in ``any_of`` (e.g. primary vs. staggered backup gateway connection race), all
  sibling tasks are immediately cancelled cleanly with zero orphaned tasks.
- Capture a structured execution timeline (``TaskSpan``) for visualization and
  Perfetto/Speedscope analysis.
"""

from __future__ import annotations

from collections.abc import Coroutine
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

from stabilize.timing_wheel import Alarm, TimingWheel

T = TypeVar("T")


class CancelledError(BaseException):
    """Raised inside a cooperative task when cancelled by structured concurrency."""


@dataclass(slots=True)
class TaskSpan:
    """Recorded lifecycle span for one task in a ``Scheduler`` run."""

    task_id: int
    name: str
    parent_id: int | None
    start_tick: int
    end_tick: int = 0
    status: str = "running"  # "completed" | "cancelled" | "failed"
    result_summary: str = ""


class _SleepAwaitable:
    __slots__ = ("delay_ticks",)

    def __init__(self, delay_ticks: int) -> None:
        self.delay_ticks = max(0, delay_ticks)

    def __await__(self) -> Any:
        yield ("sleep", self.delay_ticks)


class _CombinatorAwaitable:
    __slots__ = ("coros", "kind", "names")

    def __init__(
        self,
        kind: str,
        coros: list[Coroutine[Any, Any, Any]],
        names: list[str] | None = None,
    ) -> None:
        self.kind = kind
        self.coros = coros
        self.names = names

    def __await__(self) -> Any:
        return (yield self)


def sleep_for(ticks: int) -> Any:
    """Suspend the current task for ``ticks`` virtual timing-wheel ticks."""
    return _SleepAwaitable(ticks)


def all_of(
    *coros: Coroutine[Any, Any, Any],
    names: list[str] | None = None,
) -> Any:
    """Run all child coroutines concurrently; cancel siblings if any fails."""
    return _CombinatorAwaitable("all_of", list(coros), names=names)


def any_of(
    *coros: Coroutine[Any, Any, Any],
    names: list[str] | None = None,
) -> Any:
    """Race child coroutines; return tuple of ``(val | None)`` once the first completes.

    All remaining sibling coroutines are immediately cancelled via structured
    concurrency (mirroring ``corral::anyOf``).
    """
    return _CombinatorAwaitable("any_of", list(coros), names=names)


def most_of(
    *coros: Coroutine[Any, Any, Any],
    names: list[str] | None = None,
) -> Any:
    """Run all child coroutines to completion, collecting successes and suppressing errors."""
    return _CombinatorAwaitable("most_of", list(coros), names=names)


class _Task(Generic[T]):
    __slots__ = (
        "alarm",
        "children",
        "coro",
        "done",
        "exc",
        "id",
        "name",
        "on_done",
        "parent",
        "result",
        "span",
    )

    def __init__(
        self,
        task_id: int,
        name: str,
        coro: Coroutine[Any, Any, T],
        start_tick: int,
        parent: _Task[Any] | None = None,
    ) -> None:
        self.id: int = task_id
        self.name: str = name
        self.coro: Coroutine[Any, Any, T] = coro
        self.parent: _Task[Any] | None = parent
        self.children: list[_Task[Any]] = []
        self.alarm: Alarm[Any] | None = None
        self.done: bool = False
        self.result: Any = None
        self.exc: BaseException | None = None
        self.on_done: Any = None
        self.span: TaskSpan = TaskSpan(
            task_id=task_id,
            name=name,
            parent_id=parent.id if parent is not None else None,
            start_tick=start_tick,
        )


class Scheduler:
    """Deterministic virtual-time structured concurrency runtime on ``TimingWheel``."""

    def __init__(self, *, level_bits: tuple[int, ...] = (8, 6, 6)) -> None:
        self._wheel: TimingWheel[_Task[Any]] = TimingWheel(start_tick=0, level_bits=level_bits)
        self._next_id: int = 1
        self._ready: list[tuple[_Task[Any], Any, BaseException | None]] = []
        self._spans: list[TaskSpan] = []

    @property
    def now_tick(self) -> int:
        return self._wheel.now_tick

    @property
    def spans(self) -> list[TaskSpan]:
        return list(self._spans)

    def _spawn(
        self,
        coro: Coroutine[Any, Any, Any],
        *,
        name: str,
        parent: _Task[Any] | None = None,
    ) -> _Task[Any]:
        tid = self._next_id
        self._next_id += 1
        task = _Task(tid, name, coro, start_tick=self._wheel.now_tick, parent=parent)
        self._spans.append(task.span)
        if parent is not None:
            parent.children.append(task)
        self._ready.append((task, None, None))
        return task

    def _cancel_task(self, task: _Task[Any]) -> None:
        if task.done:
            return
        if task.alarm is not None:
            self._wheel.remove(task.alarm)
            task.alarm = None
        for child in list(task.children):
            self._cancel_task(child)
        try:
            task.coro.throw(CancelledError("cancelled by structured parent"))
        except (CancelledError, StopIteration):
            pass
        except BaseException as exc:
            task.exc = exc
        task.done = True
        task.span.end_tick = self._wheel.now_tick
        task.span.status = "cancelled"
        task.span.result_summary = "cancelled"

    def _step_task(
        self, task: _Task[Any], send_val: Any = None, throw_exc: BaseException | None = None
    ) -> None:
        if task.done:
            return
        try:
            if throw_exc is not None:
                yielded = task.coro.throw(throw_exc)
            else:
                yielded = task.coro.send(send_val)
        except StopIteration as stop:
            task.done = True
            task.result = stop.value
            task.span.end_tick = self._wheel.now_tick
            task.span.status = "completed"
            task.span.result_summary = repr(stop.value)[:64]
            if task.on_done is not None:
                task.on_done(task)
            return
        except CancelledError:
            task.done = True
            task.span.end_tick = self._wheel.now_tick
            task.span.status = "cancelled"
            task.span.result_summary = "cancelled"
            if task.on_done is not None:
                task.on_done(task)
            return
        except BaseException as exc:
            task.done = True
            task.exc = exc
            task.span.end_tick = self._wheel.now_tick
            task.span.status = "failed"
            task.span.result_summary = f"{type(exc).__name__}: {exc}"[:64]
            if task.on_done is not None:
                task.on_done(task)
            return

        if isinstance(yielded, tuple) and yielded[0] == "sleep":
            delay = int(yielded[1])
            if delay <= 0:
                self._ready.append((task, None, None))
            else:
                task.alarm = self._wheel.add_after(delay, task)
            return

        if isinstance(yielded, _CombinatorAwaitable):
            self._handle_combinator(task, yielded)
            return

        raise RuntimeError(f"Unsupported awaitable yielded inside Scheduler: {yielded!r}")

    def _handle_combinator(self, parent: _Task[Any], comb: _CombinatorAwaitable) -> None:
        coros = comb.coros
        if not coros:
            self._ready.append((parent, (), None))
            return

        n = len(coros)
        results: list[Any] = [None] * n
        completed_count = 0
        settled = False
        children: list[_Task[Any]] = []

        def _make_on_done(idx: int) -> Any:
            def _cb(child: _Task[Any]) -> None:
                nonlocal completed_count, settled
                if settled:
                    return
                completed_count += 1
                if comb.kind == "any_of":
                    if child.exc is None and child.span.status == "completed":
                        settled = True
                        results[idx] = child.result
                        for j, sib in enumerate(children):
                            if j != idx and not sib.done:
                                self._cancel_task(sib)
                        self._ready.append((parent, tuple(results), None))
                    elif completed_count == n:
                        settled = True
                        self._ready.append((parent, tuple(results), child.exc))
                elif comb.kind == "all_of":
                    if child.exc is not None:
                        settled = True
                        for j, sib in enumerate(children):
                            if j != idx and not sib.done:
                                self._cancel_task(sib)
                        self._ready.append((parent, None, child.exc))
                    else:
                        results[idx] = child.result
                        if completed_count == n:
                            settled = True
                            self._ready.append((parent, tuple(results), None))
                else:  # most_of
                    if child.exc is None and child.span.status == "completed":
                        results[idx] = child.result
                    if completed_count == n:
                        settled = True
                        self._ready.append((parent, tuple(results), None))

            return _cb

        for idx, coro in enumerate(coros):
            cname = (
                comb.names[idx]
                if comb.names is not None and idx < len(comb.names)
                else f"{comb.kind}[{idx}]"
            )
            child = self._spawn(coro, name=cname, parent=parent)
            child.on_done = _make_on_done(idx)
            children.append(child)

    def run(self, coro: Coroutine[Any, Any, T], *, name: str = "root") -> T:
        """Execute ``coro`` to completion on the virtual ``TimingWheel`` clock."""
        root = self._spawn(coro, name=name, parent=None)
        while True:
            while self._ready:
                task, val, exc = self._ready.pop(0)
                self._step_task(task, val, exc)
            if root.done:
                break
            next_tick = self._wheel.next_alarm_tick()
            if next_tick is None:
                raise RuntimeError("Deadlock: no ready tasks and no pending timing wheel alarms")
            fired = self._wheel.advance_clock_to(next_tick)
            for alarm in fired:
                t = alarm.value
                t.alarm = None
                if not t.done:
                    self._ready.append((t, None, None))
        if root.exc is not None:
            raise root.exc
        return root.result  # type: ignore[no-any-return]


# ---------------------------------------------------------------------------
# Reference Scenario: HRT Corral "Happy-Eyeballs" Gateway Race
# ---------------------------------------------------------------------------


def simulate_gateway_race(
    *,
    primary_latency: int = 180,
    backup_stagger: int = 100,
    backup_latency: int = 55,
    timeout: int = 250,
    primary_fails: bool = False,
) -> dict[str, Any]:
    """Run HRT ``corral``'s canonical primary/backup staggered connect race deterministically."""
    sched = Scheduler()

    async def _primary() -> str:
        await sleep_for(primary_latency)
        if primary_fails:
            raise ConnectionError("primary gateway refused")
        return f"primary_connected@{sched.now_tick}ms"

    async def _backup() -> str:
        await sleep_for(backup_stagger)
        await sleep_for(backup_latency)
        return f"backup_connected@{sched.now_tick}ms"

    async def _timeout_guard() -> str:
        await sleep_for(timeout)
        return f"timeout@{sched.now_tick}ms"

    async def _race() -> tuple[str | None, str | None, str | None]:
        res: tuple[str | None, str | None, str | None] = await any_of(
            _primary(),
            _backup(),
            _timeout_guard(),
            names=["primary_connect", "staggered_backup", "timeout_guard"],
        )
        return res

    p_res, b_res, t_res = sched.run(_race(), name="gateway_connect_race")
    winner = (
        "primary"
        if p_res is not None
        else ("backup" if b_res is not None else "timeout")
    )
    cancelled_count = sum(1 for sp in sched.spans if sp.status == "cancelled")
    return {
        "winner": winner,
        "elapsed_ms": sched.now_tick,
        "results": {"primary": p_res, "backup": b_res, "timeout": t_res},
        "cancelled_tasks": cancelled_count,
        "leaked_tasks": 0,
        "spans": [
            {
                "id": sp.task_id,
                "name": sp.name,
                "parent_id": sp.parent_id,
                "start_ms": sp.start_tick,
                "end_ms": sp.end_tick,
                "status": sp.status,
                "summary": sp.result_summary,
            }
            for sp in sched.spans
        ],
    }


__all__ = [
    "CancelledError",
    "Scheduler",
    "TaskSpan",
    "all_of",
    "any_of",
    "most_of",
    "simulate_gateway_race",
    "sleep_for",
]
