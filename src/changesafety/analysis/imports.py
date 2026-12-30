"""Extract raw import facts from Python source. Source is parsed, never executed."""

import ast
import warnings
from collections.abc import Iterable
from dataclasses import dataclass

from changesafety.limits import DEFAULT_LIMITS, Limits

# Builtins that import or execute code chosen at runtime.
DYNAMIC_BUILTINS = frozenset({"__import__", "exec", "eval"})

# (module, attribute) pairs for explicit dynamic import mechanisms.
DYNAMIC_ATTRS: dict[str, frozenset[str]] = {
    "importlib": frozenset({"import_module", "__import__", "reload"}),
    "importlib.util": frozenset(
        {"spec_from_file_location", "spec_from_loader", "module_from_spec"}
    ),
    "importlib.machinery": frozenset({"SourceFileLoader", "SourcelessFileLoader"}),
    "importlib.metadata": frozenset({"entry_points"}),
    "importlib_metadata": frozenset({"entry_points"}),
    "builtins": DYNAMIC_BUILTINS,
    "runpy": frozenset({"run_module", "run_path"}),
    "pkgutil": frozenset({"iter_modules", "walk_packages", "resolve_name", "get_loader"}),
    "pkg_resources": frozenset({"iter_entry_points", "load_entry_point"}),
    "imp": frozenset({"load_source", "load_module"}),
    "pydoc": frozenset({"locate"}),
}


class ParseFailure(Exception):
    pass


@dataclass(frozen=True, order=True)
class RawImport:
    line: int
    col: int
    form: str  # "import" | "from"
    module: str  # "" for `from . import x`
    level: int
    names: tuple[str, ...]
    context: tuple[str, ...]
    conditional: bool


@dataclass(frozen=True, order=True)
class DynamicUse:
    line: int
    mechanism: str


@dataclass(frozen=True)
class ParsedSource:
    imports: tuple[RawImport, ...]
    dynamic: tuple[DynamicUse, ...]


type _Ctx = tuple[tuple[str, ...], bool]


def _short(node: ast.AST, limit: int) -> str:
    try:
        text = ast.unparse(node)
    except RecursionError:
        return "<expression too deep>"
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _children(node: ast.AST, ctx: _Ctx, limit: int) -> list[tuple[ast.AST, _Ctx]]:
    def inner(label: str, conditional: bool = True) -> _Ctx:
        return ((*ctx[0], label), ctx[1] or conditional)

    def tag(nodes: Iterable[ast.AST], c: _Ctx) -> list[tuple[ast.AST, _Ctx]]:
        return [(n, c) for n in nodes]

    match node:
        case ast.If():
            cond = _short(node.test, limit)
            return [
                (node.test, ctx),
                *tag(node.body, inner(f"if {cond}")),
                *tag(node.orelse, inner(f"else of if {cond}")),
            ]
        case ast.While():
            return [
                (node.test, ctx),
                *tag(node.body, inner(f"while {_short(node.test, limit)}")),
                *tag(node.orelse, inner("while-else")),
            ]
        case ast.For() | ast.AsyncFor():
            return [
                (node.target, ctx),
                (node.iter, ctx),
                *tag(node.body, inner("for")),
                *tag(node.orelse, inner("for-else")),
            ]
        case ast.Try() | ast.TryStar():
            out = tag(node.body, inner("try"))
            for h in node.handlers:
                label = "except" if h.type is None else f"except {_short(h.type, limit)}"
                if h.type is not None:
                    out.append((h.type, ctx))
                out += tag(h.body, inner(label))
            return out + tag(node.orelse, inner("try-else")) + tag(node.finalbody, inner("finally"))
        case ast.Match():
            out = [(node.subject, ctx)]
            for case in node.cases:
                c = inner(f"case {_short(case.pattern, limit)}")
                out += [(child, c) for child in ast.iter_child_nodes(case)]
            return out
        case ast.FunctionDef() | ast.AsyncFunctionDef() | ast.ClassDef():
            kind = "class" if isinstance(node, ast.ClassDef) else "def"
            body = {id(n) for n in node.body}
            c = inner(f"{kind} {node.name}", conditional=False)
            return [(n, c if id(n) in body else ctx) for n in ast.iter_child_nodes(node)]
        case _:
            return [(n, ctx) for n in ast.iter_child_nodes(node)]


