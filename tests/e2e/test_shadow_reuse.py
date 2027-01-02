from changesafety.executors.pytest_executor import PytestExecutor
from tests.harness import Harness, outcomes


class CountingPytest(PytestExecutor):
    def __init__(self):
        self.calls = []

    def execute(self, spec, workdir, outdir):
        self.calls.append(spec.task_id)
        return super().execute(spec, workdir, outdir)


def test_shadow_runs_the_full_suite_once(greenhouse, tmp_path):
    executor = CountingPytest()
    h = Harness(greenhouse, tmp_path, executor)
    greenhouse.append("src/greenhouse/lighting.py")
    run = h.run()
    assert executor.calls == ["@full-suite"]
    assert outcomes(run)["lighting-unit"] == "SUCCESS"
    assert outcomes(run)["@full-suite"] == "SUCCESS"
    assert run["verdict"] == "PASS"
