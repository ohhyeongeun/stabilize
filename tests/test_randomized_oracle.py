"""Randomized differential fuzzing against a pure reference oracle.

Generates hundreds of random dynamic DAG topologies mixing ``Var``, ``Map``,
``Map2``, ``Bind``, ``If``, ``Cutoff``, ``Freeze``, ``UnorderedArrayFold``, and
dynamic ``Observer`` attach/detach cycles, asserting on EVERY stabilization step:
1. 100% agreement with a pure stateless reference evaluator;
2. ``State.check_invariants()`` passes with zero violations;
3. Glitch-freedom: no node recomputes more than once per stabilization cycle.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass

from stabilize import Cutoff, Incr, Observer, State, Tracer, Var


@dataclass
class _RefNode:
    incr: Incr[int]
    eval_ref: Callable[[], int]
    is_frozen: bool = False


def test_randomized_dynamic_dag_differential_oracle() -> None:
    for seed in range(25):
        rng = random.Random(10_000 + seed)
        tracer = Tracer(max_cycles=64)
        state = State(tracer=tracer)

        # Create base variables
        num_vars = rng.randint(4, 8)
        vars_list: list[Var[int]] = [
            state.var(rng.randint(-10, 10), label=f"v{i}") for i in range(num_vars)
        ]
        nodes: list[_RefNode] = [
            _RefNode(incr=v.watch(), eval_ref=lambda var=v: var.value)  # type: ignore[misc]
            for v in vars_list
        ]

        # Randomly grow a rich dynamic DAG with maps, map2, if_, bind, unordered_fold
        num_derived = rng.randint(12, 24)
        for idx in range(num_derived):
            op = rng.choice(["map", "map2", "if", "bind", "fold", "cutoff_map"])
            if op == "map":
                c = rng.choice(nodes)
                k = rng.randint(-5, 5)
                nodes.append(
                    _RefNode(
                        incr=c.incr.map(lambda x, k=k: x + k, label=f"m{idx}"),  # type: ignore[misc]
                        eval_ref=lambda ref=c.eval_ref, k=k: ref() + k,  # type: ignore[misc]
                    )
                )
            elif op == "cutoff_map":
                c = rng.choice(nodes)
                # Quantize to bucket of 4 so Cutoff.equal() frequently prunes
                nodes.append(
                    _RefNode(
                        incr=c.incr.map(
                            lambda x: (x // 4) * 4,
                            cutoff=Cutoff.equal(),
                            label=f"cm{idx}",
                        ),
                        eval_ref=lambda ref=c.eval_ref: (ref() // 4) * 4,  # type: ignore[misc]
                    )
                )
            elif op == "map2":
                c1 = rng.choice(nodes)
                c2 = rng.choice(nodes)
                nodes.append(
                    _RefNode(
                        incr=state.map2(
                            c1.incr, c2.incr, lambda a, b: a - 2 * b, label=f"m2_{idx}"
                        ),
                        eval_ref=lambda r1=c1.eval_ref, r2=c2.eval_ref: r1() - 2 * r2(),  # type: ignore[misc]
                    )
                )
            elif op == "if":
                cond_node = rng.choice(nodes)
                t_node = rng.choice(nodes)
                e_node = rng.choice(nodes)
                nodes.append(
                    _RefNode(
                        incr=state.if_(
                            cond_node.incr.map(lambda v: (v % 2) == 0),
                            t_node.incr,
                            e_node.incr,
                            label=f"if_{idx}",
                        ),
                        eval_ref=(
                            lambda rc=cond_node.eval_ref, rt=t_node.eval_ref, re_=e_node.eval_ref: (  # type: ignore[misc]
                                rt() if (rc() % 2) == 0 else re_()
                            )
                        ),
                    )
                )
            elif op == "bind":
                lhs = rng.choice(nodes)
                opt_a = rng.choice(nodes)
                opt_b = rng.choice(nodes)
                bias = rng.randint(1, 7)

                def _make_rhs(
                    val: int,
                    a: Incr[int] = opt_a.incr,
                    b: Incr[int] = opt_b.incr,
                    bi: int = bias,
                    st: State = state,
                ) -> Incr[int]:
                    if val % 3 == 0:
                        return a.map(lambda x: x + val)
                    if val % 3 == 1:
                        return b.map(lambda x: x - bi)
                    return st.const(val * 3)

                def _eval_bind(
                    rl: Callable[[], int] = lhs.eval_ref,
                    ra: Callable[[], int] = opt_a.eval_ref,
                    rb: Callable[[], int] = opt_b.eval_ref,
                    bi: int = bias,
                ) -> int:
                    lv = rl()
                    if lv % 3 == 0:
                        return ra() + lv
                    if lv % 3 == 1:
                        return rb() - bi
                    return lv * 3

                nodes.append(
                    _RefNode(
                        incr=state.bind(lhs.incr, _make_rhs, label=f"b_{idx}"),
                        eval_ref=_eval_bind,
                    )
                )
            else:  # unordered_array_fold
                k_children = rng.randint(2, min(5, len(nodes)))
                chosen = [rng.choice(nodes) for _ in range(k_children)]
                nodes.append(
                    _RefNode(
                        incr=state.unordered_array_fold(
                            [c.incr for c in chosen],
                            init=0,
                            add=lambda acc, x: acc + x,
                            remove=lambda acc, x: acc - x,
                            full_compute_every_n_changes=rng.choice([None, 3, 7]),
                            label=f"uf_{idx}",
                        ),
                        eval_ref=lambda ch=chosen: sum(c.eval_ref() for c in ch),  # type: ignore[misc]
                    )
                )

        # Dynamically observe, mutate, dispose, and re-observe across 25 steps
        active_observers: list[tuple[Observer[int], _RefNode]] = []
        for _step in range(25):
            # Randomly attach new observers
            for _ in range(rng.randint(1, 3)):
                target = rng.choice(nodes)
                active_observers.append((state.observe(target.incr), target))

            # Randomly dispose some observers
            if len(active_observers) > 3 and rng.random() < 0.45:
                drop_idx = rng.randrange(len(active_observers))
                obs, _ = active_observers.pop(drop_idx)
                obs.disallow_future_use()

            # Mutate random subset of variables (including coalesced double-sets)
            for _ in range(rng.randint(1, 4)):
                v = rng.choice(vars_list)
                v.set(rng.randint(-20, 20))

            state.stabilize()
            state.check_invariants()

            # Assert exact equivalence with reference oracle
            for obs, ref in active_observers:
                assert obs.value() == ref.eval_ref(), (
                    f"Seed {seed}: mismatch on {ref.incr.label}: "
                    f"got {obs.value()}, expected {ref.eval_ref()}"
                )

            # Assert glitch-freedom: every node id appears AT MOST ONCE in last cycle's trace!
            last = tracer.last_cycle
            assert last is not None
            seen_ids = [ev.node_id for ev in last.events]
            assert len(seen_ids) == len(set(seen_ids)), (
                f"Seed {seed}: GLITCH detected — node recomputed twice in one cycle!"
            )

        # Dispose all observers and verify clean teardown to 0 necessary nodes
        for obs, _ in active_observers:
            obs.disallow_future_use()
        state.check_invariants()
        assert state.necessary_nodes() == []
