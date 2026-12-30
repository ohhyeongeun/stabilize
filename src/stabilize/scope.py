"""Lexical/dynamic scopes for nodes created on the right-hand side of ``bind``.

Modeled after Jane Street's ``Incremental.Scope`` module.

Every node belongs to the scope in which it was created:
- ``TOP`` (height ``-1``) for top-level nodes;
- a ``BindScope`` (height equal to ``bind.lhs_change.height``) for nodes
  created while evaluating a ``bind`` callback.

Key invariant: for every necessary node ``n``, ``n.height > n.created_in.height``.
This guarantees that ``bind.lhs_change`` always runs *before* any node created
inside its right-hand side, eliminating phantom recomputations when both the
left-hand side and an external dependency of the right-hand side change in the
same stabilization cycle.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from stabilize.engine import BindData, Node


class Scope:
    """Scope in which incremental nodes are created."""

    __slots__ = ("bind", "is_valid", "nodes")

    def __init__(self, bind: BindData[Any, Any] | None = None) -> None:
        self.bind: BindData[Any, Any] | None = bind
        self.is_valid: bool = True
        self.nodes: list[Node[Any]] = []

    @property
    def is_top(self) -> bool:
        return self.bind is None

    @property
    def height(self) -> int:
        if self.bind is None:
            return -1
        return self.bind.lhs_change.height

    @property
    def is_necessary(self) -> bool:
        if self.bind is None:
            return True
        return self.bind.main.is_necessary

    def add_node(self, node: Node[Any]) -> None:
        if self.bind is not None:
            self.nodes.append(node)

    def __repr__(self) -> str:
        if self.bind is None:
            return "Scope(TOP)"
        return (
            f"Scope(bind_id={self.bind.main.id}, "
            f"height={self.height}, valid={self.is_valid}, nodes={len(self.nodes)})"
        )
