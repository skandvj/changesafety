# ADR 0003: Import resolution

Status: implemented in R1A, 2026-12-29.

These points define how imports are resolved:

1. **Identity.** Modules are keyed by repository path.
2. **Roots.** Nested roots are a configuration error. The same name supplied
   by two roots, or a module file beside a directory of that name, is ambiguous,
   and so is everything below it.
3. **Implicit parents.** Every module depends on the initializers of its own
   ancestor packages.
4. **Namespace packages.** Directories without `__init__.py` are supported.
   `from ns import x` is a gap when `ns.x` is absent, because a namespace
   package has no attributes of its own. Importing a namespace subpackage
   depends on the modules inside it.
5. **Star imports.** `from pkg import *` depends on every direct submodule,
   since `__all__` may load any of them.
6. **Shadowing.** If a top-level name is local, a missing submodule is a gap
   even when that name is also stdlib or declared external.
7. **Conditions.** Imports under `if`, `try`, loops, and `match` are marked
   conditional. Enclosing functions and classes are recorded as context.
8. **Dynamic mechanisms.** The list is in `analysis/imports.py`. Any reference
   counts, including importing the function itself. Also flagged: module-level
   `__getattr__`, `vars(module)`, and `getattr(module, non_constant)`.
9. **Unimportable files** such as `my-script.py` stay in the graph with a gap.
