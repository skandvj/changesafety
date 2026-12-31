"""Runtime recorder shared by the pytest process and child Python processes.

Records, for each context (one test, one shared fixture, one collected file):
  code    (file, qualname) of project functions that ran
  reads   project data files opened
  lists   project directories listed
  after   earlier contexts whose output files this context read
Code that runs while a module body executes is credited to that module and
to the line of the module that triggered it.
"""
import atexit
import json
import os
import sys
import tempfile

ROOT = os.path.realpath(os.environ.get("SEL_ROOT", ".")) + os.sep
RAW = os.environ.get("SEL_ROOT", ".").rstrip(os.sep) + os.sep
HERE = os.path.dirname(os.path.abspath(__file__))
mon = sys.monitoring
E = mon.events
TOOL = 3  # 4 is used by the advisory usage recorder
OPT = 0x1
SKIP_DIRS = ("/.git/", "/__pycache__/", "/.pytest_cache/", "/site-packages/", "/node_modules/", "/.tox/", "/.venv/")
TMP = tuple({os.path.realpath(tempfile.gettempdir()) + os.sep, tempfile.gettempdir() + os.sep, "/tmp/", "/private/tmp/"})


class Ctx:
    __slots__ = ("key", "code", "reads", "lists", "after", "links", "spawn", "opaque")

    def __init__(self, key):
        self.key = key
        self.code = set()
        self.reads = set()
        self.lists = set()
        self.after = set()
        self.links = set()
        self.spawn = 0
        self.opaque = set()


ctxs = {}
glob = Ctx("<global>")
cur = glob
imports = {}  # module file -> {line: set(code ids)}
loaded = set()
edges = set()  # (importer, imported) seen at runtime
writers = {}  # path -> ctx key of last writer
dirwriters = {}
_names = {}
_ids = {}
_depth = 0
_dirty = False
on = False
child = False
booted = False
errors = []


def _frame(n):
    try:
        return sys._getframe(n)
    except ValueError:
        return None


def ctx(key):
    c = ctxs.get(key)
    if c is None:
        c = ctxs[key] = Ctx(key)
    return c


def rel(name):
    r = _names.get(name, 0)
    if r != 0:
        return r
    r = None
    if isinstance(name, str) and name[:1] == "/":
        full = name if name.startswith(ROOT) else os.path.realpath(name)
        if full.startswith(ROOT) and not any(s in full for s in SKIP_DIRS):
            r = os.path.normpath(full[len(ROOT):]).replace("\\", "/")
            if r == ".":
                r = None
    _names[name] = r
    return r


def cid(code, r):
    i = _ids.get(code)
    if i is None:
        q = code.co_qualname
        k = q.find(".<locals>")
        if k >= 0:
            q = q[:k]
        i = _ids[code] = r + "::" + q
    return i


def _owner(frame):
    """Innermost project module body on the stack, with its current line."""
    while frame is not None:
        c = frame.f_code
        if c.co_name == "<module>":
            r = rel(c.co_filename)
            if r is not None:
                return r, frame.f_lineno
            if not child:
                return None
        frame = frame.f_back
    return None


def note(i, frame):
    global _dirty
    if _depth:
        o = _owner(frame)
        if o is not None:
            imports.setdefault(o[0], {}).setdefault(o[1], set()).add(i)
            _dirty = True
            return
    cur.code.add(i)


def _start(code, off):
    global _depth
    try:
        r = rel(code.co_filename)
        if r is None:
            return mon.DISABLE
        if code.co_flags & OPT:
            note(cid(code, r), _frame(1))
            return mon.DISABLE
        if code.co_name == "<module>":
            loaded.add(r)
            f = _frame(2)
            while f is not None:
                p = rel(f.f_code.co_filename)
                if p is not None:
                    if p != r:
                        edges.add((p, r))
                    break
                f = f.f_back
            _depth += 1
            mon.set_local_events(TOOL, code, E.PY_RETURN)
            mon.restart_events()
        return mon.DISABLE
    except Exception as exc:
        if len(errors) < 20:
            errors.append(repr(exc))
        return mon.DISABLE


