"""Merge recordings from several machines and update them after partial runs."""
import gzip
import json
import os

IDX = ("code", "reads", "lists")
RAW = ("after", "links", "opaque")


def load(path):
    with gzip.open(path, "rt") as f:
        return json.load(f)


def save(doc, path):
    tmp = f"{path}.{os.getpid()}.tmp"
    with gzip.open(tmp, "wt", compresslevel=3) as f:
        json.dump(doc, f)
    os.replace(tmp, path)


def _open(doc):
    T = doc["table"]

    def ctx(c):
        o = {k: {T[i] for i in c.get(k, ())} for k in IDX}
        o.update({k: set(c.get(k, ())) for k in RAW})
        o["spawn"] = c.get("spawn", 0)
        return o
    return {"tests": dict(doc["tests"]), "ctx": {k: ctx(c) for k, c in doc["ctx"].items()}, "global": ctx(doc["global"]),
            "imports": {(m, l): {T[i] for i in ids} for m, ls in doc["imports"].items() for l, ids in ls.items()},
            "loaded": set(doc["loaded"]), "edges": {tuple(e) for e in doc["edges"]}, "errors": set(doc.get("errors", ())),
            "setup": dict(doc.get("setup", {}))}


def _close(d):
    names = set()
    for c in list(d["ctx"].values()) + [d["global"]]:
        for k in IDX:
            names |= c[k]
    for v in d["imports"].values():
        names |= v
    table = sorted(names)
    ix = {n: i for i, n in enumerate(table)}

    def ctx(c):
        o = {k: sorted(ix[x] for x in c[k]) for k in IDX if c[k]}
        o.update({k: sorted(c[k]) for k in RAW if c[k]})
        if c["spawn"]:
            o["spawn"] = c["spawn"]
        return o
    imp = {}
    for (m, l), v in sorted(d["imports"].items()):
        imp.setdefault(m, {})[l] = sorted(ix[x] for x in v)
    return {"v": 1, "tests": dict(sorted(d["tests"].items())), "ctx": {k: ctx(c) for k, c in sorted(d["ctx"].items())},
            "global": ctx(d["global"]), "imports": imp, "loaded": sorted(d["loaded"]),
            "edges": sorted(map(list, d["edges"])), "errors": sorted(d["errors"]),
            "setup": dict(sorted(d["setup"].items())), "table": table}


def _union(a, b):
    for k in IDX + RAW:
        a[k] |= b[k]
    a["spawn"] = max(a["spawn"], b["spawn"])


def _pick(a, b):
    return max(a, b, key=lambda x: json.dumps(x, sort_keys=True))


def _join(a, b):
    for t, v in b["tests"].items():
        a["tests"][t] = _pick(a["tests"][t], v) if t in a["tests"] else v
    for k, c in b["ctx"].items():
        if k in a["ctx"]:
            _union(a["ctx"][k], c)
        else:
            a["ctx"][k] = c
    _union(a["global"], b["global"])
    for k, v in b["imports"].items():
        a["imports"].setdefault(k, set()).update(v)
    for k in ("loaded", "edges", "errors"):
        a[k] |= b[k]
    for k, v in b["setup"].items():
        a["setup"][k] = max(a["setup"].get(k, 0), v)
    return a


def merge(docs):
    """Union of recordings. The result does not depend on their order."""
    docs = [_open(d) for d in docs]
    acc = docs[0]
    for d in docs[1:]:
        _join(acc, d)
    return _close(acc)


def update(old, new, keep=None):
    """Replace what `new` observed. Tests in `old` that did not run keep their data.
    `keep`, when given, is the set of tests that still exist."""
    a, b = _open(old), _open(new)
    for t in b["tests"]:
        a["ctx"].pop(t, None)
        a["tests"].pop(t, None)
    a["setup"].update(b["setup"])
    _join(a, b)
    if keep is not None:
        for t in [t for t in a["tests"] if t not in keep and t not in b["tests"]]:
            del a["tests"][t]
            a["ctx"].pop(t, None)
    return _close(a)
