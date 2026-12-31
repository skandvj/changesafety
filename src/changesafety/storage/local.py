"""Local file store for plans and runs.

Layout: plans/<hex>.json, runs/<run_id>/{run.json, junit.xml, tasks/<n>/...}.
Records are written atomically.
"""

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from changesafety.errors import InputError, ToolError
from changesafety.evidence.canonical import digest, pretty

_PLAN = re.compile(r"(?:sha256:)?([0-9a-f]{64})")
_RUN = re.compile(r"run-[0-9a-f]{32}")


def default_state_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "changesafety"


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _read(path: Path, what: str) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise InputError(f"unknown {what}") from None
    except (OSError, ValueError) as exc:
        raise ToolError(f"cannot read {what}: {exc}") from None
    if not isinstance(data, dict):
        raise ToolError(f"corrupt {what}")
    return data


class LocalStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _plan_path(self, plan_id: str) -> Path:
        m = _PLAN.fullmatch(plan_id)
        if not m:
            raise InputError(f"malformed plan id {plan_id[:80]!r}")
        return self.root / "plans" / f"{m[1]}.json"

    def run_dir(self, run_id: str) -> Path:
        if not _RUN.fullmatch(run_id):
            raise InputError(f"malformed run id {run_id[:80]!r}")
        return self.root / "runs" / run_id

    def put_plan(self, plan: dict[str, Any]) -> None:
        write_atomic(self._plan_path(plan["plan_id"]), pretty(plan))

    def get_plan(self, plan_id: str) -> dict[str, Any]:
        path = self._plan_path(plan_id)
        plan = _read(path, "plan")
        body = {k: v for k, v in plan.items() if k != "plan_id"}
        if digest(body) != f"sha256:{path.stem}" or plan.get("plan_id") != f"sha256:{path.stem}":
            raise ToolError("stored plan does not match its id")
        return plan

    def put_run(self, run: dict[str, Any]) -> None:
        write_atomic(self.run_dir(run["run_id"]) / "run.json", pretty(run))

    def get_run(self, run_id: str) -> dict[str, Any]:
        return _read(self.run_dir(run_id) / "run.json", "run")

    def put_usage(self, key: str, commit: str, ref: dict[str, Any]) -> None:
        write_atomic(self.root / "usage" / key / f"{commit}.json", pretty(ref))

    def usage_refs(self, key: str) -> list[dict[str, Any]]:
        """References to recorded usage, newest first. Unreadable ones are skipped."""
        return _refs(self.root / "usage" / key, "usage reference")

    def put_selection(self, key: str, commit: str, ref: dict[str, Any]) -> None:
        write_atomic(self.root / "selector" / key / f"{commit}.json", pretty(ref))

    def selection_refs(self, key: str) -> list[dict[str, Any]]:
        """References to selector recordings, newest first. Unreadable ones are skipped."""
        return _refs(self.root / "selector" / key, "selector reference")


def _refs(folder: Path, what: str) -> list[dict[str, Any]]:
    refs = []
    for path in sorted(folder.glob("*.json")):
        try:
            ref = _read(path, what)
        except (InputError, ToolError):
            continue
        if ref.get("commit") == path.stem:
            refs.append(ref)
    return sorted(refs, key=lambda r: str(r.get("recorded_at")), reverse=True)
