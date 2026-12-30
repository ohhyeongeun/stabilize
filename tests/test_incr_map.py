"""Unit and randomized oracle tests for ``MapVar`` and ``IncrMap``."""

from __future__ import annotations

import random

from stabilize import MapVar, State


def test_incr_map_o_delta_work_counts() -> None:
    """Verify ``map_values`` and ``unordered_fold`` do O(|delta|) work, not O(N)."""
    s = State()
    mv: MapVar[int, int] = MapVar(s, {i: i * 10 for i in range(1000)})
    map_fn_calls = 0

    def _transform(_k: int, v: int) -> int:
        nonlocal map_fn_calls
        map_fn_calls += 1
        return v + 1

    derived = mv.watch().map_values(_transform)
    fold_ops = 0

    def _add(acc: int, _k: int, v: int) -> int:
        nonlocal fold_ops
        fold_ops += 1
        return acc + v

    def _rem(acc: int, _k: int, v: int) -> int:
        nonlocal fold_ops
        fold_ops += 1
        return acc - v

    total = derived.unordered_fold(init=0, add=_add, remove=_rem)
    obs = s.observe(total)
    s.stabilize()
    assert obs.value() == sum(i * 10 + 1 for i in range(1000))
    assert map_fn_calls == 1000
    assert fold_ops == 1000

    # Mutate 1 single key -> map_fn runs ONCE and fold does 2 ops (remove+add), NOT 1000!
    map_fn_calls = 0
    fold_ops = 0
    mv.set(42, 500)
    s.stabilize()
    assert map_fn_calls == 1
    assert fold_ops == 2
    assert obs.value() == sum(i * 10 + 1 for i in range(1000)) - 421 + 501

    # No-op set followed by revert before stabilize -> ZERO work downstream!
    map_fn_calls = 0
    fold_ops = 0
    mv.set(10, 9999)
    mv.set(10, 100)
    s.stabilize()
    assert map_fn_calls == 0
    assert fold_ops == 0
    s.check_invariants()


def test_incr_map_combinators_filter_merge_subrange_index_lookup() -> None:
    s = State()
    left: MapVar[str, int] = MapVar(s, {"a": 1, "b": 2, "c": 3, "d": 4})
    right: MapVar[str, int] = MapVar(s, {"b": 20, "c": 30, "e": 50})

    evens = left.watch().filter_map(lambda _k, v: v * 10 if v % 2 == 0 else None)
    joined = left.watch().merge(
        right.watch(),
        lambda _k, lv, rv: (lv or 0) + (rv or 0),
    )
    bounds = s.var(("b", "d"))
    sliced = left.watch().subrange(bounds.watch())
    grouped = left.watch().index_by(lambda _k, v: "even" if v % 2 == 0 else "odd")
    lookup_b = left.watch().lookup("b")
    keys_node = left.watch().keys()
    len_node = left.watch().length()

    o_evens = evens.observe()
    o_joined = joined.observe()
    o_sliced = sliced.observe()
    o_grouped = grouped.observe()
    o_b = s.observe(lookup_b)
    o_keys = s.observe(keys_node)
    o_len = s.observe(len_node)

    s.stabilize()
    assert o_evens.value() == {"b": 20, "d": 40}
    assert o_joined.value() == {"a": 1, "b": 22, "c": 33, "d": 4, "e": 50}
    assert o_sliced.value() == {"b": 2, "c": 3, "d": 4}
    assert o_grouped.value() == {"odd": {"a": 1, "c": 3}, "even": {"b": 2, "d": 4}}
    assert o_b.value() == 2
    assert o_keys.value() == frozenset({"a", "b", "c", "d"})
    assert o_len.value() == 4

    # Mutate both maps and tighten subrange bounds
    left.set("a", 6)  # odd -> even!
    left.remove("d")
    right.set("a", 100)
    right.remove("e")
    bounds.set(("a", "b"))
    s.stabilize()

    assert o_evens.value() == {"a": 60, "b": 20}
    assert o_joined.value() == {"a": 106, "b": 22, "c": 33}
    assert o_sliced.value() == {"a": 6, "b": 2}
    assert o_grouped.value() == {"odd": {"c": 3}, "even": {"a": 6, "b": 2}}
    assert o_len.value() == 3
    s.check_invariants()


def test_incr_map_randomized_oracle() -> None:
    rng = random.Random(2026)
    s = State()
    mv_a: MapVar[int, int] = MapVar(s)
    mv_b: MapVar[int, int] = MapVar(s)
    ref_a: dict[int, int] = {}
    ref_b: dict[int, int] = {}

    fmap = mv_a.watch().filter_map(lambda _k, v: v * 2 if v > 0 else None)
    merged = fmap.merge(
        mv_b.watch(),
        lambda _k, lv, rv: (lv or 0) - (rv or 0) if (lv is not None or rv is not None) else None,
    )
    total = merged.unordered_fold(
        init=0,
        add=lambda acc, _k, v: acc + v,
        remove=lambda acc, _k, v: acc - v,
        full_compute_every_n_changes=17,
    )
    idx = mv_a.watch().index_by(lambda _k, v: abs(v) % 3)

    o_merged = merged.observe()
    o_total = s.observe(total)
    o_idx = idx.observe()

    for _ in range(100):
        for _op in range(rng.randint(1, 6)):
            k = rng.randint(0, 19)
            action = rng.choice(["set_a", "del_a", "set_b", "del_b"])
            if action == "set_a":
                v = rng.randint(-5, 10)
                mv_a.set(k, v)
                ref_a[k] = v
            elif action == "del_a":
                mv_a.remove(k)
                ref_a.pop(k, None)
            elif action == "set_b":
                v = rng.randint(-5, 10)
                mv_b.set(k, v)
                ref_b[k] = v
            else:
                mv_b.remove(k)
                ref_b.pop(k, None)

        s.stabilize()
        s.check_invariants()

        exp_fmap = {k: v * 2 for k, v in ref_a.items() if v > 0}
        exp_merged = {
            k: exp_fmap.get(k, 0) - ref_b.get(k, 0)
            for k in (set(exp_fmap) | set(ref_b))
        }
        exp_idx: dict[int, dict[int, int]] = {}
        for k, v in ref_a.items():
            exp_idx.setdefault(abs(v) % 3, {})[k] = v

        assert o_merged.value() == exp_merged
        assert o_total.value() == sum(exp_merged.values())
        assert o_idx.value() == exp_idx
