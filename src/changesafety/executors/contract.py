"""Framework-neutral execution contract and normalized evidence."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Protocol


class Outcome(StrEnum):
    SUCCESS = "SUCCESS"
    TEST_FAILED = "TEST_FAILED"
    INFRA_FAILED = "INFRA_FAILED"
    TIMED_OUT = "TIMED_OUT"
    UNSUPPORTED = "UNSUPPORTED"
    CANCELED = "CANCELED"
    SKIPPED = "SKIPPED"  # a prerequisite did not succeed
    REFUSED = "REFUSED"  # trust or approval missing; nothing ran


@dataclass(frozen=True)
class TaskSpec:
    """Everything an executor needs. Serializable, so it could cross a process boundary."""

    task_id: str
    executor: str
    executor_version: str
    args: tuple[str, ...]
    timeout_seconds: int
    environment: Mapping[str, str]
    allowed_skips: tuple[str, ...] = ()
    source_roots: tuple[str, ...] = ()  # checkout directories that must supply the code under test
    record_usage: bool = False  # advisory; executors may ignore it
    record_selector: bool = False  # per-test recording for test selection


@dataclass(frozen=True)
class CaseResult:
    id: str
    path: str  # repository-relative file that defined the case
    outcome: str  # passed | failed | error | skipped | xfailed | xpassed
    detail: str = ""


@dataclass(frozen=True)
class ExecutionResult:
    outcome: Outcome
    reason: str
    exit_code: int | None = None
    cases: tuple[CaseResult, ...] = ()
    collected: int = 0
    environment: Mapping[str, str] = field(default_factory=dict)
    files: tuple[str, ...] = ()  # names inside the output directory
    framework: Mapping[str, str | int | bool] = field(default_factory=dict)
    final: bool = False  # never retry this attempt, whatever happens to its result
    cleanup_failed: bool = False  # reported even when another outcome takes precedence


class ExecutorSpec(Protocol):
    """Static half of an executor, used during planning. Never runs anything."""

    @property
    def name(self) -> str: ...
    @property
    def version(self) -> str: ...

    def validate(self, args: tuple[str, ...], environment: Mapping[str, str]) -> str | None:
        """Return a reason the task cannot run, or None."""
        ...

    def implicit_inputs(self, args: tuple[str, ...]) -> tuple[str, ...]:
        """Paths the task reads by virtue of its arguments."""
        ...

    def source_roots(self, analyzers: Mapping[str, tuple[str, ...]]) -> tuple[str, ...]:
        """Of the configured analyzer roots, those the executed code must load from."""
        ...


class TestExecutor(ExecutorSpec, Protocol):
    """Runs one task and normalizes its result. Execution and normalization share
    an interface because interpreting output is specific to each framework."""

    def execute(self, spec: TaskSpec, workdir: Path, outdir: Path) -> ExecutionResult: ...
