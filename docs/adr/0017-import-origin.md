# ADR 0017: Importing the checked commit

**Problem.** pytest ran without the checkout's source roots on its import
path. Projects with a `src/` layout failed to import unless they configured
`pythonpath`. If the same package was installed in ChangeSafety's environment,
tests silently used that copy and could PASS against a broken commit.

**Decision.**
- The planner records `source_roots` on each task. The executor chooses them
  from the head manifest's analyzer roots, so the planner stays
  language-neutral. Remote workers receive them in `TaskSpec`.
- The recorder puts those roots first on `sys.path`, after pytest itself is
  imported.
- The recorder watches imports and scans `sys.modules` after collection and at
  the end. A module defined under the roots that came from outside the
  checkout is recorded in an `imports` event.
- A foreign module makes an otherwise passing result UNSUPPORTED. Failures
  keep their outcome, with the module added to the reason.
- SUCCESS requires an `imports` event matching the planned roots, so the
  coordinator's recomputation enforces the same rule.
- In a namespace package, only names the checkout defines are guarded. An
  outside regular package that hides a checkout namespace counts as foreign.

**Alternatives.** Refusing to run whenever a same-named distribution is
installed (blocks a common setup, and distribution names differ from import
names). Requiring `pythonpath` in each repository (easy to forget).
INFRA_FAILED (would retry a condition that does not change).

**Trade-offs.** A project that provides a module pytest or the interpreter has
already loaded, such as pytest itself, cannot pass. Tests that deliberately
import a copy of the project from a temporary directory are blocked. A stand-in
module with neither a spec nor a file is ignored.

**Failure modes.** Child processes started by tests get neither the path nor
the check. `PYTHONPATH` was not set because it would leak into every child,
including other virtual environments, and still could not be verified. Tests
can remove the watcher. Code loaded under another name, or from a different
directory inside the checkout, is not flagged.

**Validation.** `tests/e2e/test_import_origin.py`.
