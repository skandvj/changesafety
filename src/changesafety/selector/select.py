"""Decide which recorded tests a set of changed files can affect."""
import os
from collections import deque

from . import config
from .bits import ZERO
from .index import parse

# Decorators that only wrap the decorated object and have no effect elsewhere.
PLAIN = {"property", "staticmethod", "classmethod", "abstractmethod", "cached_property", "wraps", "lru_cache",
         "cache", "contextmanager", "asynccontextmanager", "overload", "override", "final", "dataclass",
         "total_ordering", "setter", "getter", "deleter", "fixture", "parametrize", "skipif", "skip", "xfail",
         "usefixtures", "filterwarnings", "unique", "no_type_check", "runtime_checkable",
         "singledispatchmethod", "define", "frozen", "s", "attrs", "attr", "dataclass_transform", "deprecated",
         "async_fixture", "no_type_check_decorator", "memoize", "memoized_property",
         "lazy_property", "reify", "cached", "flaky", "given", "settings", "example", "abstractproperty",
         "hybrid_property", "computed_field", "field_validator", "model_validator", "validator", "root_validator",
         "field_serializer", "model_serializer", "classproperty", "singledispatch"}
# Decorators that turn class attributes into generated behaviour.
SHAPING = ("dataclass", "define", "frozen", "attrs", "attr.s", "mutable", "dataclass_transform")
PLAIN_BASES = {"object", "Generic", "ABC", "Protocol", "abc.ABC", "typing.Generic", "typing.Protocol",
               "typing_extensions.Protocol", "Exception", "ValueError", "TypeError", "RuntimeError", "KeyError",
               "LookupError", "OSError", "Warning", "UserWarning", "DeprecationWarning", "dict", "list", "str",
               "int", "tuple", "set", "BaseException", "AttributeError", "NotImplementedError", "IOError",
               "collections.abc.Mapping", "Mapping", "MutableMapping", "collections.UserDict", "UserDict"}
# pytest hooks that only shape collection or reporting; code they run is recorded per test.
LOCAL_HOOKS = {"pytest_collect_file", "pytest_ignore_collect", "pytest_pycollect_makemodule",
               "pytest_make_parametrize_id", "pytest_report_header", "pytest_terminal_summary",
               "pytest_report_teststatus", "pytest_unconfigure", "pytest_sessionfinish"}
DEFAULTS = dict(effect="module", cache=True, after="hop", attrs=True, strs=True, newfunc=True,
                deco_users=True, spawn=True, common=25, fields=True, unseen=True, weak=True, data=True,
                opaque=True, dyn=True, ann="live", narrow=True, smoke=True)


def plain(d):
    last = d.rsplit(".", 1)[-1]
    return last in PLAIN or ".mark." in d or d.startswith("mark.")


def is_conf(p):
    return os.path.basename(p) == "conftest.py"


def is_fixture(f):
    return any(d.endswith("fixture") for d in f.decos)


SPECIAL = {"__slots__", "__all__", "__getattr__", "__getattribute__", "__dict__", "__match_args__", "__table__",
           "__tablename__", "__table_args__", "__abstract__", "__abstractmethods__", "__fields__", "__pydantic_config__",
           "__dataclass_fields__", "__signature__", "__class__", "__bases__", "__init__", "__new__", "__call__",
           "__attrs_post_init__", "__post_init__"}


CTORS = ("__init__", "__new__", "__post_init__", "__attrs_post_init__")


def looks_like_test(p, m):
    b = os.path.basename(p)
    return (b.startswith("test") or b.endswith("_test.py")) and any(f.name.startswith("test") for f in m.funcs.values())


def dunder(n):
    return n.startswith("__") and n.endswith("__")


