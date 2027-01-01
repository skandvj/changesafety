"""Static model of one Python file: functions, classes, and top-level statements."""
import ast
import hashlib
from sys import intern
import warnings

FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)
COMPOUND = (ast.If, ast.Try, ast.With, ast.For, ast.While, ast.AsyncWith, ast.AsyncFor) + (
    (ast.TryStar,) if hasattr(ast, "TryStar") else ()) + ((ast.Match,) if hasattr(ast, "Match") else ())
CACHE_WORDS = ("cache", "memo", "lru", "once", "singleton", "lazy")


def h(*parts):
    m = hashlib.blake2b(digest_size=8)
    for p in parts:
        m.update(p if isinstance(p, bytes) else repr(p).encode())
        m.update(b"\0")
    return m.hexdigest()


def dump(n):
    if n is None:
        return ""
    if isinstance(n, list):
        return "[" + ",".join(dump(x) for x in n) + "]"
    return ast.dump(n, annotate_fields=False, include_attributes=False)


def is_doc(s):
    return isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant) and isinstance(s.value.value, str)


def strip(body):
    return [s for s in body if not is_doc(s)]


def dotted(n):
    parts = []
    while isinstance(n, ast.Attribute):
        parts.append(n.attr)
        n = n.value
    if isinstance(n, ast.Name):
        parts.append(n.id)
        return ".".join(reversed(parts))
    return None


class Refs:
    """Names read by a piece of code."""
    __slots__ = ("names", "paths", "selfs", "attrs", "strs", "glob", "mut", "fills", "refl", "dyn")

    def __init__(self):
        self.names = set()   # bare names
        self.paths = set()   # dotted chains rooted at a bare name, e.g. pkg.mod.X
        self.selfs = set()   # attributes on self/cls
        self.attrs = set()   # any other attribute
        self.strs = set()    # identifier-like string constants
        self.glob = set()    # names declared global
        self.mut = set()     # roots of things mutated (x[k]=v, x.a=v, x.append())
        self.fills = set()   # names whose values flow into shared state
        self.dyn = False
        self.refl = False    # looks attributes up by string

    def merge(self, o):
        for k in SETS:
            setattr(self, k, getattr(self, k) | getattr(o, k))
        self.dyn |= o.dyn
        self.refl |= o.refl

    def freeze(self):
        if not self.dyn and not self.refl and not any(getattr(self, k) for k in SETS):
            return EMPTY
        for k in SETS:
            v = getattr(self, k)
            setattr(self, k, frozenset(map(intern, v)) if v else NONE)
        return self


SETS = Refs.__slots__[:-2]
NONE = frozenset()
EMPTY = Refs()
for _k in SETS:
    setattr(EMPTY, _k, NONE)
def join(a, b):
    if a is EMPTY:
        return b
    if b is EMPTY:
        return a
    r = Refs()
    for k in SETS:
        setattr(r, k, getattr(a, k) | getattr(b, k))
    r.dyn, r.refl = a.dyn or b.dyn, a.refl or b.refl
    return r


MUTATORS = {"append", "extend", "update", "add", "setdefault", "insert", "pop", "remove", "clear", "discard", "__setitem__"}


def flows(nodes, shared):
    """Names read in expressions that are stored into shared state."""
    out = set()
    for top in nodes:
        for n in ast.walk(top):
            val = None
            if isinstance(n, (ast.Assign, ast.AugAssign, ast.AnnAssign)) and n.value is not None:
                ts = n.targets if isinstance(n, ast.Assign) else [n.target]
                if any(shared(t) for t in ts):
                    val = [n.value]
            elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in MUTATORS and shared(n.func.value):
                val = n.args + [k.value for k in n.keywords]
            for v in val or ():
                for x in ast.walk(v):
                    if isinstance(x, ast.Name):
                        out.add(x.id)
                    elif isinstance(x, ast.Attribute):
                        out.add("." + x.attr)
    return out


def root(n):
    while isinstance(n, (ast.Attribute, ast.Subscript, ast.Call, ast.Starred)):
        n = n.func if isinstance(n, ast.Call) else n.value
    return n.id if isinstance(n, ast.Name) else None


LAZY = []


