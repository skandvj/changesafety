"""Project-wide index: module resolution, reverse references, and recorded usage."""
import gzip
import hashlib
import json
import os
from collections import defaultdict

from .bits import ZERO, Bits, union
from .model import Module

_cache = {}


def normpath(p):
    """Drop ./ and other path noise so a recorded read matches the git path."""
    if not p:
        return p
    p = p.replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    n = os.path.normpath(p).replace("\\", "/")
    return p if n == "." else n


def key(path, src):
    return (path, hashlib.blake2b(src, digest_size=12).digest())


def parse(path, src):
    k = key(path, src)
    m = _cache.get(k)
    if m is None:
        m = _cache[k] = Module(path, src)
    return m


class Recording:
    """Recorded usage with test sets stored as compact bit sets."""

    def __init__(self, doc):
        if isinstance(doc, (str, os.PathLike)):
            with gzip.open(doc, "rt") as f:
                doc = json.load(f)
        T = doc["table"]
        self.tests = list(doc["tests"])
        self.info = [doc["tests"][t] for t in self.tests]
        self.bit = {t: Bits(frozenset((i,))) for i, t in enumerate(self.tests)}
        self.all = Bits.full(len(self.tests))
        ctx = doc["ctx"]
        users = {t: [i] for i, t in enumerate(self.tests)}
        # shared contexts (fixtures, collection) belong to every test that links to them
        shared = defaultdict(set)
        for i, t in enumerate(self.tests):
            for l in ctx.get(t, {}).get("links", ()):
                shared[l].add(i)
        for _ in range(6):
            changed = False
            for l in list(shared):
                for m in ctx.get(l, {}).get("links", ()):
                    if not shared[l] <= shared[m]:
                        shared[m] |= shared[l]
                        changed = True
            if not changed:
                break
        users.update(shared)
        self.users = {k: Bits.of(v) for k, v in shared.items()}
        for t, b in self.bit.items():
            self.users[t] = b
        self.setup = doc.get("setup", {})

        def group(pairs):
            g = defaultdict(list)
            for k, v in pairs:
                g[k].append(v)
            return defaultdict(lambda: ZERO, {k: Bits.of(v) for k, v in g.items()})

        self.byfile = group((i["f"], n) for n, i in enumerate(self.info))
        acc = {"code": defaultdict(list), "reads": defaultdict(list), "lists": defaultdict(list)}
        wide = {"code": defaultdict(list), "reads": defaultdict(list), "lists": defaultdict(list)}
        spawn, opaque, after = [], defaultdict(list), defaultdict(list)
        self.glob = set()
        for k, c in ctx.items():
            u = users.get(k)
            if not u:
                self.glob.update(T[i] for i in c.get("code", ()))
                continue
            one = u[0] if type(u) is list else None
            for f in acc:
                ids = c.get(f)
                if ids:
                    if one is not None:
                        a = acc[f]
                        for i in ids:
                            a[i].append(one)
                    else:
                        for i in ids:
                            wide[f][i].append(self.users[k])
            if c.get("spawn") or c.get("opaque") or c.get("after"):
                b = self.users[k]
                if c.get("spawn"):
                    spawn.append(b)
                for o in c.get("opaque", ()):
                    opaque[o].append(b)
                for x in c.get("after", ()):
                    after[x].append(b)

        def build(f):
            out = defaultdict(lambda: ZERO)
            for i in acc[f].keys() | wide[f].keys():
                out[T[i]] = union([Bits.of(acc[f].get(i, ()))] + wide[f].get(i, []))
            return out
        self.use, self.reads, self.lists = build("code"), build("reads"), build("lists")
        reads = defaultdict(lambda: ZERO)
        for k, v in self.reads.items():
            reads[normpath(k)] |= v
        self.reads = reads
        lists = defaultdict(lambda: ZERO)
        for k, v in self.lists.items():
            lists[normpath(k)] |= v
        self.lists = lists
        for k in [k for k in self.use if "::" not in k]:
            self.lists[k[2:]] = self.lists[k[2:]] | self.use.pop(k)
        self.spawn = union(spawn)
        self.opaque = {k: union(v) for k, v in opaque.items()}
        self.after = {k: union(v) for k, v in after.items()}  # producer ctx -> consumers
        g = doc["global"]
        self.glob.update(T[i] for i in g.get("code", ()))
        self.glob_reads = {normpath(T[i]) for i in g.get("reads", ())}
        self.imp = defaultdict(list)  # code id -> [(module, line)]
        self.imp_at = defaultdict(set)  # (module, line) -> ids
        for m, ls in doc["imports"].items():
            for l, ids in ls.items():
                for i in ids:
                    cid = T[i]
                    if cid[:2] in ("r:", "d:"):
                        cid = cid[:2] + normpath(cid[2:])
                    self.imp[cid].append((m, int(l)))
                    self.imp_at[(m, int(l))].add(cid)
        self.imp_lines = {m: sorted(int(l) for l in ls) for m, ls in doc["imports"].items()}
        self.loaded = set(doc["loaded"])
        self.edges = [tuple(e) for e in doc["edges"]]
        fu, cu = defaultdict(list), defaultdict(list)
        for cid, u in self.use.items():
            f, q = cid.split("::", 1)
            fu[f].append(u)
            parts = q.split(".")
            for n in range(1, len(parts)):
                cu[f + "::" + ".".join(parts[:n])].append(u)
        self.fileuse = defaultdict(lambda: ZERO, {k: union(v) for k, v in fu.items()})
        self.clsuse = defaultdict(lambda: ZERO, {k: union(v) for k, v in cu.items()})
        self.passed = Bits.of(n for n, i in enumerate(self.info) if i["o"] == "passed")
        self.failed = Bits.of(n for n, i in enumerate(self.info) if i["o"] == "failed")
        inst, unseen = [], []
        for n, (t, i) in enumerate(zip(self.tests, self.info)):
            parts = t.split("[", 1)[0].split("::")
            if len(parts) > 1:
                cid = i["f"] + "::" + ".".join(parts[1:])
                inst.append((cid, n))
                if i["o"] != "passed":
                    unseen.append((cid, n))
        self.inst = group(inst)
        self.unseen = group(unseen)  # test function -> instances that never ran their body

    def names(self, mask):
        return [self.tests[i] for i in sorted(mask or ())]

    def files(self, mask):
        if not mask:
            return set()
        return {self.info[i]["f"] for i in mask}