def _dotted(node: ast.expr, aliases: dict[str, set[str]]) -> set[str]:
    """Qualified names an expression may refer to through import aliases."""
    attrs: list[str] = []
    while isinstance(node, ast.Attribute):
        attrs.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return set()
    suffix = "".join(f".{a}" for a in reversed(attrs))
    return {base + suffix for base in aliases.get(node.id, ())}


def _is_dynamic(qualified: str) -> bool:
    module, _, attr = qualified.rpartition(".")
    return attr in DYNAMIC_ATTRS.get(module, ())


def parse_source(data: bytes, limits: Limits = DEFAULT_LIMITS) -> ParsedSource:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(data, filename="<blob>")
    except SyntaxError as exc:
        raise ParseFailure(f"syntax error at line {exc.lineno or 0}: {exc.msg}") from None
    except (ValueError, RecursionError, MemoryError, OverflowError) as exc:
        raise ParseFailure(f"cannot parse source ({type(exc).__name__})") from None

    imports: list[RawImport] = []
    dynamic: set[DynamicUse] = set()
    aliases: dict[str, set[str]] = {}
    refs: list[ast.Name | ast.Attribute] = []
    calls: list[ast.Call] = []

    stack: list[tuple[ast.AST, _Ctx]] = [(tree, ((), False))]
    while stack:  # iterative, so deep trees cannot exhaust the Python stack
        node, ctx = stack.pop()
        match node:
            case ast.Import():
                for a in node.names:
                    imports.append(
                        RawImport(node.lineno, node.col_offset, "import", a.name, 0, (), *ctx)
                    )
                    bound = a.asname or a.name.split(".")[0]
                    aliases.setdefault(bound, set()).add(a.name if a.asname else bound)
            case ast.ImportFrom():
                module = node.module or ""
                names = tuple(a.name for a in node.names)
                imports.append(
                    RawImport(node.lineno, node.col_offset, "from", module, node.level, names, *ctx)
                )
                if node.level == 0:
                    for a in node.names:
                        if a.name == "*" and module in DYNAMIC_ATTRS:
                            dynamic.add(DynamicUse(node.lineno, f"from {module} import *"))
                        qualified = f"{module}.{a.name}"
                        if _is_dynamic(qualified):
                            dynamic.add(DynamicUse(node.lineno, qualified))
                        aliases.setdefault(a.asname or a.name, set()).add(qualified)
            case ast.Name(id=name, ctx=ast.Load()):
                if name in DYNAMIC_BUILTINS:
                    dynamic.add(DynamicUse(node.lineno, name))
                refs.append(node)
            case ast.Attribute(ctx=ast.Load()):
                refs.append(node)
            case ast.Call(func=ast.Name(id="getattr" | "vars")):
                calls.append(node)
            case ast.FunctionDef(name="__getattr__") | ast.AsyncFunctionDef(name="__getattr__"):
                if not any(c.startswith(("def ", "class ")) for c in ctx[0]):
                    dynamic.add(DynamicUse(node.lineno, "module __getattr__"))
        stack.extend(_children(node, ctx, limits.max_condition_chars))

    # Second pass, so that imports appearing later in the file still bind aliases.
    for ref in refs:
        if isinstance(ref, ast.Attribute):
            dynamic.update(
                DynamicUse(ref.lineno, q) for q in _dotted(ref, aliases) if _is_dynamic(q)
            )
    for call in calls:
        if not call.args:
            continue
        targets = _dotted(call.args[0], aliases)
        if not targets:
            continue
        assert isinstance(call.func, ast.Name)
        if call.func.id == "vars":
            dynamic.add(DynamicUse(call.lineno, "vars(<imported module>)"))
        elif len(call.args) >= 2:
            attr = call.args[1]
            if not (isinstance(attr, ast.Constant) and isinstance(attr.value, str)):
                dynamic.add(DynamicUse(call.lineno, "getattr(<imported module>, <dynamic>)"))
            else:
                dynamic.update(
                    DynamicUse(call.lineno, f"{t}.{attr.value}")
                    for t in targets
                    if _is_dynamic(f"{t}.{attr.value}")
                )

    return ParsedSource(tuple(sorted(imports)), tuple(sorted(dynamic)))