def scan(nodes, me=None, skip_ann=True, top=False):
    R = Refs()
    local = set()
    todo = list(nodes)
    seen_attr = []
    while todo:
        n = todo.pop()
        if n is None:
            continue
        t = type(n)
        if t is ast.Name:
            if isinstance(n.ctx, ast.Load):
                R.names.add(n.id)
                if n.id in ("globals", "vars", "locals", "eval", "exec", "__import__"):
                    R.dyn = True
                if n.id in ("getattr", "hasattr", "setattr", "delattr", "attrgetter", "methodcaller", "patch", "globals", "vars", "import_module", "resolve_name"):
                    R.refl = True
            else:
                local.add(n.id)
        elif t is ast.Attribute:
            v = n.value
            if n.attr in ("patch", "object", "setattr", "delattr", "import_module", "attrgetter", "__dict__", "resolve_name", "import_string"):
                R.refl = True
            if type(v) is ast.Name and v.id == me:
                R.selfs.add(n.attr)
                if not isinstance(n.ctx, ast.Load):
                    R.mut.add("self." + n.attr)
                continue
            d = dotted(n)
            if d is not None:
                R.paths.add(d)
                r0 = d.split(".", 1)[0]
                if r0 == me:
                    R.selfs.add(d.split(".")[1])
                    for a in d.split(".")[2:]:
                        R.attrs.add(a)
                    continue
                seen_attr.append(d)
                continue
            R.attrs.add(n.attr)
            todo.append(v)
        elif t is ast.Constant:
            v = n.value
            if type(v) is str and 1 < len(v) < 80 and (v.isidentifier() or "." in v or "/" in v):
                R.strs.add(v)
        elif t in FUNCS:
            todo.extend(strip(n.body))
            todo.extend(n.decorator_list)
            todo.append(n.args)
            if not skip_ann:
                todo.append(n.returns)
        elif t is ast.ClassDef:
            todo.extend(strip(n.body))
            todo.extend(n.bases)
            todo.extend(n.decorator_list)
            todo.extend(n.keywords)
        elif t is ast.arg:
            local.add(n.arg)
            if not skip_ann:
                todo.append(n.annotation)
        elif t is ast.AnnAssign:
            todo.append(n.target)
            todo.append(n.value)
            todo.append(n.annotation)
        elif t is ast.Global:
            R.glob.update(n.names)
        elif t is ast.Nonlocal:
            local.update(n.names)
        elif t is ast.Import or t is ast.ImportFrom:
            LAZY.append(n)
        elif t is ast.Expr:
            if not is_doc(n):
                todo.append(n.value)
        else:
            if t is ast.Assign:
                for tg in n.targets:
                    if isinstance(tg, (ast.Subscript, ast.Attribute)):
                        r0 = root(tg)
                        if r0 and r0 != me:
                            R.mut.add(r0)
                        elif r0 == me and isinstance(tg, ast.Subscript):
                            R.mut.add("self")
            elif t is ast.Call and isinstance(n.func, ast.Attribute) and n.func.attr in MUTATORS:
                r0 = root(n.func.value)
                if r0 and r0 != me:
                    R.mut.add(r0)
                elif r0 == me and me is not None:
                    R.mut.add("self")
            for f in n._fields:
                v = getattr(n, f, None)
                if isinstance(v, ast.AST):
                    todo.append(v)
                elif isinstance(v, list):
                    todo.extend(x for x in v if isinstance(x, ast.AST))
    for d in seen_attr:
        parts = d.split(".")
        R.names.add(parts[0])
        R.attrs.update(parts[1:])
    local -= R.glob
    if top:
        local = set()
    R.names -= local
    R.mut -= local
    return R


def targets(n, out):
    if isinstance(n, ast.Name):
        out.add(n.id)
    elif isinstance(n, (ast.Tuple, ast.List)):
        for e in n.elts:
            targets(e, out)
    elif isinstance(n, ast.Starred):
        targets(n.value, out)
    elif isinstance(n, (ast.Attribute, ast.Subscript)):
        r = root(n)
        if r:
            out.add(r)


def walk(s):
    """Walk a statement without entering nested function bodies."""
    todo = [s]
    while todo:
        n = todo.pop()
        yield n
        if not isinstance(n, FUNCS + (ast.ClassDef, ast.Lambda)):
            todo.extend(ast.iter_child_nodes(n))


