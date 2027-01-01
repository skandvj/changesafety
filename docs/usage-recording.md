# Recorded usage (experimental)

ChangeSafety normally chooses checks from static imports and the mapping you
write in `changesafety.yaml`. Recorded usage tries a second approach: watch
which files each test file actually uses, and use that on later runs to
predict which test files a change needs.

> **Experimental and advisory.** The prediction never changes the plan, the
> checks that run, or the verdict. The full suite always runs. The flag, the
> rules, and the output format may change or be removed.

Use it to find out whether recorded usage would select fewer tests than your
current mapping, and whether it would miss failures.

## Try it

```sh
python examples/usage_demo.py
```

The demo builds a small repository with three test files. The first run
records usage. The second breaks `src/bakery/cake.py`, which only one test
file exercises:

```terminal
$ python examples/usage_demo.py
== Second run: break src/bakery/cake.py

ChangeSafety run run-627cb1cd6332445ba4cfb72d786ac448
Plan: sha256:5fd0413973608ffdab1791b9d5b69494921b67941e5b0181db59a37008fc3cc5
Head: 78e79c55a0e5e85f3d1a68c60eb1ff827d31ae5c

  SUCCESS       bread (163 ms): all collected tests passed
  TEST_FAILED   @full-suite (196 ms): tests failed
  [FAIL] task_test_failed @full-suite

Selected 1 of 1 checks; failures missed by selection: 1

Recorded usage (experimental, advisory only)
  Would select 1 of 3 test files (1 of 3 tests), using the recording from 493e0789a938
  recorded             src/bakery/cake.py
    tests/test_menu.py: recorded src/bakery/cake.py
  Failing test files it would have missed: 0
  Recording saved for later runs

Test selection (shadow): would run 1 of 3 tests; ran the full suite
```

## Use it on your repository

You need a `full_suite` that runs pytest in your manifest and `mode: shadow`
in your approval file, which is the default. Otherwise `verify` exits with
code 4.

1. Record a baseline. Use the same commit for `--base` and `--head`:

   ```sh
   BASE=$(git -C REPO rev-parse main)
   changesafety plan --repo REPO --base $BASE --head $BASE --approval APPROVAL
   changesafety verify --repo REPO --local --plan <PLAN_ID> --approval APPROVAL \
     --trust-head $BASE --record-usage
   ```

   With nothing to compare, this run ends INCONCLUSIVE unless the approval
   file sets `no_checks: {allow_no_diff: true}`. The recording is saved either
   way.

2. Add `--record-usage` to later runs. Each one reports a prediction and saves
   a new recording:

   ```sh
   changesafety verify --repo REPO --local --plan <PLAN_ID> --approval APPROVAL \
     --trust-head $HEAD --record-usage
   ```

Keep the same `--state-dir` between runs. In CI, that directory has to persist
from one job to the next.

## Reading the output

| Status | Meaning |
|---|---|
| `no_baseline` | No usable earlier recording. This run's recording is saved |
| `compared` | A prediction was made and checked against the full suite |
| `unavailable` | The suite did not finish, or recording or prediction failed. Nothing is saved |

A prediction lists how each changed file was handled, which test files would
have been selected and why, and any failing test files it would have missed.
`changesafety report <RUN_ID>` shows the same section later. Use
`--format json` for the full record.

## What is recorded

For each test file, the recorder notes:

- Python files whose functions ran while the tests were collected or run,
  including code reached through dynamic imports.
- Other files in the checkout that were opened, such as fixtures or JSON data.
- Files used by shared fixtures (class, module, package, or session scope),
  credited to every test file that uses the fixture.
- Whether a test failed and whether a test started another process.

Code that runs while a module is being imported is linked to that module. A
change to it then reaches every test file that uses the importing module. Code
that runs outside any test file applies to the whole suite.

## How test files are selected

Each file that changed since the baseline is handled by the first matching
rule.