def modname(path):
    p = path[:-3] if path.endswith(".py") else path
    if p.endswith("/__init__"):
        p = p[:-9]
    return p.replace("/", ".")


class Index:
    def __init__(self, sources, rec, recorded=None):
        """sources: path -> bytes for every Python file in the project.
        recorded: the sources the recording was made on, when they differ."""
        self.rec = rec
        self.recorded = recorded or sources
        self.paths = set(sources)
        self.src = sources
        self.mods = {}
        # source roots: directories above top-level packages
        roots = {""}
        for p in self.paths:
            if p.endswith("/__init__.py"):
                d = p[:-12]
                while d and d + "/__init__.py" in self.paths:
                    d = os.path.dirname(d)
                roots.add(d + "/" if d else "")
                # Namespace packages such as src/poetry have no __init__.py, so the
                # import root is the parent directory.
                if d and d + "/__init__.py" not in self.paths:
                    parent = os.path.dirname(d)
                    roots.add(parent + "/" if parent else "")
        self.roots = sorted(roots, key=len)
        self.bymod = {}
        for r in self.roots:
            for p in sorted(self.paths):
                if p.startswith(r):
                    self.bymod.setdefault(modname(p[len(r):]), p)
        live = set(rec.loaded) | set(rec.fileuse) | set(rec.byfile)
        for p in sorted(live):
            if p in sources:
                self.mods[p] = parse(p, sources[p])
        self.fresh = set()
        self.unrecorded = set()  # test files added since the recording
        if recorded is not None and recorded is not sources:
            for p in sources.keys() - recorded.keys():
                self._note(p)
            # modules added since the recording: follow them statically
            new = {p for p in sources if p not in recorded and p not in self.mods}
            if new:
                wanted = set()
                for p, m in self.mods.items():
                    for n in m.mods | m.lazy:
                        q = self.find(n, p)
                        if q in new:
                            wanted.add(q)
                while wanted:
                    q = wanted.pop()
                    if q in self.mods:
                        continue
                    self.mods[q] = m = parse(q, sources[q])
                    self.fresh.add(q)
                    for n in m.mods | m.lazy:
                        x = self.find(n, q)
                        if x in new and x not in self.mods:
                            wanted.add(x)
        self._build()

    def _note(self, p):
        b = os.path.basename(p)
        src = self.src.get(p)
        if src is not None and p not in self.recorded and p not in self.rec.byfile and b"def test" in src and (
                b.startswith("test") or b.endswith("_test.py")):
            self.unrecorded.add(p)
        else:
            self.unrecorded.discard(p)

    def site(self, mod, line):
        """The element whose top-level code ran at mod:line during recording."""
        src = self.recorded.get(mod)
        if src is None:
            return None
        m = parse(mod, src)
        c = m.__dict__.setdefault("_sites", {})
        if line not in c:
            c[line] = m.site(line)
        return c[line]

    def mod(self, p):
        m = self.mods.get(p)
        if m is None and p in self.src:
            m = self.mods[p] = parse(p, self.src[p])
        return m

    def find(self, name, near=None):
        if name.startswith("/"):
            name = name[1:].strip(".")
            return self.bymod.get(name) if "" in self.roots else None
        p = self.bymod.get(name)
        if p is None and near:
            d = os.path.dirname(near)
            while d:
                p = self.bymod.get(d.replace("/", ".") + "." + name)
                if p:
                    return p
                d = os.path.dirname(d)
        return p

    def resolve(self, p, name, depth=0):
        """What bare `name` in module p refers to: ('mod', path) | ('sym', path, name) | ('ext', dotted)."""
        m = self.mods.get(p)
        if m is None or depth > 12:
            return None
        if name in m.funcs or name in m.classes or name in self.defs.get(p, ()):
            return ("sym", p, name)
        t = m.imports.get(name)
        if t is not None:
            return self.follow(p, t, depth)
        for s in m.stars:
            q = self.find(s, p)
            if q and q != p:
                r = self.resolve(q, name, depth + 1)
                if r:
                    return r
        return None

    def follow(self, p, t, depth=0):
        mod, attr = t
        q = self.find(mod, p)
        if attr is None:
            return ("mod", q) if q else ("ext", mod)
        if q:
            r = self.resolve(q, attr, depth + 1)
            if r:
                return r
        sub = self.find(mod + "." + attr, p)
        if sub:
            return ("mod", sub)
        if q:
            return ("sym", q, attr)
        return ("ext", mod + "." + attr)

    def chain(self, p, dotted):
        """Resolve a dotted path to (target, remaining attrs)."""
        parts = dotted.split(".")
        r = self.resolve(p, parts[0])
        i = 1
        while r and r[0] == "mod" and i < len(parts):
            nxt = self.resolve(r[1], parts[i])
            if nxt is None:
                sub = self.find("/" + modname(r[1]) + "." + parts[i])
                nxt = ("mod", sub) if sub else ("sym", r[1], parts[i])
            r = nxt
            i += 1
        return r, parts[i:]

    TABLES = ("refs", "attr", "selfref", "strs", "subs", "exporters", "starred", "params", "dyn", "feed", "dstrs")

    def _build(self):
        self.defs = defaultdict(set)
        self.deps = defaultdict(set)
        self.rdeps = defaultdict(set)
        self.bases = {}
        self._log = defaultdict(list)
        self._edges = defaultdict(set)
        for a, b in self.rec.edges:
            self._edges[a].add(b)
        for t in self.TABLES:
            setattr(self, t, defaultdict(set))
        for p, m in self.mods.items():
            self._defs(p, m)
        for p, m in self.mods.items():
            self._add(p, m)

    def _defs(self, p, m):
        self.defs[p] = set()
        for st in m.stmts.values():
            if not st.scope and st.kind == "var":
                self.defs[p] |= st.binds

    def _put(self, table, k, v):
        getattr(self, table)[k].add(v)
        self._cur.append((table, k, v))

    def _add(self, p, m):
        self._cur = self._log[p] = []
        for n in m.mods | m.lazy:
            q = self.find(n, p)
            if q and q != p:
                self.deps[p].add(q)
        d = os.path.dirname(p)
        while d:
            init = d + "/__init__.py"
            if init in self.mods and init != p:
                self.deps[p].add(init)
            d = os.path.dirname(d)
        self.deps[p] |= {b for b in self._edges.get(p, ()) if b in self.mods}
        for b in self.deps[p]:
            self.rdeps[b].add(p)
        for loc, t in m.imports.items():
            if t[1] is not None:
                q = self.find(t[0], p)
                if q:
                    self._put("exporters", (q, t[1]), (p, loc))
        for s in m.stars:
            q = self.find(s, p)
            if q:
                self._put("starred", q, p)
        for q, f in m.funcs.items():
            self._index(("f", p, q), f.refs, f.cls)
            self._index(("h", p, q), f.hrefs, "")
            for a in f.params:
                self._put("params", a, (p, q))
            if f.refs.dyn:
                self._put("dyn", p, ("f", p, q))
            for n in f.refs.fills:
                self._put("feed", n, (p, q))
        for q, c in m.classes.items():
            self._index(("c", p, q), c.refs, "")
            bs = []
            for b in c.bases:
                r, rest = self.chain(p, b)
                if r and r[0] == "sym":
                    k = (r[1], ".".join([r[2]] + rest))
                    bs.append(k)
                    self._put("subs", k, (p, q))
                else:
                    bs.append(("ext", b))
            self.bases[(p, q)] = bs
        for k, st in m.stmts.items():
            if st.kind != "import":
                self._index(("s", p, k), st.refs, "")

    def _index(self, who, R, cls):
        p = who[1]
        scope = self.mods[p].stmts[who[2]].scope if who[0] == "s" else ""
        for n in R.names:
            if scope and n in self.mods[p].classes[scope].members and n not in self.mods[p].stmts[who[2]].binds:
                self._put("refs", (p, scope + "." + n), who)
                continue
            self._put("refs", (p, n), who)
        if who[0] == "f":
            f = self.mods[p].funcs.get(who[2])
            for n, t in (f.locs.items() if f is not None else ()):
                r = self.follow(p, t)
                if r and r[0] == "sym":
                    self._put("refs", (r[1], r[2]), who)
                elif r and r[0] == "mod":
                    self._put("refs", (r[1], "*"), who)
        resolved, loose = set(), set()
        for d in R.paths:
            parts = d.split(".")
            t = self.mods[p].imports.get(parts[0])
            r, rest = self.chain(p, d) if t is not None else (None, parts)
            if r is None:
                if parts[0] in self.mods[p].classes:
                    self._put("refs", (p, parts[0] + "." + parts[1]), who)
                    loose.update(parts[2:])
                    resolved.add(parts[1])
                else:
                    loose.update(parts[1:])
                continue
            if r[0] == "ext":
                resolved.update(parts[1:])
                continue
            loose.update(rest)
            k = len(parts) - len(rest)
            resolved.update(parts[1:k])
            if r[0] == "sym":
                self._put("refs", (r[1], r[2]), who)
                if rest:
                    self._put("refs", (r[1], r[2] + "." + rest[0]), who)
            else:
                self._put("refs", (r[1], "*"), who)
        for a in R.attrs:
            if a not in resolved or a in loose:
                self._put("attr", a, who)
        if R.dyn and who[0] == "s":
            self._put("dyn", p, who)
        for a in R.selfs:
            self._put("selfref", (p, cls, a), who)
        for s in R.strs:
            self._put("strs", s, who)
            if "." in s and "/" not in s and " " not in s:
                self._put("dstrs", s.replace(":", ".").rsplit(".", 1)[-1], (s, who))

    def _drop(self, p):
        for table, k, v in self._log.pop(p, ()):
            getattr(self, table)[k].discard(v)
        for b in self.deps.pop(p, ()):
            self.rdeps[b].discard(p)
        for q in self.mods[p].classes:
            self.bases.pop((p, q), None)

    def update(self, changes):
        """Bring the index up to date after files changed. Only those files are analyzed again.
        changes: {path: new bytes or None}."""
        changes = {p: b for p, b in changes.items() if p.endswith(".py") and self.src.get(p) != b}
        if not changes:
            return
        if self.src is self.recorded:
            self.src = dict(self.src)
        redo = set()
        for p, b in changes.items():
            if p in self.mods:
                self._drop(p)
                del self.mods[p]
                self.defs.pop(p, None)
                redo.add(p)
            if b is None:
                self.src.pop(p, None)
                self.paths.discard(p)
                continue
            if p not in self.src:
                self.paths.add(p)
                for r in self.roots:
                    if p.startswith(r):
                        self.bymod.setdefault(modname(p[len(r):]), p)
                if p not in self.recorded:
                    self.fresh.add(p)
                redo.add(p)
            self.src[p] = b
        for p in changes:
            self._note(p)
        redo = {p for p in redo if p in self.src}
        for p in redo:
            self.mods[p] = parse(p, self.src[p])
            self._defs(p, self.mods[p])
        for p in redo:
            self._add(p, self.mods[p])
        for k in ("_reach", "_ext", "_bases", "_sib"):
            self.__dict__.pop(k, None)

    def ancestors(self, k):
        out, todo = [], [k]
        while todo:
            for b in self.bases.get(todo.pop(), ()):
                if b[0] != "ext" and b not in out:
                    out.append(b)
                    todo.append(b)
        return out

    def descendants(self, k):
        out, todo = [], [k]
        while todo:
            for b in self.subs.get(todo.pop(), ()):
                if b not in out:
                    out.append(b)
                    todo.append(b)
        return out

    def importers(self, p):
        seen, todo = {p}, [p]
        while todo:
            for q in self.rdeps.get(todo.pop(), ()):
                if q not in seen:
                    seen.add(q)
                    todo.append(q)
        return seen
