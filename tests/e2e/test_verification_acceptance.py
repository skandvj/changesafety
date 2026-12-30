"""Acceptance tests for planning and verification, using a scripted executor."""

import pytest

from changesafety.errors import ConfigError, InputError
from changesafety.executors.contract import CaseResult, ExecutionResult, Outcome
from changesafety.executors.runner import verify
from tests.harness import FakeExecutor, Harness, codes, outcomes, task_ids
from tests.helpers import gh

SUITE = "@full-suite"


@pytest.fixture
def h(greenhouse, tmp_path):
    return Harness(greenhouse, tmp_path)


def rebase(h, fn):
    h.repo.edit_manifest(fn)
    h.base = h.repo.commit()
    h.policy = h.template()


def test_p1_test_only_and_shared(h):
    h.policy["mode"] = "selected"
    h.repo.append("tests/test_lighting.py")
    assert task_ids(h.plan()) == ["lighting-unit"]
    h.head = None
    h.repo.append("tests/conftest.py")
    ids = task_ids(h.plan())
    assert len(ids) == 9
    assert ids.index("irrigation-unit") < ids.index("irrigation-integration")


def drop_integration(d):
    del d["checks"]["irrigation-integration"]
    d["components"]["irrigation"]["checks"].remove("irrigation-integration")
    d["full_suite"]["covers_checks"].remove("irrigation-integration")


def test_p2_removed_required_check(h):
    h.repo.edit_manifest(drop_integration)
    h.reapprove()
    run = h.run()
    assert run["verdict"] == "FAIL"
    assert outcomes(run)["irrigation-integration"] == "UNSUPPORTED"
    assert outcomes(run)[SUITE] == "SUCCESS"


def approve_all(h):
    for v in h.plan()["violations"]:
        if v["subject"] == "check":
            h.policy.setdefault("retirements", []).append(
                {"check": v["id"], "definition": v["binding"]}
            )
        elif v["subject"] == "component":
            h.policy.setdefault("retired_components", []).append(v["id"])
        else:
            h.policy.setdefault("scope_changes", []).append(v["binding"])


def test_approved_retirement(h):
    h.repo.edit_manifest(drop_integration)
    h.reapprove()
    approve_all(h)
    run = h.run()
    assert "irrigation-integration" not in outcomes(run)
    assert run["verdict"] == "PASS"


@pytest.mark.parametrize(
    "change",
    [{"required": False}, {"timeout_seconds": 600}, {"args": ["tests/test_soil.py"]},
     {"inputs": ["tests/other.py"]}, {"executor": "other"}],
)  # fmt: skip
def test_weakening_detected(h, change):
    h.repo.edit_manifest(lambda d: d["checks"]["units-unit"].update(change))
    assert [v["id"] for v in h.plan()["violations"]] == ["units-unit"]


def test_label_and_strengthening_allowed(h):
    h.repo.edit_manifest(
        lambda d: d["checks"]["units-unit"].update(label="U", depends_on=["soil-unit"])
    )
    assert h.plan()["violations"] == []


def test_component_deletion_is_violation(h):
    def drop(d):
        del d["components"]["lighting"], d["checks"]["lighting-unit"]
        d["full_suite"]["covers_checks"].remove("lighting-unit")

    h.repo.edit_manifest(drop)
    assert {v["subject"] for v in h.plan()["violations"]} == {"check", "component", "scope"}


def test_p3a_residual_gap(h):
    h.repo.write("stray.bin", "x")
    run = h.run()
    assert outcomes(run) == {SUITE: "SUCCESS"}
    assert run["verdict"] == "INCONCLUSIVE"


def unmapped(h):
    rebase(h, lambda d: d["components"]["lighting"].update(checks=[]))
    h.policy["mode"] = "selected"
    h.repo.append(gh("lighting"))


def test_p3b_covered_missing_mapping(h):
    unmapped(h)
    h.policy["fallback_coverage"] = {"lighting": ["lighting-unit"]}
    case = CaseResult("tests/test_lighting.py::t", "tests/test_lighting.py", "passed")
    h.executor.script[SUITE] = ExecutionResult(Outcome.SUCCESS, "", 0, (case,), 1)
    run = h.run()
    assert run["verdict"] == "PASS"
    assert "covered_by_fallback" in codes(run)


def test_fallback_without_evidence_is_inconclusive(h):
    unmapped(h)
    h.policy["fallback_coverage"] = {"lighting": ["lighting-unit"]}
    assert h.run()["verdict"] == "INCONCLUSIVE"  # suite passed but ran something else


def test_p3c_unexplained_empty_plan(h):
    h.policy["no_checks"] = {"allow_no_diff": True, "allow_docs_only": True}
    h.repo.append("README.md", "more\n")
    assert h.run()["verdict"] == "INCONCLUSIVE"


def test_p3d_no_diff(h):
    assert h.run()["verdict"] == "INCONCLUSIVE"
    h.policy["no_checks"] = {"allow_no_diff": True}
    run = h.run()
    assert run["verdict"] == "PASS"
    assert "NO_CHECKS_REQUIRED" in codes(run)
    assert outcomes(run) == {SUITE: "SUCCESS"}
    h.executor.script[SUITE] = Outcome.TEST_FAILED
    assert h.run()["verdict"] == "FAIL"


def test_p3e_dry_run(h):
    h.repo.append(gh("soil"))
    assert h.plan()["verdict"] == "NO_VERDICT"
    assert h.executor.calls == []


def test_p3f_docs_only(h):
    h.policy.update(ignored_docs=["README.md"], no_checks={"allow_docs_only": True})
    h.repo.append("README.md", "more\n")
    run = h.run()
    assert run["verdict"] == "PASS"
    assert "NO_CHECKS_REQUIRED" in codes(run)


