"""pytest executor. Outcome mapping is in docs/contracts.md."""

import hashlib
import importlib.metadata
import json
import os
import platform
import shutil
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from changesafety.analysis.paths import validate_rel_path
from changesafety.analysis.resolve import module_names
from changesafety.errors import ConfigError
from changesafety.executors.contract import CaseResult, ExecutionResult, Outcome, TaskSpec
from changesafety.executors.process import run_bounded
from changesafety.executors.selection import BOOT_FILES, MAX_RECORDING_BYTES

PINNED_PYTEST = "9.2.0"


def _safe_path() -> str:
    """Keep absolute PATH entries so tests can find tools such as initdb."""
    raw = os.environ.get("PATH", os.defpath)
    parts = [p for p in raw.split(os.pathsep) if p and os.path.isabs(p)]
    return os.pathsep.join(parts) or os.defpath


ALLOWED_FLAGS = frozenset({"-x", "--strict-markers", "--strict-config"})
ENV_KEYS = frozenset({"python", "platform"})
MAX_EVENTS_BYTES = 50_000_000
_CONFIGS = ("pytest.ini", ".pytest.ini", "pytest.toml", ".pytest.toml", "pyproject.toml",
            "tox.ini", "setup.cfg")  # fmt: skip

_EXIT = {
    1: (Outcome.TEST_FAILED, "tests failed"),
    2: (Outcome.CANCELED, "pytest was interrupted"),
    3: (Outcome.INFRA_FAILED, "pytest internal error"),
    4: (Outcome.INFRA_FAILED, "pytest usage error"),
    5: (Outcome.UNSUPPORTED, "no tests collected"),
}
_RANK = ["passed", "xpassed", "xfailed", "skipped", "failed", "error"]
_BOOT = (
    "import sys; sys.path.insert(0, sys.argv.pop(1)); "
    "import pytest; sys.exit(pytest.main(sys.argv[1:]))"
)


def _target(arg: str) -> str:
    return arg.split("::", 1)[0].rstrip("/") or "."


def _case_outcome(e: Mapping[str, Any]) -> str:
    if e["xfail"]:
        if e["outcome"] == "skipped":
            return "xfailed"
        if e["outcome"] == "passed":
            return "xpassed"
    if e["outcome"] == "failed":
        return "failed" if e["when"] == "call" else "error"
    return str(e["outcome"])


def normalize(
    exit_code: int, events: list[dict[str, Any]], allowed_skips: tuple[str, ...],
    source_roots: tuple[str, ...] = (),
) -> tuple[Outcome, str, tuple[CaseResult, ...], int]:  # fmt: skip
    collected: list[str] | None = None
    finished: int | None = None
    roots: list[str] | None = None
    foreign: list[str] = []
    cases: dict[str, CaseResult] = {}
    collect_errors = 0
    for e in events:
        match e["event"]:
            case "collected":
                collected = list(e["ids"])
            case "imports":
                roots = list(e["roots"])
                foreign += [f"{m['module']} from {m['origin']}" for m in e["foreign"]]
            case "finish":
                finished = int(e["exitstatus"])
            case "collect":
                collect_errors += e["outcome"] == "failed"
                cases[e["id"]] = CaseResult(
                    e["id"],
                    e["path"],
                    "error" if e["outcome"] == "failed" else "skipped",
                    e["detail"],
                )
            case "report":
                new = CaseResult(e["id"], e["path"], _case_outcome(e), e["detail"])
                old = cases.get(new.id)
                if old is None or _RANK.index(new.outcome) > _RANK.index(old.outcome):
                    cases[new.id] = new
    ordered = tuple(cases[k] for k in sorted(cases))
    n = len(collected or [])

    def done(o: Outcome, why: str) -> tuple[Outcome, str, tuple[CaseResult, ...], int]:
        return o, why, ordered, n

    elsewhere = ""
    if foreign:
        more = f" and {len(foreign) - 1} more" if len(foreign) > 1 else ""
        elsewhere = f"code under test was imported from outside the checkout: {foreign[0][:500]}"
        elsewhere += more
    if exit_code == 2 and collect_errors:
        # pytest exits 2 when collection errors stop the session.
        o, why = Outcome.TEST_FAILED, "test collection failed"
    elif exit_code != 0:
        o, why = _EXIT.get(exit_code, (Outcome.INFRA_FAILED, f"unexpected pytest exit {exit_code}"))
    if exit_code != 0:
        return done(o, f"{why}; {elsewhere}" if elsewhere else why)
    if collected is None or finished != 0 or roots != list(source_roots):
        return done(Outcome.UNSUPPORTED, "missing or inconsistent pytest evidence")
    if elsewhere:
        return done(Outcome.UNSUPPORTED, elsewhere)
    if any(c.outcome in ("failed", "error") for c in ordered):
        return done(Outcome.UNSUPPORTED, "exit 0 contradicts recorded failures")
    if missing := [i for i in collected if i not in cases]:
        return done(Outcome.UNSUPPORTED, f"{len(missing)} collected tests have no result")
    if any(not c.path for c in ordered):
        return done(Outcome.UNSUPPORTED, "a test ran from outside the checkout")
    blocked = [c for c in ordered if c.outcome != "passed" and c.id not in allowed_skips]
    if blocked:
        return done(
            Outcome.UNSUPPORTED, f"{len(blocked)} tests not run to a pass ({blocked[0].outcome})"
        )
    if not ordered:
        return done(Outcome.UNSUPPORTED, "no test passed")
    if not any(c.outcome == "passed" for c in ordered):
        if all(c.id in allowed_skips for c in ordered):
            return done(Outcome.SUCCESS, "all collected tests were allowed skips")
        return done(Outcome.UNSUPPORTED, "no test passed")
    return done(Outcome.SUCCESS, "all collected tests passed")