class Selection:
    def __init__(self, ix, opt=None, changes=None):
        self.ix, self.rec = ix, ix.rec
        self.o = {**DEFAULTS, **(opt or {})}
        self.changes = changes or {}
        self.mask = ZERO
        self.why = {}
        self.seen = set()
        self.todo = deque()
        self.full = None
        self.cause = ""
        self.cur = None
        self.parent = {}
        self.newmods = {}
        self.fresh = {p for p in ix.unrecorded if self.changes.get(p, (0, 0))[1] is not None}  # no recording yet
        self.whole = set()  # recorded files that gained tests
        self.loads = []  # modules whose import-time code changed

    # ---- output
    def add(self, m, why):
        if not m:
            return
        m &= ~self.mask
        if m:
            k = f"{self.cause} -> {why}"
            self.mask |= m
            self.why[k] = self.why.get(k, 0) | m

    def everything(self, why):
        self.full = self.full or why
        self.add(self.rec.all, why)

    def push(self, *k):
        if k not in self.seen:
            self.seen.add(k)
            self.parent[k] = self.cur
            self.todo.append(k)

    def run(self):
        while self.todo:
            k = self.cur = self.todo.popleft()
            getattr(self, "on_" + k[0])(*k[1:])
        self.cur = None

    def path(self, k):
        out = []
        while k is not None:
            out.append(":".join(map(str, k[:3])))
            k = self.parent.get(k)
        return out[::-1]

    # ---- helpers
    def scope_users(self, p):
        """Tests under a conftest, or tests in a test file."""
        if is_conf(p):
            d = os.path.dirname(p)
            if not d:
                return self.rec.all
            m = 0
            for f, b in self.rec.byfile.items():
                if f.startswith(d + "/"):
                    m |= b
            return m
        return self.rec.byfile.get(p, 0)

    def mod_users(self, p):
        """Tests that touch module p in any recorded way."""
        return self.rec.fileuse.get(p, 0) | self.scope_users(p)

    def reach_users(self, p):
        c = self.ix.__dict__.setdefault("_reach", {})
        if p not in c:
            m = 0
            for q in self.ix.importers(p):
                m |= self.scope_users(q) | self.rec.fileuse.get(q, 0)
            c[p] = m
        return c[p]

    def cls_users(self, p, q):
        m = self.rec.clsuse.get(f"{p}::{q}", 0)
        for a, b in self.ix.descendants((p, q)):
            m |= self.rec.clsuse.get(f"{a}::{b}", 0)
        return m

    def func(self, p, q):
        m = self.ix.mods.get(p)
        return m.funcs.get(q) if m else None

    def new(self, p):
        if p not in self.newmods:
            ch = self.changes.get(p)
            self.newmods[p] = (parse(p, ch[1]) if ch[1] is not None else None) if ch else self.ix.mod(p)
        return self.newmods[p]

    def opaque(self, p, q):
        """True when something outside our view reads this class's attributes."""
        for k in [(p, q)] + self.ix.ancestors((p, q)):
            m = self.ix.mods.get(k[0])
            d = m.classes.get(k[1]) if m else None
            if d is None:
                return True
            if d.meta or "__init_subclass__" in d.members:
                return True
            if any(not plain(x) or x.endswith(SHAPING) for x in d.decos):
                return True
            if any(b[0] == "ext" and b[1] not in PLAIN_BASES for b in self.ix.bases.get(k, ())):
                return True
        return False

    # ---- propagation
    def on_f(self, p, q):
        """The behaviour of function q in p may differ."""
        cid = f"{p}::{q}"
        f = self.func(p, q)
        self.add(self.rec.use.get(cid, 0), f"ran {cid}")
        if cid in self.rec.glob:
            self.outside(p, q, f)
        for mod, line in self.rec.imp.get(cid, ()):
            self.push("at", mod, line)
        if self.o["unseen"]:
            v = self.rec.unseen.get(cid, 0)
            if v:
                self.add(v, f"{cid} did not finish")
            if f is not None and is_fixture(f):
                self.fixture_users(p, f, unseen_only=True)
        if f is not None and is_fixture(f):
            self.fixture_users(p, f)
        if f is None:
            return
        if any(not plain(d) for d in f.decos) and self.o["deco_users"]:
            self.registry(p, f.decos)
        if f.cls and f.name in CTORS:
            self.push("n", p, f.cls)
        aliases = self.cache_aliases(p, f)
        if (self.o["cache"] and (f.cached or self.memo(p, f) or aliases)) or p in self.ix.fresh:
            self.callers(p, f)
            for a, name in aliases:
                self.push("n", a, name)
        elif self.o["cache"] and self.rec.use.get(cid):
            for a, g in self.feeders(p, f):
                self.push("f", a, g)
            self.cache_parents(p, f)
        self.deco_targets(p, f)

    def cache_aliases(self, p, f):
        """Module-level names bound to a cached wrapper of this function."""
        tab = self.ix.__dict__.setdefault("_calias", {})
        key = (p, f.q)
        if key in tab:
            return tab[key]
        out = []
        words = ("cache", "memo", "lru")
        for a, m in self.ix.mods.items():
            for st in m.stmts.values():
                if st.scope or not st.binds:
                    continue
                blob = " ".join(st.refs.paths | st.refs.names).lower()
                if not any(w in blob for w in words):
                    continue
                hit = False
                for d in st.refs.paths:
                    r, rest = self.ix.chain(a, d)
                    if r and r[0] == "sym" and r[1] == p:
                        q = r[2] + ("." + ".".join(rest) if rest else "")
                        if q in (f.q, f.name) or r[2] in (f.q, f.name):
                            hit = True
                for n in st.refs.names:
                    r = self.ix.resolve(a, n)
                    if r and r[0] == "sym" and r[1] == p and r[2] in (f.q, f.name):
                        hit = True
                if hit:
                    for b in st.binds:
                        out.append((a, b))
        tab[key] = out
        return out

    def deco_targets(self, p, f):
        """Functions decorated with this function change when the decorator body changes."""
        names = {f.name, f.q, f.q.rsplit(".", 1)[-1]}
        for a, m in self.ix.mods.items():
            for g in m.funcs.values():
                for d in g.decos:
                    last = d.rsplit(".", 1)[-1]
                    if last not in names and d not in names:
                        continue
                    r, _ = self.ix.chain(a, d)
                    if r and r[0] == "sym" and (r[1] != p or r[2] not in (f.q, f.name)):
                        continue
                    self.push("f", a, g.q)

    def feeders(self, p, f):
        """Functions that store this function's result in state shared between tests."""
        ix = self.ix
        out = []
        for a, g in ix.feed.get("." + f.name if f.cls else f.name, ()):
            h = ix.mods[a].funcs[g]
            if (a, g) == (p, f.q) or not self.memo(a, h):
                continue
            if f.cls or ix.resolve(a, f.name) == ("sym", p, f.name):
                out.append((a, g))
        if f.cls:
            return out
        for a, g in ix.feed.get("." + f.name, ()):
            if ("f", a, g) in ix.refs.get((p, f.name), ()) and self.memo(a, ix.mods[a].funcs[g]):
                out.append((a, g))
        return out

    def on_g(self, p, q, limit):
        """Function q may differ, but only for the tests in `limit`."""
        cid = f"{p}::{q}"
        f = self.func(p, q)
        if ("f", p, q) in self.seen:
            return
        if cid in self.rec.imp or cid in self.rec.glob or (f is not None and (f.cached or self.memo(p, f))):
            self.push("f", p, q)
            return
        self.add(self.rec.use.get(cid, 0) & limit, f"ran {cid} with changed class")

    def memo(self, p, f):
        if f.refs.glob:
            return True
        if self.cache_aliases(p, f):
            return True
        m = self.ix.mods[p]
        defs = self.ix.defs.get(p, ())
        for r in f.refs.mut:
            if r in defs and r != "self":
                return True
        if f.cls:
            written = {r[5:] for r in f.refs.mut if r.startswith("self.")}
            if written & set(f.refs.selfs):
                return True  # reads and writes the same instance attribute, a common cache
            if "self" in f.refs.mut:
                c = m.classes.get(f.cls)
                # writes into a container held on the class
                return bool(c and any(n in c.members and f"{f.cls}.{n}" in m.stmts for n in f.refs.selfs))
        return False

    def static_callers(self, p, f):
        """Functions that mention this function by name."""
        out = []
        keys = [(p, f.q), (p, f.name)] if f.cls else [(p, f.name)]
        seen = set()
        for k in keys:
            for who in self.ix.refs.get(k, ()):
                if who[0] == "f" and who not in seen:
                    seen.add(who)
                    out.append((who[1], who[2]))
        if f.cls:
            users = self.ix.attr.get(f.name, ())
            if len(users) <= self.o["common"]:
                for who in users:
                    if who[0] == "f" and who not in seen:
                        seen.add(who)
                        out.append((who[1], who[2]))
            for a, b in [(p, f.cls)] + self.ix.descendants((p, f.cls)):
                for who in self.ix.selfref.get((a, b, f.name), ()):
                    if who[0] == "f" and who not in seen:
                        seen.add(who)
                        out.append((who[1], who[2]))
        return out

    def cache_parents(self, p, f):
        """If this function's result can be stored by a cached caller, follow that cache."""
        seen, todo = {(p, f.q)}, [(p, f, 0)]
        while todo:
            a, g, depth = todo.pop()
            if depth >= 8 or len(seen) > 60:
                continue
            for b, name in self.static_callers(a, g):
                if (b, name) in seen:
                    continue
                seen.add((b, name))
                h = self.func(b, name)
                if h is None:
                    continue
                if h.cached or self.memo(b, h):
                    self.push("f", b, name)
                else:
                    todo.append((b, h, depth + 1))

    def callers(self, p, f):
        if f.cls:
            self.member_refs(p, f.cls, f.name)
        else:
            self.push("n", p, f.name)
            # A name imported only inside a function never becomes a module-level export.
            for who in self.ix.refs.get((p, f.name), ()):
                if who[0] == "f" and who[1] != p:
                    self.push(*who)

    def outside(self, p, q, f):
        """Code that ran outside any test, such as pytest hooks."""
        if f is not None and f.name in LOCAL_HOOKS:
            return
        if f is not None and not f.name.startswith("pytest_") and not f.cls:
            hooks = self.hooks_calling(p, f.name)
            if hooks and hooks <= LOCAL_HOOKS:
                return
        m = self.scope_users(p) if is_conf(p) else 0
        if not m:
            m = self.reach_users(p) or self.rec.all
        self.add(m, f"{p}::{q} ran outside tests")

    def hooks_calling(self, p, name):
        out, seen, todo = set(), set(), [(p, name)]
        while todo:
            k = todo.pop()
            if k in seen:
                continue
            seen.add(k)
            for who in self.ix.refs.get(k, ()):
                if who[0] != "f":
                    return set()
                if who[2].startswith("pytest_"):
                    out.add(who[2])
                else:
                    todo.append((who[1], who[2]))
        return out

    def cached_reads(self, p):
        """Later tests may reuse a file that only the first reader opened."""
        readers = self.rec.reads.get(p, 0)
        if not readers:
            return
        d = os.path.dirname(p)
        pkg = set()
        while d:
            mods = [f for f in self.rec.fileuse if f.startswith(d + "/") and f.endswith(".py")]
            if mods:
                pkg.update(mods)
                break
            d = os.path.dirname(d)
        ran = set()
        for cid, u in self.rec.use.items():
            if not (u & readers) or "::" not in cid:
                continue
            f = cid.split("::", 1)[0]
            if f in self.rec.byfile:
                continue
            if pkg and f not in pkg:
                continue
            if len(self.rec.names(u)) > self.o["common"] and not pkg:
                continue
            ran.add(cid)
        extra = 0
        for cid in ran:
            extra |= self.rec.use.get(cid, 0)
        if extra:
            self.add(extra, f"reused cached read of {p}")

    def inspected(self, p, q):
        """Signature and decorator changes show up in tests that inspect the public API."""
        f = self.func(p, q)
        names = {q, q.rsplit(".", 1)[-1]}
        if f is not None:
            names.add(f.name)
        for t, b in self.rec.byfile.items():
            src = self.ix.src.get(t) or self.ix.recorded.get(t) or b""
            if b"inspect.signature" in src or b"__all__" in src:
                self.add(b, f"inspects API after {p}::{q}")
            elif any(n.encode() in src for n in names if len(n) > 3):
                self.add(b, f"names {q}")

    def mention_users(self, p):
        """Tests whose files name this module, including dynamic imports."""
        if not p.endswith(".py") or p in self.rec.byfile:
            return 0
        names = {m for m, q in self.ix.bymod.items() if q == p}
        names.add(p)
        dotted = p[:-3].replace("/", ".")
        names.add(dotted)
        pkg = os.path.dirname(p).replace("/", ".")
        stem = os.path.basename(p)[:-3]
        quoted = (b'"' + stem.encode() + b'"', b"'" + stem.encode() + b"'")
        m = 0
        for f, b in self.rec.byfile.items():
            src = self.ix.src.get(f) or self.ix.recorded.get(f) or b""
            if any(n.encode() in src for n in names if n and ("/" in n or "." in n)):
                m |= b
            elif pkg and len(stem) >= 6 and pkg.encode() in src and any(q in src for q in quoted):
                m |= b
        return m

    def on_at(self, mod, line):
        """Code run by the top-level statement at mod:line changed."""
        if mod in self.rec.byfile:
            self.add(self.rec.byfile[mod], f"ran while loading {mod}")
            return
        self.add(self.mention_users(mod), f"names {mod}")
        m = self.ix.mod(mod)
        if m is None:
            return
        site = self.ix.site(mod, line)
        if site is None:
            self.effect(mod, None)
        elif site[0] == "s" and site[1] not in m.stmts:
            self.stmt(mod, parse(mod, self.ix.recorded[mod]).stmts[site[1]])
        else:
            self.push(site[0], mod, site[1])

    def on_h(self, p, q):
        """A decorator or default of function q changed."""
        self.push("f", p, q)
        f = self.func(p, q)
        if f is None:
            return
        if not self.rec.use.get(f"{p}::{q}") and p in self.rec.byfile:
            self.add(self.rec.inst.get(f"{p}::{q}") or self.rec.byfile[p], f"header of {q}")
        if any(not plain(d) for d in f.decos) and self.o["deco_users"]:
            self.registry(p, f.decos)

    def registry(self, p, decos):
        """A registering decorator may publish the object to whoever reads the registry."""
        for d in decos:
            if plain(d):
                continue
            r, rest = self.ix.chain(p, d)
            if not r or r[0] != "sym":
                continue
            g = self.func(r[1], r[2])
            if g is None:
                self.push("n", r[1], r[2])  # an object such as app.route or registry.add
                continue
            registrar = ("f", r[1], r[2])
            for n in g.refs.glob | g.refs.mut:
                t = self.ix.resolve(r[1], n)
                if t and t[0] == "sym":
                    for who in self.ix.refs.get((t[1], t[2]), ()):
                        if who != registrar:
                            self.weak(who)
            for n in g.refs.names:
                t = self.ix.resolve(r[1], n)
                if t and t[0] == "sym" and t[2] in self.ix.defs.get(t[1], ()) and not n.isupper():
                    self.push("n", t[1], t[2])

    def on_s(self, p, k):
        st = self.ix.mods[p].stmts.get(k)
        if st is not None:
            self.stmt(p, st)

    def on_w(self, p, k):
        """A table that stores a changed class: only its direct readers can notice."""
        st = self.ix.mods[p].stmts.get(k)
        if st is None:
            return
        for b in st.binds:
            if st.scope:
                self.push("wm", p, st.scope, b)
            else:
                self.push("wn", p, b)

    def on_wn(self, p, name):
        for who in self.ix.refs.get((p, name), ()):
            self.weak(who)
        for q, loc in self.ix.exporters.get((p, name), ()):
            self.push("wn", q, loc)

    def on_wm(self, p, q, name):
        self.member_refs(p, q, name, weak=True)

    def weak(self, who):
        if who[0] == "f":
            cid = f"{who[1]}::{who[2]}"
            self.add(self.rec.use.get(cid, 0), f"reads table in {cid}")
        elif who[0] == "s":
            self.push("w", who[1], who[2])
        elif who[0] == "h":
            self.push("f", who[1], who[2])

    def stmt(self, p, st):
        if st.kind == "star":
            self.effect(p, st, wide=True)
            return
        if st.kind == "guard":
            m = self.ix.mods[p]
            for o in m.stmts.values():
                if o is not st and o.kind != "guard" and st.lines[0] <= o.lines[0] <= st.lines[1]:
                    self.push("s", p, o.key)
            for q, f in m.funcs.items():
                if st.lines[0] <= f.lines[0] <= st.lines[1]:
                    self.push("f", p, q)
            return
        for b in st.binds:
            if st.scope:
                self.push("m", p, st.scope, b)
            else:
                self.push("n", p, b)
        if st.effect:
            if st.scope:
                self.push("c", p, st.scope)
            else:
                self.effect(p, st)

    def effect(self, p, st, wide=False):
        """A top-level statement with side effects changed."""
        if ("e", p, st and st.key) in self.seen:
            return
        self.seen.add(("e", p, st and st.key))
        own = self.scope_users(p)
        if own:
            self.add(own, f"side effect in {p}")
            for q in self.ix.rdeps.get(p, ()):
                self.add(self.scope_users(q), f"imports {p}")
            return
        # Import-time registration stays in the process. Later tests can see it
        # even when they did not run the module again.
        if p in self.rec.loaded:
            self.everything(f"import-time side effect in {p}")
            return
        hit = False
        if st is not None and not wide:
            for n in st.refs.names:
                r = self.ix.resolve(p, n)
                if r and r[0] == "sym" and n not in st.binds:
                    self.push("n", r[1], r[2])
                    hit = True
            for d in st.refs.paths:
                r, _ = self.ix.chain(p, d)
                if r and r[0] == "sym":
                    self.push("n", r[1], r[2])
                    hit = True
            # state mutated inside the functions this statement called
            for l in self.rec.imp_lines.get(p, ()):
                if self.ix.site(p, l) == ("s", st.key):
                    for cid in self.rec.imp_at[(p, l)]:
                        if "::" not in cid:
                            continue
                        a, q = cid.split("::", 1)
                        g = self.func(a, q)
                        if g is None:
                            continue
                        for n in (g.refs.glob | g.refs.mut):
                            r = self.ix.resolve(a, n)
                            if r and r[0] == "sym":
                                self.push("n", r[1], r[2])
                                hit = True
                        if g.cls and "self" in g.refs.mut:
                            c = self.ix.mods[a].classes.get(g.cls)
                            for n in g.refs.selfs:
                                if c and n in c.members and f"{g.cls}.{n}" not in self.ix.mods[a].funcs:
                                    self.push("m", a, g.cls, n)
                                    hit = True
        if wide or not hit:
            mode = self.o["effect"]
            if mode == "reach" or wide:
                self.add(self.reach_users(p), f"side effect in {p}")
            elif mode == "module":
                self.add(self.mod_users(p) or self.reach_users(p), f"side effect in {p}")

    def on_n(self, p, name):
        """Module-level name in p now has a different value."""
        self.name(p, name, False)

    def on_k(self, p, name):
        """The class bound to name in p changed."""
        self.name(p, name, self.o["weak"])

    def name(self, p, name, weak):
        ix = self.ix
        if name == "__all__":
            return
        if name in ("pytest_plugins", "collect_ignore", "collect_ignore_glob", "pytestmark"):
            self.add(self.scope_users(p) or self.rec.all, f"{name} in {p}")
        if name in ("__getattr__", "__dir__"):
            self.add(self.mod_users(p), f"{name} in {p}")
        for who in ix.refs.get((p, name), ()):
            if weak and who[0] == "s" and ix.mods[who[1]].stmts[who[2]].stores:
                self.push("w", who[1], who[2])
            else:
                self.push(*who)
        for q, loc in ix.exporters.get((p, name), ()):
            self.push("k" if weak else "n", q, loc)
        for q in ix.starred.get(p, ()):
            self.push("k" if weak else "n", q, name)
        m = ix.mods.get(p)
        if m is not None and "__getattr__" in m.funcs:
            self.push("f", p, "__getattr__")
        if self.o["dyn"]:
            for who in ix.dyn.get(p, ()):
                self.push(*who)
        if self.o["strs"] and len(name) > 3:
            for who in ix.strs.get(name, ()):
                if (who[1] == p or p in ix.deps.get(who[1], ())) and self.reflective(who):
                    self.push(*who)
            for s, who in ix.dstrs.get(name, ()):
                head = s.replace(":", ".").rsplit(".", 1)[0]
                if ix.find(head) == p:
                    self.push(*who)

    def reflective(self, who):
        m = self.ix.mods[who[1]]
        if who[0] == "f":
            return m.funcs[who[2]].refs.refl
        if who[0] == "h":
            return True
        if who[0] == "s":
            return m.stmts[who[2]].refs.refl
        return False

    def on_c(self, p, q):
        """Class q as a whole changed."""
        m = self.ix.mods[p]
        c = m.classes.get(q)
        self.add(self.cls_users(p, q), f"used class {p}::{q}")
        for a, b in self.ix.subs.get((p, q), ()):
            self.push("c", a, b)
        for fq, f in m.funcs.items():
            if f.cls == q or f.cls.startswith(q + "."):
                cid = f"{p}::{fq}"
                if cid in self.rec.imp or cid in self.rec.glob or (self.o["cache"] and f.cached):
                    self.push("f", p, fq)
        if c is None:
            return
        if c.outer:
            self.push("m", p, c.outer, c.name)
        else:
            self.push("k", p, c.name)
        if any(not plain(d) for d in c.decos) and self.o["deco_users"]:
            self.registry(p, c.decos)

    def traced(self, p, q):
        """True when no instance of this class can be built without running one of its own methods."""
        own = [(p, q)] + self.ix.descendants((p, q))
        for a, b in own:
            m = self.ix.mods[a]
            if any(f"{b}.{c}" in m.funcs for c in CTORS):
                continue
            if (a, b) == (p, q) or not any(f"{y}.{c}" in self.ix.mods[x].funcs for x, y in self.ix.ancestors((a, b))
                                           if (x, y) in own for c in CTORS):
                return False
        return True

    def family_users(self, p, q):
        """Tests that used this class or any class it inherits from."""
        m = self.cls_users(p, q)
        for a, b in self.ix.ancestors((p, q)):
            m |= self.cls_users(a, b)
        return m

    def family(self, p, q):
        return [(p, q)] + self.ix.ancestors((p, q)) + self.ix.descendants((p, q))

    def member_refs(self, p, q, name, weak=False):
        ix = self.ix
        go = self.weak if weak else (lambda w: self.push(*w))
        limit = self.cls_users(p, q)
        narrow = limit if self.o["narrow"] and self.traced(p, q) else 0
        if not narrow and self.o["narrow"]:
            # instances can exist without running any method of this class
            limit = self.family_users(p, q)

        def part(w):
            if narrow and w[0] == "f" and not weak:
                self.push("g", w[1], w[2], narrow)
            else:
                go(w)
        own = [(p, q)] + ix.descendants((p, q))
        up = ix.ancestors((p, q))
        for a, b in own:
            for who in ix.selfref.get((a, b, name), ()):
                go(who)
            for who in ix.refs.get((a, f"{b}.{name}"), ()):
                go(who)
        # base classes and mixins read this attribute only on instances of this class
        side = set(up)
        for a, b in own[1:]:
            side.update(ix.ancestors((a, b)))
        for a, b in side - set(own):
            for who in ix.selfref.get((a, b, name), ()):
                part(who)
            for who in ix.refs.get((a, f"{b}.{name}"), ()):
                go(who)
        if self.o["attrs"]:
            users = ix.attr.get(name, ())
            many = len(users) > self.o["common"]
            for who in users:
                if many:
                    if who[0] == "f":
                        self.add(self.rec.use.get(f"{who[1]}::{who[2]}", 0) & limit, f"reads .{name}")
                else:
                    part(who)

    def on_m(self, p, q, name):
        """Class attribute q.name changed."""
        self.member_refs(p, q, name)
        if name in SPECIAL or (self.o["opaque"] and self.opaque(p, q)):
            self.push("c", p, q)
        if self.o["strs"]:
            for who in self.ix.strs.get(name, ()):
                if not self.reflective(who):
                    continue
                if who[1] == p:
                    self.push(*who)
                elif who[0] == "f":
                    self.add(self.rec.use.get(f"{who[1]}::{who[2]}", 0) & self.family_users(p, q), f"looks up {name!r}")

    # ---- diffing
    def change(self, p, old, new):
        self.cause = p
        r = self.rec
        self.add(r.reads.get(p, 0), "read file")
        self.cached_reads(p)
        for mod, line in r.imp.get("r:" + p, ()):
            self.push("at", mod, line)
        if p in r.glob_reads:
            self.everything("read outside tests")
        if old is None or new is None:
            d = os.path.dirname(p)
            self.add(r.lists.get(d, 0), "listed directory")
            for mod, line in r.imp.get("d:" + d, ()):
                self.push("at", mod, line)
        if p.endswith(".py"):
            self.diff(p, old, new)
        elif self.o["data"]:
            config.data(self, p, old, new)
            ext = os.path.splitext(p)[1].lower()
            if (not self.mask and not r.reads.get(p) and ("r:" + p) not in r.imp
                    and ext not in (".md", ".rst", ".txt")):
                for o, u in r.opaque.items():
                    self.add(u, f"unseen data file, spawns {o}")
        self.run()

    def diff(self, p, old, new):
        ix, r = self.ix, self.rec
        A = ix.mods.get(p) or (parse(p, old) if old is not None else None)
        B = parse(p, new) if new is not None else None
        if self.o["data"] and os.path.basename(p) == "setup.py":
            config.setup(self, p, old, new)
        if B is not None and p not in ix.recorded and p not in r.byfile and looks_like_test(p, B):
            self.fresh.add(p)
        live = p in r.loaded or p in r.fileuse or p in r.byfile or p in ix.fresh
        if not live:
            if A is None and B is not None:
                self.added_module(p, B)
            return
        if (A is not None and not A.ok) or (B is not None and not B.ok):
            self.add(self.reach_users(p) or r.all, "unparsable")
            return
        if B is None:
            self.deleted(p, A)
            return
        if A is None:
            self.added_module(p, B)
            return
        test = p in r.byfile
        if self.o["smoke"] and p in r.loaded and self.may_fail_import(A, B):
            self.loads.append(p)
        for q in sorted(A.funcs.keys() | B.funcs.keys()):
            a, b = A.funcs.get(q), B.funcs.get(q)
            if a and b:
                cid = f"{p}::{q}"
                if a.body != b.body or a.sig != b.sig or (a.ann != b.ann and (self.o["ann"] == "all" or (self.o["ann"] and not A.future))):
                    self.push("f", p, q)
                    if not r.use.get(cid) and cid not in r.imp:
                        self.unrun(p, a)
                    if test and a.sig != b.sig:
                        self.add(r.inst.get(cid, 0), f"signature of {q}")
                    if a.sig != b.sig or a.deco != b.deco:
                        self.inspected(p, q)
                if a.deco != b.deco:
                    self.push("h", p, q)
                    self.registry(p, b.decos)
                    if is_fixture(b) or is_fixture(a):
                        self.fixture_users(p, b if is_fixture(b) else a)
            elif a:
                self.push("f", p, q)
                self.removed(p, a, B)
            else:
                self.added(p, b, A, B)
        for q in sorted(A.classes.keys() | B.classes.keys()):
            a, b = A.classes.get(q), B.classes.get(q)
            if a and b:
                if a.head != b.head:
                    self.push("c", p, q)
                    self.registry(p, b.decos)
                    self.inspected(p, q)
                if a.fields != b.fields and self.o["fields"] and self.opaque(p, q):
                    self.push("c", p, q)
            elif a:
                self.push("c", p, q)
            else:
                self.added_class(p, b, B)
        for k in sorted(A.stmts.keys() | B.stmts.keys()):
            a, b = A.stmts.get(k), B.stmts.get(k)
            if a and b and a.hash == b.hash:
                continue
            st = a or b
            if st.scope and (st.scope not in A.classes or st.scope not in B.classes):
                continue
            if st.kind == "import":
                self.import_change(p, a, b, A, B)
                continue
            if st.kind == "guard":
                continue
            if a is None and not st.scope and not st.effect and not (st.binds & (ix.defs.get(p, set()) | A.imports.keys() | A.funcs.keys() | A.classes.keys())):
                # a brand new variable matters only to code that already names it
                for n in st.binds:
                    if n in ("pytest_plugins", "pytestmark", "collect_ignore", "collect_ignore_glob") or (p, n) in ix.exporters or (p, n) in ix.refs:
                        self.push("n", p, n)
                continue
            for s in (a, b):
                if s is not None:
                    self.stmt(p, s)

    def may_fail_import(self, A, B):
        """True when code that runs while the module loads changed."""
        for k in set(A.stmts) | set(B.stmts):
            a, b = A.stmts.get(k), B.stmts.get(k)
            if a is not None and b is not None and a.hash == b.hash:
                continue
            st = b or a
            if st.scope:
                return True
            if st.kind == "import":
                if b is not None and self.ix.find(b.imp[0], B.path) is None and b.imp[0].split(".")[0] in ("typing", "typing_extensions", "__future__"):
                    continue
                return True
            if st.refs.names or st.refs.paths or st.effect or st.kind != "var":
                return True
        for q, b in B.classes.items():
            a = A.classes.get(q)
            if (a is None and (b.bases or b.decos or b.meta)) or (a is not None and a.head != b.head):
                return True
        for q, b in B.funcs.items():
            a = A.funcs.get(q)
            if (a is None and b.decos) or (a is not None and a.deco != b.deco):
                return True
        return False

    def smoke(self, p):
        """A module that may fail to import can stop collection of every test that needs it."""
        self.add(self.mention_users(p), f"names {p}")
        seen, todo = {p}, deque([p])
        hit = 0
        while todo:
            q = todo.popleft()
            u = self.scope_users(q) or self.rec.fileuse.get(q, 0) or self.reach_users(q)
            if u:
                self.cause = p
                self.add(u, f"imports {p} and may fail to load")
                hit = 1
            for x in sorted(self.ix.rdeps.get(q, ())):
                if x not in seen:
                    seen.add(x)
                    todo.append(x)
        if not hit and not (self.mask & self.rec.all):
            self.everything(f"{p} may fail to load and no test recorded using it")

    def deleted(self, p, A):
        self.add(self.rec.fileuse.get(p, 0), "module deleted")
        for q in A.funcs:
            self.push("f", p, q)
        for q in A.classes:
            self.push("c", p, q)
        for n in self.ix.defs.get(p, ()):
            self.push("n", p, n)
        for who in self.ix.refs.get((p, "*"), ()):
            self.push(*who)
        # importers that still import the deleted module will fail to load
        for q in self.ix.rdeps.get(p, ()):
            B = self.new(q)
            if B is None or p[:-3] + "/__init__.py" in self.changes or p.replace("/__init__.py", ".py") in self.changes and p.endswith("/__init__.py"):
                continue
            if any(self.ix.find(n, q) == p for n in B.mods):
                self.add(self.reach_users(q), f"{q} still imports deleted module")

    def unrun(self, p, f):
        """A changed function that no test ran. It may be new since the recording."""
        src = self.ix.recorded.get(p)
        if src is not None and src is not self.ix.src.get(p) and f.q not in parse(p, src).funcs:
            if p in self.rec.byfile:
                b = self.rec.byfile[p]
                self.whole.add(p)
                self.add(b.first(), f"test added since recording {f.q}")
        self.callers(p, f)
        self.add(self.rec.fileuse.get(p, 0), f"unrun {f.q}")
        self.add(self.mention_users(p), f"names {p}")

    def fixture_users(self, p, f, unseen_only=False):
        if f.auto and not unseen_only:
            self.add(self.scope_users(p) or self.rec.all, f"autouse fixture {f.fname}")
            return
        # Session and module fixtures keep state in the process. Later tests can
        # fail even when they never requested the fixture.
        if not unseen_only and getattr(f, "fscope", "function") in ("session", "module", "package", "class"):
            self.add(self.scope_users(p) or self.rec.all, f"{f.fscope} fixture {f.fname}")
            return
        d = os.path.dirname(p) if is_conf(p) else None
        for a, q in self.ix.params.get(f.fname, ()):
            if (a, q) == (p, f.q):
                continue
            if d and not a.startswith(d + "/"):
                continue
            if d is None and p in self.rec.byfile and a != p and p not in self.ix.deps.get(a, ()):
                continue
            if unseen_only:
                cid = f"{a}::{q}"
                self.add(self.rec.unseen.get(cid, 0), f"{cid} did not finish")
                g = self.func(a, q)
                if g is not None and is_fixture(g) and ("u", a, q) not in self.seen:
                    self.seen.add(("u", a, q))
                    self.fixture_users(a, g, True)
            else:
                self.push("f", a, q)
        if not unseen_only:
            for who in self.ix.strs.get(f.fname, ()):
                self.push(*who)

    def removed(self, p, f, B):
        if any(not plain(d) for d in f.decos):
            self.registry(p, f.decos)
        if f.cls:
            if f.cls in B.classes:
                self.member_refs(p, f.cls, f.name)
                if dunder(f.name):
                    self.push("c", p, f.cls)
        elif f.name not in B.imports:
            self.push("n", p, f.name)

    def added(self, p, f, A, B):
        if p in self.rec.byfile and f.name.startswith("test"):
            self.add(self.rec.byfile[p].first(), f"new test {f.q}")
            self.whole.add(p)
        if is_fixture(f):
            self.fixture_users(p, f)
        if f.name.startswith("pytest_") and not f.cls and f.name not in LOCAL_HOOKS:
            self.add(self.scope_users(p) or self.rec.all, f"new hook {f.name}")
        if any(not plain(d) for d in f.decos):
            self.registry(p, f.decos)
        if f.cls:
            if f.cls not in A.classes:
                return
            if dunder(f.name):
                u = self.cls_users(p, f.cls)
                if u and self.o["weak"]:
                    self.add(u, f"new {f.q}")
                else:
                    self.push("c", p, f.cls)
                return
            over = [(a, b) for a, b in self.ix.ancestors((p, f.cls)) if f"{b}.{f.name}" in self.ix.mods[a].funcs]
            if over:
                u = self.cls_users(p, f.cls)
                for a, b in over:
                    o = self.rec.use.get(f"{a}::{b}.{f.name}", 0)
                    self.add(o & u if u else o, f"override {f.q}")
            elif self.o["newfunc"]:
                if self.opaque(p, f.cls):
                    self.add(self.cls_users(p, f.cls), f"new {f.q}")
                for a, b in self.family(p, f.cls):
                    for who in self.ix.selfref.get((a, b, f.name), ()):
                        self.push(*who)
        elif f.name in A.imports or f.name in self.ix.defs.get(p, ()) or (p, f.name) in self.ix.refs:
            self.push("n", p, f.name)

    def added_class(self, p, c, B):
        if p in self.rec.byfile and c.name.startswith("Test"):
            self.add(self.rec.byfile[p].first(), f"new test class {c.q}")
            self.whole.add(p)
        if any(not plain(d) for d in c.decos):
            self.registry(p, c.decos)
        if not c.outer and ((p, c.name) in self.ix.refs or c.name in self.ix.mods[p].imports):
            self.push("n", p, c.name)
        for b in c.bases:
            r, rest = self.ix.chain(p, b)
            if r and r[0] == "sym":
                for a, q in [(r[1], r[2])] + self.ix.ancestors((r[1], r[2])):
                    k = self.ix.mods[a].classes.get(q) if a in self.ix.mods else None
                    if k and ("__init_subclass__" in k.members or k.meta):
                        self.push("c", a, q)
                        break

    def added_module(self, p, B):
        if is_conf(p):
            self.add(self.scope_users(p), "new conftest")

    def import_change(self, p, a, b, A, B):
        st = a or b
        (n,) = st.binds
        if st.scope:
            self.push("m", p, st.scope, n)
            return
        if st.imp[1] is None and st.full != st.imp[0] and not (a and b):
            # `import pkg.sub` binds pkg, which stays bound through other imports
            if n in B.imports and n in A.imports:
                sub = self.ix.find(st.full, p)
                if sub:
                    for who in self.ix.refs.get((p, n), ()):
                        if who[0] == "f" and any(d == st.full or d.startswith(st.full + ".") for d in self.ix.mods[p].funcs[who[2]].refs.paths):
                            self.push(*who)
                return
        if a and b:
            ta, tb = self.ix.follow(p, a.imp), self.ix.follow(p, b.imp)
            if ta == tb:
                return
            if ta[0] == "ext" and tb[0] == "ext" and {ta[1].split(".")[0], tb[1].split(".")[0]} <= {"typing", "typing_extensions", "collections"}:
                return
        if a and not b and (n in B.funcs or n in B.classes):
            return  # handled as an added definition
        self.push("n", p, n)

    # ---- finish
    def finish(self):
        r = self.rec
        for p in self.loads:
            self.smoke(p)
        mode = self.o["after"]
        if mode and self.mask:
            base = self.mask
            changed = True
            while changed:
                changed = False
                for src, dst in r.after.items():
                    u = r.users.get(src, 0)
                    if u & (base if mode == "hop" else self.mask) and dst & ~self.mask:
                        self.add(dst, f"reuses output of {src}")
                        changed = mode != "hop"
        py = any(p.endswith(".py") for p in self.changes)
        if self.o["spawn"] and (self.mask or py):
            for o, u in r.opaque.items():
                self.add(u, f"spawns {o}")
        if py:
            # Child processes killed by the test often leave no recording.
            self.add(r.spawn, "spawned a child process")
            # A test that failed while recording has an incomplete trace.
            self.add(r.failed, "failed while recording")
        if self.mask:
            # A failing test can leak objects whose destructor fails a later test.
            for cid, u in r.use.items():
                if cid.endswith(".__del__"):
                    self.add(u, f"ran {cid}")
        return self.mask


def select(ix, changes, opt=None):
    """changes: {path: (old_bytes|None, new_bytes|None)}"""
    s = Selection(ix, opt, changes)
    for p, (a, b) in sorted(changes.items()):
        if a != b:
            s.change(p, a, b)
    s.finish()
    return s
