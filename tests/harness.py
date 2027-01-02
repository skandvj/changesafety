"""Harness for planning and verification tests."""

from changesafety.analysis.pipeline import run_analysis
from changesafety.executors.contract import CaseResult, ExecutionResult, Outcome
from changesafety.executors.pytest_executor import PytestExecutor
from changesafety.executors.runner import verify
from changesafety.planning.planner import approval_template, make_plan
from changesafety.policy.approval import parse_approval
from changesafety.storage.local import LocalStore
from tests.helpers import dump


class FakeExecutor(PytestExecutor):
    """Reuses pytest's static rules and returns scripted outcomes."""

    reuse_covered_checks = False

    def __init__(self, script=None):
        self.script = script or {}
        self.calls = []

    def execute(self, spec, workdir, outdir):
        self.calls.append(spec.task_id)
        r = self.script.get(spec.task_id, Outcome.SUCCESS)
        if isinstance(r, ExecutionResult):
            return r
        case = CaseResult(f"{spec.args[0]}::t", spec.args[0],
                          "passed" if r == Outcome.SUCCESS else "failed")  # fmt: skip
        return ExecutionResult(r, "scripted", 0, (case,), 1, {"fake": "1"})


class Harness:
    def __init__(self, repo, tmp_path, executor=None):
        self.repo = repo
        self.store = LocalStore(tmp_path / "state")
        self.executor = executor or FakeExecutor()
        self.execs = {"pytest": self.executor}
        self.base = repo.commit()
        self.head = None
        self.policy = self.template()

    def analysis(self):
        self.head = self.head or self.repo.commit(self.base)
        return run_analysis(self.repo.path, self.base, self.head)

    def template(self):
        return approval_template(run_analysis(self.repo.path, self.base, self.base))

    def reapprove(self):
        fresh = approval_template(self.analysis())
        self.policy.update({k: fresh[k] for k in ("checks", "full_suite") if k in fresh})

    def approval(self):
        return parse_approval(dump(self.policy).encode())

    def plan(self, approved=True):
        self.head = self.head or self.repo.commit(self.base)
        return make_plan(self.repo.path, self.base, self.head,
                         self.approval() if approved else None, self.execs)[0]  # fmt: skip

    def run(self, trust=True):
        plan = self.plan()
        self.store.put_plan(plan)
        return verify(self.repo.path, plan["plan_id"], self.approval(), self.store, self.execs,
                      trust_head=self.head if trust else None)  # fmt: skip


def task_ids(plan):
    return [t["id"] for t in plan["tasks"]]


def outcomes(run):
    return {t["task_id"]: t["outcome"] for t in run["tasks"]}


def codes(run):
    return {f["code"] for f in run["flags"]}