def bound(s):
    """Names a top-level statement binds or mutates."""
    out = set()
    for n in walk(s):
        if isinstance(n, (ast.Assign, ast.Delete)):
            for t in n.targets:
                targets(t, out)
        elif isinstance(n, (ast.AugAssign, ast.AnnAssign, ast.For, ast.AsyncFor, ast.NamedExpr)):
            targets(n.target, out)
        elif isinstance(n, ast.withitem) and n.optional_vars is not None:
            targets(n.optional_vars, out)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:
                out.add(a.asname or a.name.split(".")[0])
        elif isinstance(n, FUNCS + (ast.ClassDef,)):
            out.add(n.name)
        elif isinstance(n, ast.Expr) and isinstance(n.value, ast.Call):
            f = n.value.func
            if isinstance(f, ast.Attribute) and f.attr in MUTATORS:
                r = root(f.value)
                if r:
                    out.add(r)
    return out


def has_call(s):
    return any(isinstance(n, ast.Call) for n in walk(s))


def is_tc(s):
    return isinstance(s, ast.If) and (dotted(s.test) or "").endswith("TYPE_CHECKING")


def is_main(s):
    return isinstance(s, ast.If) and "__name__" in dump(s.test) and "__main__" in dump(s.test)


def sig(n, ann):
    a = n.args
    args = [(x.arg, dump(x.annotation) if ann else "") for x in a.posonlyargs + a.args + a.kwonlyargs]
    return h(len(a.posonlyargs), args, a.vararg and a.vararg.arg, a.kwarg and a.kwarg.arg,
             len(a.kwonlyargs), dump(a.defaults), dump(a.kw_defaults), dump(n.returns) if ann else "")


class Func:
    __slots__ = ("q", "name", "cls", "body", "sig", "deco", "decos", "refs", "hrefs", "params", "lines", "cached", "stub", "auto", "fname", "ann", "locs", "fscope")


class Cls:
    __slots__ = ("q", "name", "outer", "head", "bases", "decos", "refs", "members", "lines", "fields", "meta")


class Stmt:
    __slots__ = ("key", "scope", "hash", "binds", "refs", "lines", "effect", "kind", "imp", "stores", "full")