def _resume(code, off):
    try:
        r = rel(code.co_filename)
        if r is not None and code.co_flags & OPT:
            note(cid(code, r), _frame(1))
    except Exception as exc:
        if len(errors) < 20:
            errors.append(repr(exc))
    return mon.DISABLE


def _end(code, off, val):
    global _depth, _dirty
    if _depth:
        _depth -= 1
    if _dirty or _depth == 0:
        _dirty = False
        mon.restart_events()


def _unwind(code, off, exc):
    global _depth
    if code.co_name == "<module>" and _depth and rel(code.co_filename) is not None:
        _depth -= 1
        mon.restart_events()


def _caller():
    f = _frame(2)
    while f is not None:
        if rel(f.f_code.co_filename) is not None:
            return f
        f = f.f_back
    return None


def _abs(p):
    if isinstance(p, bytes):
        p = os.fsdecode(p)
    elif not isinstance(p, str):
        if isinstance(p, int) or p is None:
            return None
        p = os.fspath(p)
        if isinstance(p, bytes):
            p = os.fsdecode(p)
    return p if p[:1] == "/" else os.path.join(os.getcwd(), p)


def _scratch(p):
    return p.startswith(TMP) and not p.startswith((ROOT, RAW)) and "selkids-" not in p


def _wrote(p):
    writers[p] = cur.key
    d = os.path.dirname(p)
    for _ in range(3):
        dirwriters[d] = cur.key
        d = os.path.dirname(d)


NOISE = ("linecache.py", "tokenize.py", "inspect.py", "traceback.py", "warnings.py", "doctest.py", "pkgutil.py")


def _open(args):
    p = _abs(args[0])
    if p is None or "__pycache__" in p or p.endswith(".pyc"):
        return
    mode, flags = args[1], args[2] or 0
    w = (isinstance(mode, str) and any(ch in mode for ch in "wax+")) or bool(flags & (os.O_WRONLY | os.O_RDWR))
    r = rel(p) if p.startswith((ROOT, RAW)) else None
    if r is not None:
        if w:
            _wrote(p)
            return
        prev = writers.get(p)
        if prev is not None:
            if prev != cur.key:
                cur.after.add(prev)
            return
        if p.endswith(".py"):
            f = _frame(2)
            while f is not None and rel(f.f_code.co_filename) is None:
                fn = f.f_code.co_filename
                if "importlib" in fn or "_pytest" in fn or "pluggy" in fn or fn.endswith(NOISE):
                    return
                f = f.f_back
        f = _caller()
        if f is None or not os.path.isfile(p):
            return
        if _depth:
            o = _owner(f)
            if o is not None:
                imports.setdefault(o[0], {}).setdefault(o[1], set()).add("r:" + r)
                return
        cur.reads.add(r)
    elif _scratch(p):
        if w:
            _wrote(p)
        else:
            prev = writers.get(p)
            if prev is not None and prev != cur.key:
                cur.after.add(prev)


def _list(args):
    p = _abs(args[0]) if args and args[0] is not None else os.getcwd()
    if p is None:
        return
    f = _frame(2)
    while f is not None and rel(f.f_code.co_filename) is None:
        fn = f.f_code.co_filename
        if "importlib" in fn or "_pytest" in fn or "pluggy" in fn:
            return
        f = f.f_back
    prev = dirwriters.get(p)
    if prev is not None and prev != cur.key:
        cur.after.add(prev)
    r = rel(p) if p.startswith((ROOT, RAW)) else None
    if r is not None:
        f = _caller()
        if f is not None:
            if _depth:
                o = _owner(f)
                if o is not None:
                    imports.setdefault(o[0], {}).setdefault(o[1], set()).add("d:" + r)
                    return
            cur.lists.add(r)


