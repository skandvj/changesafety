"""Property tests. The oracle restates the specification as repeated set expansion."""

import re

from hypothesis import given
from hypothesis import strategies as st

from changesafety.analysis.paths import matches
from changesafety.graph.impact import ImpactGraph
from tests.helpers import manifest, snapshot

MODS = [f"m{i}" for i in range(7)]
COMPS = ["A", "B", "C", "D"]
mod, comp = st.sampled_from(MODS), st.sampled_from(COMPS)


def pairs(a, b):
    return st.lists(st.tuples(a, b).filter(lambda p: p[0] != p[1]), max_size=10)


graphs = st.fixed_dictionaries({
    "imports": pairs(mod, mod),
    "members": st.lists(st.tuples(mod, comp), max_size=10),
    "declared": pairs(comp, comp),
    "mseeds": st.sets(mod, max_size=2),
    "cseeds": st.sets(comp, max_size=1),
})  # fmt: skip


def oracle(g):
    """Relax distances until nothing changes."""
    inf = float("inf")
    m = dict.fromkeys(MODS, inf)
    touched = dict.fromkeys(COMPS, inf)
    whole = dict.fromkeys(COMPS, inf)
    for s in g["mseeds"]:
        m[s] = 0
    for s in g["cseeds"]:
        whole[s] = 0
    changed = True
    while changed:
        before = (dict(m), dict(touched), dict(whole))
        for c in COMPS:
            touched[c] = min(touched[c], whole[c])
        for x, c in g["members"]:
            m[x] = min(m[x], whole[c])
            touched[c] = min(touched[c], m[x])
        for dep, tgt in g["imports"]:
            m[dep] = min(m[dep], m[tgt] + 1)
        for dep, tgt in g["declared"]:
            whole[dep] = min(whole[dep], touched[tgt] + 1)
        changed = before != (m, touched, whole)
    return ({k: v for k, v in m.items() if v < inf},
            {k: v for k, v in touched.items() if v < inf})  # fmt: skip


def build(g, order=1):
    ig = ImpactGraph()
    for d, t in g["imports"][::order]:
        ig.add_import(d, t, "base")
    for x, c in g["members"][::order]:
        ig.add_member(x, c, "base")
    for d, t in g["declared"][::order]:
        ig.add_declared(d, t, "base")
    return ig.propagate(dict.fromkeys(g["mseeds"], "s"), dict.fromkeys(g["cseeds"], "s"))


@given(graphs)
def test_matches_oracle(g):
    r = build(g)
    assert ({k: v.distance for k, v in r.modules.items()},
            {k: v.distance for k, v in r.components.items()}) == oracle(g)  # fmt: skip


@given(graphs)
def test_insertion_order_irrelevant(g):
    assert build(g) == build(g, -1)


@given(graphs)
def test_explanations_are_real_paths(g):
    M, C = "module:{}".format, "component:{}".format
    valid = {("import", M(t), M(d)) for d, t in g["imports"]}
    valid |= {("owns", M(x), C(c)) for x, c in g["members"]}
    valid |= {("member", C(c), M(x)) for x, c in g["members"]}
    valid |= {("declared", C(t), C(d)) for d, t in g["declared"]}
    seeds = {M(s) for s in g["mseeds"]} | {C(s) for s in g["cseeds"]}
    r = build(g)
    for prefix, table in ((M, r.modules), (C, r.components)):
        for key, reached in table.items():
            here = reached.seed
            assert here in seeds
            for s in reached.steps:
                assert s.cause == here
                assert (s.kind, s.cause, s.node) in valid
                here = s.node
            assert here == prefix(key)
            assert reached.distance == sum(s.kind in ("import", "declared") for s in reached.steps)


@given(st.data(), pairs(mod, mod))
def test_graph_digest_independent_of_order(data, imports):
    files = {f"src/{m}.py": "".join(f"import {t}\n" for d, t in imports if d == m) for m in MODS}
    doc = manifest()
    shuffled = dict(data.draw(st.permutations(list(files.items()))))
    assert snapshot(files, doc).digest("v") == snapshot(shuffled, doc).digest("v")


def glob_regex(pattern):
    segs, out = pattern.split("/"), ""
    for i, seg in enumerate(segs):
        last = i == len(segs) - 1
        if seg == "**":
            out += "[^/]+(?:/[^/]+)*" if last else "(?:[^/]+/)*"
        else:
            out += seg.replace("*", "[^/]*").replace("?", "[^/]") + ("" if last else "/")
    return re.compile(out)


@given(
    st.lists(st.sampled_from(["a", "b", "*", "**", "a*", "?b", "*a*"]), min_size=1, max_size=4),
    st.lists(st.sampled_from(["a", "b", "ab", "ba"]), min_size=1, max_size=4),
)
def test_glob_matches_regex(pat, path):
    pat, path = "/".join(pat), "/".join(path)
    assert matches(pat, path) is bool(glob_regex(pat).fullmatch(path))