| `how` | When | Selects |
|---|---|---|
| `manifest_changed` | The manifest changed | Everything |
| `ignored_docs` | Documentation ignored by the manifest and approved in `ignored_docs` | Nothing |
| `shared_input_changed` | The file matches `shared_inputs` | Everything |
| `config_changed` | pytest or packaging configuration changed | Everything |
| `test_setup_changed` | A `conftest.py` changed | Test files in and below its directory, and any that used it |
| `used_outside_tests` | The file was used outside any test file | Everything |
| `recorded` | A test file used it, or it is a test file itself | The test files that used it |
| `unrecorded_file` | A non-Python file that no test used | Everything |
| `unanalyzed_source` | A Python file that could not be analyzed | Everything |
| `static_fallback` | No test ran code in this Python file, but imports lead to tests | Test files reached through imports |
| `added_source` | A new Python file that nothing refers to | Nothing extra |
| `no_known_users` | A changed or deleted Python file with no known users | Everything |

Configuration means `pytest.ini`, `.pytest.ini`, `pytest.toml`,
`.pytest.toml`, `pyproject.toml`, `tox.ini`, `setup.cfg`, and `setup.py` in any
directory.

The static fallback covers files that hold only constants or declarations. It
parses Python files under the source roots, beside test files, and anywhere
under a top-level directory that contains tests, in both commits.

These test files are selected as well:

| Reason | When |
|---|---|
| `failed_before` | The test file failed in the baseline |
| `starts_processes` | Its tests started another process, and some relevant file changed |
| `not_recorded` | The test file is absent from the baseline |

## Baselines and storage

A recording is reused only for the same repository, the same `full_suite`
definition, and the same pytest executor version. ChangeSafety prefers the
recording for the base commit. Failing that, it takes the newest recording of
an ancestor of the head commit, looking at up to 20 candidates. Changes are
always counted from the baseline's commit.

Rerunning the same head commit can pick that commit's own recording as the
baseline. The prediction then sees no changes.

| Location under the state directory | Contents |
|---|---|
| `runs/<RUN_ID>/tasks/<N>/usage.json` | The recording, stored as an artifact of the run |
| `usage/<KEY>/<COMMIT>.json` | A reference to the latest recording for that commit |

Recordings whose digest or shape is wrong are skipped. Delete the `usage/`
directory to start over. Recordings are not cleaned up automatically.

## JSON output

The run record gains a `usage` object. It always has `advisory` (true),
`recorded`, and `status`. `schema` (`changesafety.usage/v1`) is present unless
prediction failed unexpectedly. `no_baseline` and `unavailable` add `detail`.

| `compared` field | Contents |
|---|---|
| `baseline` | `commit` and `run_id` of the recording used |
| `all`, `all_reasons` | Whether everything was selected, and why |
| `changes` | `path`, `how`, and `test_files` for each changed file. `test_files` is 0 when everything is selected |
| `selected` | Test file to up to three reasons, each `{kind, path}` |
| `selected_files`, `total_files`, `selected_tests`, `total_tests` | Size of the prediction and of the suite |
| `failing_files`, `missed_files` | Test files that failed, and those the prediction left out |

`usage.json` holds `tests` (per test file: `tests`, `uses`, `spawned`,
`failed`), `global`, `imports`, and `loaded`.

## Limitations

- Only local `verify` supports it. The coordinator, remote workers, and the
  dashboard do not.
- Reading a constant, an attribute, or a class without calling a function is
  invisible. If some tests call functions in a file and others only read its
  constants, the second group can be missed.
- A value cached by the first test that needs it, for example with
  `functools.cache`, is credited only to that test file.
- Files read as text with a `.py` extension, files opened through a file
  descriptor or by native code, and directory listings are not recorded.
- Declared dependencies in the manifest (`component_dependencies`,
  `artifact_dependencies`) are not followed.
- A recording describes one execution. Nondeterministic tests, and changes to
  installed packages or the environment, can make it stale.
- A `full_suite` that uses `-x` can stop early and leave a partial recording.
- Collection failures, timeouts, and crashes produce no prediction.
- Selection is per test file. Small or tightly connected projects may save
  little.
- Recording slows the suite down. The overhead has not been benchmarked, so
  leave room in the `full_suite` timeout.

[ADR 0018](adr/0018-recorded-usage.md) explains the design.
