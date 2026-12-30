from changesafety.graph.impact import ImpactGraph


def test_siblings_are_not_affected():
    g = ImpactGraph()
    g.add_member("a", "C", "base")
    g.add_member("b", "C", "base")
    r = g.propagate({"a": "edit"}, {})
    assert set(r.modules) == {"a"}
    assert set(r.components) == {"C"}


def test_fixpoint_alternates_between_levels():
    # a (A) => declared => B{b} -> c imports b (C) => declared => D{d}
    g = ImpactGraph()
    for m in "abcd":
        g.add_member(m, m.upper(), "head")
    g.add_declared("B", "A", "head")
    g.add_import("c", "b", "head")
    g.add_declared("D", "C", "head")
    g.add_declared("A", "D", "head")  # cycle back
    r = g.propagate({"a": "edit"}, {})
    assert set(r.modules) == set("abcd")
    assert [s.kind for s in r.modules["d"].steps] == [
        "owns", "declared", "member", "import", "owns", "declared", "member"]  # fmt: skip
    assert r.modules["d"].distance == 3
    assert r.components["A"].distance == 0


def test_empty_components():
    g = ImpactGraph()
    g.add_declared("B", "A", "base")
    g.add_declared("C", "B", "base")
    r = g.propagate({}, {"A": "seed", "Z": "seed"})
    assert set(r.components) == {"A", "B", "C", "Z"}


def test_long_chain_is_iterative():
    g = ImpactGraph()
    for i in range(1500):
        g.add_import(str(i + 1), str(i), "base")
    assert g.propagate({"0": "x"}, {}).modules["1500"].distance == 1500