def _spawn(event, args):
    cur.spawn += 1
    if event == "subprocess.Popen":
        exe, argv, _, env = args
        argv = [argv] if isinstance(argv, (str, bytes)) else list(argv or [])
        words = [os.fsdecode(a) if isinstance(a, (bytes, os.PathLike)) else str(a) for a in argv]
        for a in words[:8]:
            if "/" in a or a.endswith((".py", ".sh")):
                p = _abs(a)
                r = rel(p) if p else None
                if r and os.path.isfile(p):
                    cur.reads.add(r)
        head = os.path.basename(words[0]) if words else ""
        lost = env is not None and "SEL_ROOT" not in env
        flags = words[1:3]
        # -S skips site, so the child hook cannot load; -E and -I still import site.
        if lost or (head.startswith("python") and "-S" in flags):
            cur.opaque.add(head)
        elif not head.startswith("python"):
            cur.opaque.add(head)


def _audit(event, args):
    if not on:
        return
    try:
        if event == "open":
            _open(args)
        elif event == "os.listdir" or event == "os.scandir":
            _list(args)
        elif event == "subprocess.Popen":
            _spawn(event, args)
        elif event in ("os.system", "os.fork", "os.posix_spawn", "os.exec"):
            cur.spawn += 1
            if event == "os.system":
                cur.opaque.add("sh")
        elif event == "os.mkdir":
            p = _abs(args[0])
            if p and (_scratch(p) or p.startswith((ROOT, RAW))):
                dirwriters.setdefault(p, cur.key)
    except Exception as exc:
        if len(errors) < 20:
            errors.append(repr(exc))


def switch(c):
    global cur
    old = cur
    if c is not old:
        cur = c
        os.environ["SEL_CTX"] = c.key
        mon.restart_events()
    return old


def enable():
    global on
    mon.use_tool_id(TOOL, "sel")
    mon.register_callback(TOOL, E.PY_START, _start)
    mon.register_callback(TOOL, E.PY_RESUME, _resume)
    mon.register_callback(TOOL, E.PY_RETURN, _end)
    mon.register_callback(TOOL, E.PY_UNWIND, _unwind)
    mon.set_events(TOOL, E.PY_START | E.PY_RESUME | E.PY_UNWIND)
    sys.addaudithook(_audit)
    on = True


def disable():
    global on
    on = False
    mon.set_events(TOOL, 0)


def pack(c):
    return {"code": sorted(c.code), "reads": sorted(c.reads), "lists": sorted(c.lists),
            "after": sorted(c.after), "links": sorted(c.links), "spawn": c.spawn, "opaque": sorted(c.opaque)}


def _dump_child():
    disable()
    code = set(cur.code)
    reads, lists = set(cur.reads), set(cur.lists)
    for lines in imports.values():
        for s in lines.values():
            for i in s:
                if i.startswith("r:"):
                    reads.add(i[2:])
                elif i.startswith("d:"):
                    lists.add(i[2:])
                else:
                    code.add(i)
    d = {"ctx": os.environ.get("SEL_CTX", "<global>"), "code": sorted(code), "reads": sorted(reads),
         "lists": sorted(lists), "loaded": sorted(loaded)}
    try:
        with open(os.path.join(os.environ["SEL_KIDS"], f"{os.getpid()}-{id(d)}.json"), "w") as f:
            json.dump(d, f)
    except OSError:
        pass


def _hook_exit():
    atexit.register(_dump_child)
    real = os._exit

    def leave(code):
        try:
            _dump_child()
        finally:
            real(code)
    os._exit = leave


def _forked():
    global cur, child, imports, _depth
    if not on:
        return
    os.environ["SEL_CTX"] = cur.key
    child, cur, imports, _depth = True, Ctx("<child>"), {}, 0
    mon.restart_events()
    _hook_exit()


def boot():
    global child, booted
    if booted:
        return
    booted = True
    if os.environ.get("SEL_MAIN"):
        child = True
        enable()
        os.register_at_fork(after_in_child=_forked)
        _hook_exit()
    else:
        os.environ["SEL_MAIN"] = str(os.getpid())
        os.environ["SEL_KIDS"] = tempfile.mkdtemp(prefix="selkids-")
        enable()
        os.register_at_fork(after_in_child=_forked)
