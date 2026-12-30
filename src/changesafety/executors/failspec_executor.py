"""FailSpec executor. Arguments are a contract path and the SHA-256 of that file,
so the approval of a check also approves the exact contract."""

import hashlib
import json
import platform
import re
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path

from changesafety.errors import ConfigError, InputError
from changesafety.executors.contract import ExecutionResult, Outcome, TaskSpec
from changesafety.executors.process import cancel_event
from changesafety.failspec import experiment
from changesafety.failspec.contract import FIXTURES, parse_contract
from changesafety.failspec.fixture import IMAGES, DockerFixture, Fixture, Quarantine
from changesafety.git.adapter import decode_path

EVIDENCE = "failspec.json"
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def contract_digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


class FailSpecExecutor:
    name = "failspec"
    version = "failspec-1/toxiproxy-2.12.0"

    def __init__(self, factory: Callable[[Path], Fixture] = DockerFixture,
                 quarantine: Quarantine | None = None) -> None:  # fmt: skip
        self.factory = factory
        self.quarantine = quarantine or Quarantine()

    def validate(self, args: tuple[str, ...], environment: Mapping[str, str]) -> str | None:
        if environment:
            return "failspec takes no environment requirements"
        if len(args) != 2 or not _DIGEST.fullmatch(args[1]):
            return "failspec needs [contract path, sha256:<digest of the contract>]"
        try:
            decode_path(args[0].encode())
        except InputError as exc:
            return str(exc)
        return None if args[0].endswith((".yaml", ".yml")) else "contract must be a YAML file"

    def implicit_inputs(self, args: tuple[str, ...]) -> tuple[str, ...]:
        return args[:1]

    def execute(self, spec: TaskSpec, workdir: Path, outdir: Path) -> ExecutionResult:
        deadline = time.monotonic() + spec.timeout_seconds
        if why := self.validate(spec.args, spec.environment):
            return ExecutionResult(Outcome.UNSUPPORTED, why)
        path = spec.args[0]
        try:
            raw = (workdir / path).read_bytes()
        except OSError:
            return ExecutionResult(Outcome.UNSUPPORTED, f"contract {path!r} not in checkout")
        if contract_digest(raw) != spec.args[1]:
            return ExecutionResult(Outcome.REFUSED, "contract differs from its approved digest")
        try:
            c = parse_contract(raw)
        except ConfigError as exc:
            return ExecutionResult(Outcome.UNSUPPORTED, f"invalid contract: {exc}")
        if not (workdir / FIXTURES[c.fixture].entrypoint).is_file():
            return ExecutionResult(Outcome.UNSUPPORTED,
                                   f"fixture needs {FIXTURES[c.fixture].entrypoint}")  # fmt: skip
        if held := self.quarantine.entries():
            return ExecutionResult(Outcome.INFRA_FAILED, f"quarantined fixtures block new "
                                   f"experiments: {held[0]}", final=True)  # fmt: skip

        env = {"python": platform.python_version(), "platform": sys.platform,
               "machine": platform.machine(), "images": " ".join(IMAGES)}  # fmt: skip
        ev = experiment.run(c, lambda: self.factory(workdir), self.quarantine, deadline,
                            cancel_event())  # fmt: skip
        ev.update(contract=raw.decode(), environment=env)
        j = experiment.judge(c, ev, path)
        ev["verdict"] = {"outcome": str(j.outcome), "reason": j.reason}
        (outdir / EVIDENCE).write_text(json.dumps(ev, indent=1, sort_keys=True))
        return ExecutionResult(j.outcome, j.reason, None, j.cases, len(j.cases), env,
                               (EVIDENCE,), j.summary, final=ev["measured"] or j.cleanup_failed,
                               cleanup_failed=j.cleanup_failed)  # fmt: skip


def recheck(spec: TaskSpec, res: ExecutionResult, outdir: Path) -> str | None:
    if res.outcome != Outcome.SUCCESS:
        return None
    if EVIDENCE not in res.files:
        return "success reported without failspec evidence"
    try:
        ev = json.loads((outdir / EVIDENCE).read_bytes())
        raw = ev["contract"].encode()
        if contract_digest(raw) != spec.args[1]:
            return "evidence is for a different contract"
        j = experiment.judge(parse_contract(raw), ev, spec.args[0])
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, ConfigError):
        return "malformed failspec evidence"
    if (j.outcome, j.cases) != (res.outcome, res.cases):
        return "reported result disagrees with failspec evidence"
    return None
