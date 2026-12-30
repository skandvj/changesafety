"""Reverse reachability over the union of base and head graphs.

The search runs once, breadth first, over three kinds of state:

  ("module", path)  the module is affected
  ("any", comp)     some part of the component is affected
  ("all", comp)     the whole component is affected, so every member module is

Transitions (cost in hops):
  module m -> module d          1  d imports m
  module m -> any c             0  c owns m
  any c    -> all d             1  d declares a dependency on c
  all c    -> any c             0
  all c    -> module m          0  c owns m

Because "any" never flows back into members, a change to one module does not
spread to its siblings. Each state is settled once, which gives the fixpoint
and a shortest explanation in a single pass.
"""

from collections import defaultdict, deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

type State = tuple[str, str]


@dataclass(frozen=True, order=True)
class Step:
    """One hop of an explanation: `node` is affected because of `cause`."""

    cause: str  # "module:<path>" or "component:<id>"
    node: str
    kind: str  # import | owns | declared | member
    sides: tuple[str, ...]


@dataclass(frozen=True)
class Reached:
    distance: int
    seed: str
    reason: str
    steps: tuple[Step, ...]


@dataclass(frozen=True)
class Impact:
    modules: dict[str, Reached]
    components: dict[str, Reached]


def label(state: State) -> str:
    return f"{'module' if state[0] == 'module' else 'component'}:{state[1]}"


class ImpactGraph:
    def __init__(self) -> None:
        # cause -> {(affected state, kind, cost): sides}
        self._out: dict[State, dict[tuple[State, str, int], set[str]]] = defaultdict(dict)

    def _add(self, cause: State, effect: State, kind: str, cost: int, side: str) -> None:
        self._out[cause].setdefault((effect, kind, cost), set()).add(side)

    def add_import(self, dependent: str, target: str, side: str) -> None:
        self._add(("module", target), ("module", dependent), "import", 1, side)

    def add_member(self, module: str, component: str, side: str) -> None:
        self._add(("module", module), ("any", component), "owns", 0, side)
        self._add(("all", component), ("module", module), "member", 0, side)
        self._add(("all", component), ("any", component), "same", 0, side)

    def add_declared(self, dependent: str, target: str, side: str) -> None:
        self._add(("any", target), ("all", dependent), "declared", 1, side)
        self._add(("all", dependent), ("any", dependent), "same", 0, side)
        self._add(("all", target), ("any", target), "same", 0, side)

    def propagate(
        self,
        module_seeds: Mapping[str, str],
        component_seeds: Mapping[str, str],
    ) -> Impact:
        """Seeds map an id to the reason it was seeded."""
        best: dict[State, tuple[int, State | None, Step | None, str, str]] = {}
        queue: deque[State] = deque()

        seeds: list[tuple[State, str]] = [(("module", m), r) for m, r in module_seeds.items()]
        seeds += [(("all", c), r) for c, r in component_seeds.items()]
        for state, reason in sorted(seeds, key=lambda s: label(s[0])):
            best[state] = (0, None, None, label(state), reason)
            queue.append(state)

        # Layered BFS: close over zero-cost transitions before taking the next hop.
        while queue:
            layer = sorted(queue, key=lambda s: (label(s), s[0]))
            queue.clear()
            pending: list[tuple[State, State, Step]] = []
            work = deque(layer)
            while work:
                state = work.popleft()
                dist, _, _, seed, reason = best[state]
                for (effect, kind, cost), sides in self._neighbors(state):
                    if effect in best:
                        continue
                    step = Step(label(state), label(effect), kind, sides)
                    if cost:
                        pending.append((state, effect, step))
                    else:
                        best[effect] = (dist, state, step, seed, reason)
                        work.append(effect)
            for state, effect, step in pending:
                if effect not in best:
                    dist, _, _, seed, reason = best[state]
                    best[effect] = (dist + 1, state, step, seed, reason)
                    queue.append(effect)

        def explain(state: State) -> Reached:
            dist, prev, step, seed, reason = best[state]
            steps: list[Step] = []
            while prev is not None and step is not None:
                if step.kind != "same":
                    steps.append(step)
                _, prev, step, _, _ = best[prev]
            return Reached(dist, seed, reason, tuple(reversed(steps)))

        modules = {s[1]: explain(s) for s in sorted(best) if s[0] == "module"}
        components: dict[str, Reached] = {}
        # "all" sorts before "any", so a whole-component arrival wins ties.
        for s in sorted(best):
            if s[0] != "module" and (
                s[1] not in components or best[s][0] < components[s[1]].distance
            ):
                components[s[1]] = explain(s)
        return Impact(modules, components)

    def _neighbors(self, state: State) -> Iterable[tuple[tuple[State, str, int], tuple[str, ...]]]:
        out = self._out.get(state, {})
        return [(k, tuple(sorted(out[k]))) for k in sorted(out)]
