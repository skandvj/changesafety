"""Check that CI can tell every verdict apart by exit code.

Usage: python examples/ci_verdicts.py OUTPUT_DIR
"""

import json
import subprocess
import sys
from pathlib import Path

EXPECTED = {"pass": ("PASS", 0), "fail": ("FAIL", 1), "inconclusive": ("INCONCLUSIVE", 2),
            "error": ("ERROR", 3), "invalid-policy": (None, 4)}


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    out, ok = Path(sys.argv[1]), True
    out.mkdir(parents=True, exist_ok=True)
    for name, (verdict, code) in EXPECTED.items():
        res = subprocess.run([sys.executable, Path(__file__).with_name("shadow_ci.py"), out / name,
                              "--scenario", name, "--telemetry", f"file:{out / 'telemetry.jsonl'}"],
                             capture_output=True, text=True)
        got = None
        if (out / name / "run/run.json").exists():
            got = json.loads((out / name / "run/run.json").read_text())["verdict"]
        good = (got, res.returncode) == (verdict, code)
        good = good and (verdict is None or (out / name / "run/junit.xml").exists())
        ok = ok and good
        print(f"{'ok ' if good else 'BAD'} {name:<15} verdict={got} exit={res.returncode}")
        if not good:
            print(res.stderr, file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
