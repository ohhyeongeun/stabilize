"""Cutoff policies for halting incremental change propagation.

Modeled directly after Jane Street's ``Incremental.Cutoff`` module: a cutoff
predicate decides whether a newly computed node value is equivalent enough to
the previous value that downstream dependents do not need to be recomputed.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

T = TypeVar("T")
K = TypeVar("K")


@dataclass(frozen=True, slots=True)
class Cutoff(Generic[T]):
    """Policy determining when incremental change propagation stops at a node.

    ``should_cutoff(old_value, new_value)`` returns ``True`` when the new value
    is considered unchanged relative to ``old_value``, preventing parent nodes
    from being scheduled for recomputation.
    """

    name: str
    _predicate: Callable[[T, T], bool]

    def should_cutoff(self, old_value: T, new_value: T) -> bool:
        """Return ``True`` if propagation should stop between old and new values."""
        return self._predicate(old_value, new_value)

    @staticmethod
    def always() -> Cutoff[Any]:
        """Always cut off after the initial computation (value never propagates again)."""
        return _ALWAYS

    @staticmethod
    def never() -> Cutoff[Any]:
        """Never cut off; always propagate every recomputation to parents."""
        return _NEVER

    @staticmethod
    def identity() -> Cutoff[Any]:
        """Cut off when ``old_value is new_value`` (equivalent to OCaml ``phys_equal``)."""
        return _IDENTITY

    @staticmethod
    def equal() -> Cutoff[Any]:
        """Cut off when ``old_value == new_value`` (with NaN-safe float handling)."""
        return _EQUAL

    @staticmethod
    def of_equal(eq: Callable[[T, T], bool], *, name: str = "equal") -> Cutoff[T]:
        """Construct a cutoff from a custom equality predicate ``eq(old, new)``."""
        return Cutoff(name=name, _predicate=eq)

    @staticmethod
    def create(
        predicate: Callable[[T, T], bool], *, name: str = "custom"
    ) -> Cutoff[T]:
        """Construct a cutoff from ``predicate(old_value, new_value) -> bool``."""
        return Cutoff(name=name, _predicate=predicate)

    @staticmethod
    def key(extractor: Callable[[T], K], *, name: str = "key") -> Cutoff[T]:
        """Cut off when ``extractor(old_value) == extractor(new_value)``."""

        def _pred(old: T, new: T) -> bool:
            return bool(extractor(old) == extractor(new))

        return Cutoff(name=name, _predicate=_pred)

    @staticmethod
    def abs_tol(eps: float) -> Cutoff[float]:
        """Cut off numeric values when ``abs(old - new) <= eps``."""
        if eps < 0 or math.isnan(eps):
            raise ValueError(f"abs_tol eps must be non-negative, got {eps!r}")

        def _pred(old: float, new: float) -> bool:
            if math.isnan(old) and math.isnan(new):
                return True
            if math.isnan(old) or math.isnan(new):
                return False
            if old == new:
                return True
            return abs(old - new) <= eps

        return Cutoff(name=f"abs_tol({eps:g})", _predicate=_pred)

    @staticmethod
    def rel_tol(rel: float, *, abs_eps: float = 0.0) -> Cutoff[float]:
        """Cut off numeric values via ``math.isclose(old, new, rel_tol=rel, abs_tol=abs_eps)``."""
        if rel < 0 or math.isnan(rel):
            raise ValueError(f"rel_tol must be non-negative, got {rel!r}")
        if abs_eps < 0 or math.isnan(abs_eps):
            raise ValueError(f"abs_eps must be non-negative, got {abs_eps!r}")

        def _pred(old: float, new: float) -> bool:
            if math.isnan(old) and math.isnan(new):
                return True
            return math.isclose(old, new, rel_tol=rel, abs_tol=abs_eps)

        return Cutoff(name=f"rel_tol({rel:g}, abs={abs_eps:g})", _predicate=_pred)

    def __repr__(self) -> str:
        return f"Cutoff({self.name})"


def _always_pred(_old: Any, _new: Any) -> bool:
    return True


def _never_pred(_old: Any, _new: Any) -> bool:
    return False


def _identity_pred(old: Any, new: Any) -> bool:
    return old is new


def _equal_pred(old: Any, new: Any) -> bool:
    if old is new:
        return True
    if isinstance(old, float) and isinstance(new, float) and math.isnan(old) and math.isnan(new):
        return True
    try:
        return bool(old == new)
    except Exception:
        return False


_ALWAYS: Cutoff[Any] = Cutoff(name="always", _predicate=_always_pred)
_NEVER: Cutoff[Any] = Cutoff(name="never", _predicate=_never_pred)
_IDENTITY: Cutoff[Any] = Cutoff(name="identity", _predicate=_identity_pred)
_EQUAL: Cutoff[Any] = Cutoff(name="equal", _predicate=_equal_pred)
