"""The executors this installation knows. Registration is explicit."""

from collections.abc import Callable
from pathlib import Path

from changesafety.executors import failspec_executor, pytest_executor
from changesafety.executors.contract import ExecutionResult, TaskSpec, TestExecutor


def all_executors() -> dict[str, TestExecutor]:
    return {"pytest": pytest_executor.PytestExecutor(),
            "failspec": failspec_executor.FailSpecExecutor()}  # fmt: skip


def runnable_executors() -> dict[str, TestExecutor]:
    """What a worker should offer: FailSpec only where Docker and its images exist."""
    from changesafety.failspec.fixture import docker_ready

    ex = all_executors()
    if not docker_ready():
        del ex["failspec"]
    return ex


def rechecks() -> dict[str, Callable[[TaskSpec, ExecutionResult, Path], str | None]]:
    return {"pytest": pytest_executor.recheck, "failspec": failspec_executor.recheck}