def _environment() -> dict[str, str]:
    dists = sorted(f"{d.metadata['Name']}=={d.version}" for d in importlib.metadata.distributions())
    return {
        "python": platform.python_version(),
        "implementation": platform.python_implementation(),
        "platform": sys.platform,
        "machine": platform.machine(),
        "os_release": platform.release(),
        "packages_digest": "sha256:" + hashlib.sha256("\n".join(dists).encode()).hexdigest(),
        "pytest": PINNED_PYTEST,
    }


def _sources(workdir: Path, roots: tuple[str, ...]) -> dict[str, list[str]]:
    paths = [p.relative_to(workdir).as_posix() for p in workdir.rglob("*.py")] if roots else []
    modules, namespaces = module_names(roots, paths)
    return {"roots": list(roots), "modules": sorted(modules), "namespaces": sorted(namespaces)}


class PytestExecutor:
    name = "pytest"
    version = f"pytest-{PINNED_PYTEST}/adapter-4"
    reuse_covered_checks = True

    def validate(self, args: tuple[str, ...], environment: Mapping[str, str]) -> str | None:
        targets = 0
        for a in args:
            if a.startswith("-"):
                if a not in ALLOWED_FLAGS:
                    return f"pytest argument {a!r} is not allowed"
                continue
            t = _target(a)
            if (
                t.startswith(("/", "~", "@"))
                or "\\" in t
                or ".." in t.split("/")
                or a.startswith("@")
            ):
                return f"pytest target {a!r} must be a relative path inside the repository"
            targets += 1
        if not targets:
            return "pytest needs at least one explicit target path"
        if extra := set(environment) - ENV_KEYS:
            return f"unsupported environment requirement: {sorted(extra)[0]}"
        return None

    def implicit_inputs(self, args: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(_target(a) for a in args if not a.startswith("-"))

    def source_roots(self, analyzers: Mapping[str, tuple[str, ...]]) -> tuple[str, ...]:
        return tuple(analyzers.get("python", ()))

    def execute(self, spec: TaskSpec, workdir: Path, outdir: Path) -> ExecutionResult:
        if why := self.validate(spec.args, spec.environment):
            return ExecutionResult(Outcome.UNSUPPORTED, why)
        try:
            installed = importlib.metadata.version("pytest")
        except importlib.metadata.PackageNotFoundError:
            return ExecutionResult(Outcome.INFRA_FAILED, "pytest is not installed")
        if installed != PINNED_PYTEST:
            return ExecutionResult(
                Outcome.INFRA_FAILED, f"pytest {installed} != pinned {PINNED_PYTEST}"
            )
        env_info = _environment()
        actual = {
            "python": f"{sys.version_info.major}.{sys.version_info.minor}",
            "platform": sys.platform,
        }
        for k, v in spec.environment.items():
            if actual[k] != v:
                return ExecutionResult(Outcome.UNSUPPORTED, f"requires {k}={v}, have {actual[k]}",
                                       environment=env_info)  # fmt: skip
        for t in self.implicit_inputs(spec.args):
            if not (workdir / t).exists():
                return ExecutionResult(Outcome.UNSUPPORTED, f"target {t!r} not in checkout",
                                       environment=env_info)  # fmt: skip

        try:
            for r in spec.source_roots:
                if r != ".":
                    validate_rel_path(r, "source root")
        except ConfigError as exc:
            return ExecutionResult(Outcome.UNSUPPORTED, str(exc), environment=env_info)

        with tempfile.TemporaryDirectory(prefix="cs-pytest-") as tmp:
            private = Path(tmp)
            sources = private / "sources.json"
            sources.write_text(json.dumps(_sources(workdir, spec.source_roots)))
            shutil.copy(Path(__file__).with_name("_pytest_recorder.py"), private / "cs_recorder.py")
            events_file = private / "events.jsonl"
            env = {
                "PATH": _safe_path(), "HOME": tmp, "TMPDIR": tmp, "LC_ALL": "C.UTF-8",
                "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONHASHSEED": "0", "CHANGESAFETY_EVENTS": str(events_file),
                "CHANGESAFETY_ROOT": str(workdir),
                "CHANGESAFETY_SOURCES": str(sources),
            }  # fmt: skip
            argv = [
                sys.executable,
                "-s",
                "-P",
                "-B",
                "-c",
                _BOOT,
                tmp,
                "-p",
                "cs_recorder",
                "-p",
                "no:cacheprovider",
                f"--rootdir={workdir}",
                f"--confcutdir={workdir}",
                f"--junitxml={outdir / 'junit.xml'}",
                "--color=no",
                "-q",
                *spec.args,
            ]
            if not any((workdir / c).exists() for c in _CONFIGS):
                # Stop pytest from adopting a config file above the checkout.
                (private / "pytest.ini").write_text("[pytest]\n")
                argv.insert(argv.index("-q"), f"--config-file={private / 'pytest.ini'}")
            usage_file = private / "usage.json"
            if spec.record_usage:
                shutil.copy(Path(__file__).with_name("_usage_recorder.py"),
                            private / "cs_usage.py")  # fmt: skip
                env["CHANGESAFETY_USAGE"] = str(usage_file)
                argv[argv.index("cs_recorder") + 1 : argv.index("cs_recorder") + 1] = [
                    "-p", "cs_usage"]  # fmt: skip
            sel_file = private / "sel.json.gz"
            if spec.record_selector:
                boot = Path(__file__).resolve().parents[1] / "selector" / "boot"
                for name in BOOT_FILES:
                    shutil.copy(boot / name, private / name)
                env.update({
                    "PYTHONPATH": tmp, "SEL_ROOT": str(workdir), "SEL_OUT": str(sel_file),
                    "SEL_BOOT": tmp,
                })  # fmt: skip
                env.pop("SEL_MAIN", None)
                argv[argv.index("cs_recorder") + 1 : argv.index("cs_recorder") + 1] = [
                    "-p", "sel_plugin"]  # fmt: skip
            res = run_bounded(argv, workdir, env, spec.timeout_seconds, outdir / "output.log")
            raw = b""
            if events_file.exists() and events_file.stat().st_size <= MAX_EVENTS_BYTES:
                raw = events_file.read_bytes()
                (outdir / "events.jsonl").write_bytes(raw)
            if usage_file.exists() and usage_file.stat().st_size <= MAX_EVENTS_BYTES:
                (outdir / "usage.json").write_bytes(usage_file.read_bytes())
            if sel_file.exists() and sel_file.stat().st_size <= MAX_RECORDING_BYTES:
                (outdir / "sel.json.gz").write_bytes(sel_file.read_bytes())
        files = tuple(sorted(p.name for p in outdir.iterdir()))
        fw: dict[str, str | int | bool] = {
            "framework": "pytest",
            "output_truncated": res.output_truncated,
        }
        if res.canceled:
            return ExecutionResult(Outcome.CANCELED, "canceled by request",
                                   environment=env_info, files=files, framework=fw)  # fmt: skip
        if res.timed_out:
            return ExecutionResult(Outcome.TIMED_OUT, f"exceeded {spec.timeout_seconds}s",
                                   environment=env_info, files=files, framework=fw)  # fmt: skip
        assert res.exit_code is not None
        try:
            events = [json.loads(line) for line in raw.splitlines()]
            outcome, why, cases, n = normalize(
                res.exit_code, events, spec.allowed_skips, spec.source_roots
            )
        except (ValueError, KeyError, TypeError):
            outcome, why, cases, n = Outcome.UNSUPPORTED, "malformed pytest evidence", (), 0
            if res.exit_code == 1:
                outcome = Outcome.TEST_FAILED
        return ExecutionResult(outcome, why, res.exit_code, cases, n, env_info, files, fw)


def recheck(spec: TaskSpec, res: ExecutionResult, outdir: Path) -> str | None:
    """Re-derive a reported SUCCESS from its uploaded events. Returns a problem or None."""
    if res.outcome != Outcome.SUCCESS:
        return None
    if "events.jsonl" not in res.files or res.exit_code != 0:
        return "success reported without pytest events"
    try:
        raw = (outdir / "events.jsonl").read_bytes()
        events = [json.loads(line) for line in raw.splitlines()]
        outcome, _, cases, n = normalize(0, events, spec.allowed_skips, spec.source_roots)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return "malformed pytest events"
    if (outcome, cases, n) != (res.outcome, res.cases, res.collected):
        return "reported result disagrees with pytest events"
    return None


def default_executors() -> dict[str, PytestExecutor]:
    return {"pytest": PytestExecutor()}
