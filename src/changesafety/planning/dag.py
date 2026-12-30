"""Deterministic topological ordering (Kahn's algorithm)."""

import heapq
from collections.abc import Iterable, Mapping

from changesafety.errors import ConfigError


def topo_order(deps: Mapping[str, Iterable[str]]) -> list[str]:
    """Prerequisites first; ties broken by name. Rejects cycles and unknown nodes."""
    remaining: dict[str, int] = {}
    users: dict[str, list[str]] = {n: [] for n in deps}
    for node, prereqs in deps.items():
        ps = set(prereqs)
        for p in ps:
            if p not in deps:
                raise ConfigError(f"task {node!r} depends on missing task {p!r}")
            users[p].append(node)
        remaining[node] = len(ps)
    ready = [n for n, k in remaining.items() if k == 0]
    heapq.heapify(ready)
    order = []
    while ready:
        n = heapq.heappop(ready)
        order.append(n)
        for u in users[n]:
            remaining[u] -= 1
            if remaining[u] == 0:
                heapq.heappush(ready, u)
    if len(order) != len(deps):
        stuck = sorted(n for n, k in remaining.items() if k)
        raise ConfigError(f"cycle in check dependencies involving: {', '.join(stuck)}")
    return order
