from changesafety.executors.contract import CaseResult, ExecutionResult, Outcome
from changesafety.executors.pytest_executor import PytestExecutor
from changesafety.executors.runner import result_from_suite


def test_named_check_reads_its_cases_from_the_full_suite():
    task = {
        "args": ["tests/test_soil.py"],
        "allowed_skips": [],
        "executor": "pytest",
    }
    suite = {"args": ["tests"], "executor": "pytest"}
    suite_res = ExecutionResult(
        Outcome.TEST_FAILED,
        "tests failed",
        1,
        (
            CaseResult("tests/test_soil.py::test_dry", "tests/test_soil.py", "failed"),
            CaseResult("tests/test_units.py::test_ok", "tests/test_units.py", "passed"),
        ),
        2,
    )
    got = result_from_suite(task, suite, suite_res, {"pytest": PytestExecutor()})
    assert got.outcome == Outcome.TEST_FAILED
    assert [c.id for c in got.cases] == ["tests/test_soil.py::test_dry"]


def test_named_check_passes_when_its_suite_cases_passed():
    task = {
        "args": ["tests/test_soil.py"],
        "allowed_skips": [],
        "executor": "pytest",
    }
    suite = {"args": ["tests"], "executor": "pytest"}
    suite_res = ExecutionResult(
        Outcome.SUCCESS,
        "all collected tests passed",
        0,
        (CaseResult("tests/test_soil.py::test_ok", "tests/test_soil.py", "passed"),),
        1,
    )
    got = result_from_suite(task, suite, suite_res, {"pytest": PytestExecutor()})
    assert got.outcome == Outcome.SUCCESS


def test_named_check_of_only_allowed_skips_passes():
    task = {
        "args": ["tests/integration/test_dashboard.py"],
        "allowed_skips": ["tests/integration/test_dashboard.py::test_page"],
        "executor": "pytest",
    }
    suite = {"args": ["tests/integration"], "executor": "pytest"}
    suite_res = ExecutionResult(
        Outcome.SUCCESS,
        "all collected tests passed",
        0,
        (
            CaseResult(
                "tests/integration/test_dashboard.py::test_page",
                "tests/integration/test_dashboard.py",
                "skipped",
            ),
        ),
        1,
    )
    got = result_from_suite(task, suite, suite_res, {"pytest": PytestExecutor()})
    assert got.outcome == Outcome.SUCCESS