def test_p4_cycle(h):
    h.repo.edit_manifest(
        lambda d: d["checks"]["irrigation-unit"].update(depends_on=["irrigation-integration"])
    )
    with pytest.raises(ConfigError, match="cycle"):
        h.plan()


def test_p5a_fail_outranks_error(h):
    h.repo.append(gh("units"))
    h.executor.script = {"units-unit": Outcome.TEST_FAILED, "soil-unit": Outcome.INFRA_FAILED}
    run = h.run()
    assert run["verdict"] == "FAIL"
    assert {"task_test_failed", "task_infra_failed"} <= codes(run)


def test_p5b_optional_failure(h):
    rebase(h, lambda d: d["checks"]["lighting-unit"].update(required=False))
    h.repo.append(gh("lighting"))
    h.executor.script["lighting-unit"] = Outcome.TEST_FAILED
    run = h.run()
    assert run["verdict"] == "PASS"
    assert "optional_task_test_failed" in codes(run)


def test_prerequisite_of_required_is_required(h):
    rebase(h, lambda d: d["checks"]["irrigation-unit"].update(required=False))
    h.repo.append(gh("irrigation"))
    h.executor.script["irrigation-unit"] = Outcome.TEST_FAILED
    run = h.run()
    assert outcomes(run)["irrigation-integration"] == "SKIPPED"
    assert run["verdict"] == "FAIL"


@pytest.mark.parametrize(
    ("o", "v"),
    [
        (Outcome.INFRA_FAILED, "ERROR"),
        (Outcome.TIMED_OUT, "ERROR"),
        (Outcome.CANCELED, "INCONCLUSIVE"),
        (Outcome.UNSUPPORTED, "INCONCLUSIVE"),
    ],
)
def test_p5c_p6_mapping(h, o, v):
    h.repo.append(gh("lighting"))
    h.executor.script["lighting-unit"] = o
    assert h.run()["verdict"] == v


def test_p6f_untrusted_head(h):
    h.repo.append(gh("lighting"))
    run = h.run(trust=False)
    assert set(outcomes(run).values()) == {"REFUSED"}
    assert run["verdict"] == "INCONCLUSIVE"
    assert h.executor.calls == []


def test_p7_unapproved_definition(h):
    h.policy["checks"]["lighting-unit"] = "sha256:" + "0" * 64
    h.repo.append(gh("lighting"))
    run = h.run()
    assert outcomes(run)["lighting-unit"] == "REFUSED"
    assert run["verdict"] == "INCONCLUSIVE"


def test_disallowed_argument(h):
    rebase(h, lambda d: d["checks"]["lighting-unit"].update(args=["-p", "evil", "tests"]))
    h.repo.append(gh("lighting"))
    assert outcomes(h.run())["lighting-unit"] == "UNSUPPORTED"


def test_p9_stable_plan_distinct_environment(h):
    h.repo.append(gh("lighting"))
    assert h.plan() == h.plan()
    first = h.run()
    h.executor.script["lighting-unit"] = ExecutionResult(
        Outcome.SUCCESS, "", 0, (), 0, {"fake": "2"}
    )
    second = h.run()
    assert first["plan_id"] == second["plan_id"]
    assert first["environments"] != second["environments"]


def test_stale_plan_rejected(h):
    plan = h.plan()
    h.store.put_plan(plan)
    h.policy["policy_version"] = "revoked"
    with pytest.raises(InputError, match="stale"):
        verify(h.repo.path, plan["plan_id"], h.approval(), h.store, h.execs, trust_head=h.head)


def test_wrong_repository(h):
    h.policy["root_commits"] = ["a" * 40]
    with pytest.raises(ConfigError, match="different repository"):
        h.plan()


def test_protected_ref(h):
    h.policy.update(trust="protected_ref", protected_ref="refs/heads/main")
    h.repo.append(gh("lighting"))
    h.repo.git("update-ref", "refs/heads/main", h.base)
    assert h.run(trust=False)["verdict"] == "INCONCLUSIVE"
    h.repo.git("update-ref", "refs/heads/main", h.head)
    assert h.run(trust=False)["verdict"] == "PASS"


def test_shadow_requires_full_suite(h):
    rebase(h, lambda d: d.pop("full_suite"))
    h.repo.append(gh("lighting"))
    assert h.run()["verdict"] == "INCONCLUSIVE"


def test_executed_path_counts_as_input(h):
    def f(d):
        d["checks"]["lighting-unit"]["inputs"] = []
        d["components"]["soil"]["paths"].append("tests/test_lighting.py")

    rebase(h, f)
    h.repo.append("tests/test_lighting.py")
    assert "lighting-unit" in task_ids(h.plan())


def test_missed_failure_recorded(h):
    h.repo.append(gh("lighting"))
    h.executor.script[SUITE] = ExecutionResult(
        Outcome.TEST_FAILED,
        "",
        1,
        (CaseResult("tests/test_soil.py::t", "tests/test_soil.py", "failed"),),
        1,
    )
    run = h.run()
    assert run["shadow"]["missed_failures"] == ["tests/test_soil.py::t"]
    assert run["verdict"] == "FAIL"


def test_executor_crash_is_error(greenhouse, tmp_path):
    class Crash(FakeExecutor):
        def execute(self, *a):
            raise RuntimeError("crash")

    h = Harness(greenhouse, tmp_path, Crash())
    h.repo.append(gh("lighting"))
    assert h.run()["verdict"] == "ERROR"


def test_unapproved_plan_is_all_refused(h):
    h.repo.append(gh("lighting"))
    assert {t["disposition"] for t in h.plan(approved=False)["tasks"]} == {"refused"}