class Module:
    def __init__(self, path, src, ann=False):
        self.path = path
        self.ok = True
        self.funcs, self.classes, self.stmts = {}, {}, {}
        self.imports = {}   # local name -> (module, attr or None)
        self.stars = []
        self.mods = set()   # every module named in an import, anywhere in the file
        self.lazy = set()   # modules imported only inside functions
        self.ann = ann
        self.all = None
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                tree = ast.parse(src)
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            self.ok = False
            self.raw = h(src)
            return
        self.future = any(isinstance(s, ast.ImportFrom) and s.module == "__future__" and
                          any(a.name == "annotations" for a in s.names) for s in tree.body)
        LAZY.clear()
        self._body(tree.body, "", "")
        for n in LAZY:
            for m in self._modnames(n):
                if m not in self.mods:
                    self.lazy.add(m)
        LAZY.clear()

    def _abs(self, n):
        if not n.level:
            return n.module or ""
        pkg = self.path.split("/")[:-1]
        pkg = pkg[: len(pkg) - (n.level - 1)] if n.level > 1 else pkg
        return "/" + ".".join(pkg + ([n.module] if n.module else []))

    def _modnames(self, n):
        if isinstance(n, ast.Import):
            return [a.name for a in n.names]
        m = self._abs(n)
        return [m] + [m + "." + a.name for a in n.names if a.name != "*"]

    def _locs(self, fn):
        """Imports written inside a function: local name -> (module, attr or None)."""
        out = {}
        for n in ast.walk(fn):
            if isinstance(n, ast.ImportFrom):
                mod = self._abs(n)
                for a in n.names:
                    if a.name != "*":
                        out[a.asname or a.name] = (mod, a.name)
            elif isinstance(n, ast.Import):
                for a in n.names:
                    out[a.asname or a.name.split(".")[0]] = (a.name if a.asname else a.name.split(".")[0], None)
        return out

    def _add(self, key, scope, hs, binds, refs, s, effect=False, kind="var", imp=None):
        k, i = key, 1
        while k in self.stmts:
            i += 1
            k = f"{key}#{i}"
        st = Stmt()
        st.key, st.scope, st.hash, st.binds, st.refs = k, scope, hs, binds, refs.freeze()
        st.lines, st.effect, st.kind, st.imp = (s.lineno, s.end_lineno), effect, kind, imp
        st.full = None
        v = getattr(s, "value", None)
        # stores references without calling anything, like a registry table
        st.stores = isinstance(s, (ast.Assign, ast.AnnAssign)) and v is not None and isinstance(
            v, (ast.Dict, ast.List, ast.Tuple, ast.Set, ast.Name, ast.Attribute)) and not has_call(v)
        self.stmts[k] = st
        if scope:
            self.classes[scope].members |= binds
        return st

    def _body(self, body, scope, guard):
        pre = scope + "." if scope else ""
        for s in body:
            if is_doc(s) or isinstance(s, ast.Pass):
                continue
            if isinstance(s, FUNCS):
                self._func(s, scope, guard)
            elif isinstance(s, ast.ClassDef):
                self._class(s, scope, guard)
            elif isinstance(s, (ast.Import, ast.ImportFrom)):
                if isinstance(s, ast.ImportFrom) and s.module == "__future__":
                    continue
                self.mods.update(self._modnames(s))
                for a in s.names:
                    if isinstance(s, ast.Import):
                        loc = a.asname or a.name.split(".")[0]
                        tgt = (a.name, None) if a.asname else (loc, None)
                        full = a.name
                    else:
                        m = self._abs(s)
                        if a.name == "*":
                            self.stars.append(m)
                            self._add(pre + "*" + m, scope, h(guard, m), set(), Refs(), s, kind="star", imp=(m, "*"))
                            continue
                        loc, tgt, full = a.asname or a.name, (m, a.name), m + "." + a.name
                    if not scope:
                        self.imports[loc] = tgt
                    key = pre + "import " + (full if isinstance(s, ast.Import) and not a.asname else loc)
                    self._add(key, scope, h(guard, full), {loc}, Refs(), s, kind="import", imp=tgt).full = full
            elif isinstance(s, COMPOUND):
                if is_main(s):
                    continue
                if is_tc(s):
                    self._body(s.orelse, scope, guard)
                    continue
                inner = [n for n in walk(s) if isinstance(n, FUNCS + (ast.ClassDef, ast.Import, ast.ImportFrom))]
                if inner and not isinstance(s, (ast.For, ast.While, ast.AsyncFor)):
                    self._compound(s, scope, guard)
                    continue
                b = bound(s)
                self._add(pre + (",".join(sorted(b)) or "!" + h(dump(s))), scope, h(guard, dump(s)), b, scan([s], top=True), s,
                          effect=has_call(s) and (not b or any(isinstance(n, ast.Expr) and not is_doc(n) for n in walk(s))))
            else:
                if isinstance(s, ast.AnnAssign) and s.value is None:
                    if scope:
                        self.classes[scope].fields[dotted(s.target) or "?"] = h(dump(s.annotation))
                    continue
                if isinstance(s, ast.AnnAssign):
                    if scope:
                        self.classes[scope].fields[dotted(s.target) or "?"] = h(dump(s.annotation))
                    hs = h(guard, dump(s.target), dump(s.value))
                else:
                    hs = h(guard, dump(s))
                b = bound(s)
                if "__all__" in b and not scope:
                    v = getattr(s, "value", None)
                    if isinstance(v, (ast.List, ast.Tuple)):
                        self.all = {e.value for e in v.elts if isinstance(e, ast.Constant)}
                eff = isinstance(s, ast.Expr) and not b and has_call(s)
                if isinstance(s, ast.Assign) and any(isinstance(t, ast.Attribute) for t in s.targets):
                    eff = True
                self._add(pre + (",".join(sorted(b)) or "!" + h(dump(s))), scope, hs, b, scan([s], top=True), s, effect=eff)

    def _compound(self, s, scope, guard):
        if isinstance(s, ast.If):
            g = h(guard, dump(s.test))
            self._add((scope + "." if scope else "") + "if " + g, scope, g, set(), scan([s.test]), s, kind="guard")
            self._body(s.body, scope, g)
            self._body(s.orelse, scope, "!" + g)
        elif isinstance(s, (ast.With, ast.AsyncWith)):
            g = h(guard, dump(s.items))
            self._body(s.body, scope, g)
        elif hasattr(s, "handlers"):
            g = h(guard, "try")
            self._body(s.body, scope, g)
            for hd in s.handlers:
                self._body(hd.body, scope, h(g, dump(hd.type)))
            self._body(s.orelse, scope, g + "e")
            self._body(s.finalbody, scope, g + "f")
        else:
            b = bound(s)
            self._add((scope + "." if scope else "") + ",".join(sorted(b)), scope, h(guard, dump(s)), b, scan([s], top=True), s, effect=True)

    def _func(self, n, scope, guard):
        q = f"{scope}.{n.name}" if scope else n.name
        f = Func()
        f.q, f.name, f.cls = q, n.name, scope
        args = n.args.posonlyargs + n.args.args
        me = args[0].arg if scope and args and args[0].arg in ("self", "cls", "mcs", "klass", "metacls") else None
        body = strip(n.body)
        f.body = h(guard, type(n).__name__, dump(body))
        f.sig = sig(n, self.ann)
        f.ann = sig(n, True)
        f.deco = h(dump(n.decorator_list))
        f.decos = [dotted(d.func if isinstance(d, ast.Call) else d) or "?" for d in n.decorator_list]
        f.refs = scan(body, me)
        f.locs = self._locs(n)
        g = f.refs.glob
        mut = f.refs.mut
        if g or mut:
            def shared(t, g=g, mut=mut, me=me):
                r0 = root(t)
                if r0 in g:
                    return True
                if r0 == me and me is not None:
                    return "self" in mut
                return r0 in mut
            f.refs.fills = flows(body, shared)
        anns = [a.annotation for a in n.args.posonlyargs + n.args.args + n.args.kwonlyargs if a.annotation]
        if n.returns:
            anns.append(n.returns)
        f.hrefs = scan(list(n.decorator_list) + n.args.defaults + [d for d in n.args.kw_defaults if d] + anns)
        f.params = [x.arg for x in args + n.args.kwonlyargs]
        f.lines = (min([n.lineno] + [d.lineno for d in n.decorator_list]), n.end_lineno)
        f.cached = any(w in d.lower() for d in f.decos for w in CACHE_WORDS)
        f.auto, f.fname, f.fscope = False, n.name, "function"
        for d in n.decorator_list:
            if isinstance(d, ast.Call):
                for kw in d.keywords:
                    if kw.arg == "autouse" and not (isinstance(kw.value, ast.Constant) and not kw.value.value):
                        f.auto = True
                    if kw.arg == "name" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                        f.fname = kw.value.value
                    if kw.arg == "scope" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                        f.fscope = kw.value.value
        f.stub = all(isinstance(x, ast.Pass) or (isinstance(x, ast.Expr) and isinstance(x.value, ast.Constant)) for x in body)
        f.refs, f.hrefs = f.refs.freeze(), f.hrefs.freeze()
        old = self.funcs.get(q)
        if old is not None:  # overloads, property setters, guarded redefinitions
            f.body, f.sig, f.deco = h(old.body, f.body), h(old.sig, f.sig), h(old.deco, f.deco)
            f.refs, f.hrefs = join(f.refs, old.refs), join(f.hrefs, old.hrefs)
            f.locs = {**old.locs, **f.locs}
            f.decos = old.decos + f.decos
            f.cached |= old.cached
            f.ann = h(old.ann, f.ann) if f.ann else ""
            f.auto |= old.auto
            if old.fscope != "function":
                f.fscope = old.fscope
            f.stub = f.stub and old.stub
            f.lines = (old.lines[0], f.lines[1])
        self.funcs[q] = f
        if scope:
            self.classes[scope].members.add(n.name)

    def _class(self, n, scope, guard):
        q = f"{scope}.{n.name}" if scope else n.name
        c = Cls()
        c.q, c.name, c.outer = q, n.name, scope
        c.head = h(guard, dump(n.bases), dump(n.keywords), dump(n.decorator_list))
        c.bases = [dotted(b.value if isinstance(b, ast.Subscript) else b) or "?" for b in n.bases]
        c.decos = [dotted(d.func if isinstance(d, ast.Call) else d) or "?" for d in n.decorator_list]
        c.meta = bool(n.keywords)
        c.refs = scan(list(n.bases) + list(n.keywords) + list(n.decorator_list)).freeze()
        c.members, c.fields = set(), {}
        c.lines = (min([n.lineno] + [d.lineno for d in n.decorator_list]), n.end_lineno)
        if q in self.classes:
            c.head = h(self.classes[q].head, c.head)
        self.classes[q] = c
        if scope:
            self.classes[scope].members.add(n.name)
        self._body(n.body, q, "")

    def site(self, line):
        for st in self.stmts.values():
            if st.lines[0] <= line <= st.lines[1]:
                return ("s", st.key)
        for q, f in self.funcs.items():
            if f.lines[0] <= line <= f.lines[1]:
                return ("h", q)
        inner = [c for c in self.classes.values() if c.lines[0] <= line <= c.lines[1]]
        if inner:
            return ("c", min(inner, key=lambda c: c.lines[1] - c.lines[0]).q)
        return None
