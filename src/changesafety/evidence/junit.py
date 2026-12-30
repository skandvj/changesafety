"""JUnit XML summary of a run. Non-success is never written as a pass."""

import re
import xml.etree.ElementTree as ET
from typing import Any

_BAD = re.compile(r"[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd]")


def _clean(s: object) -> str:
    return _BAD.sub("?", str(s))


def to_junit(run: dict[str, Any]) -> str:
    root = ET.Element("testsuites", name="changesafety")
    suite = ET.SubElement(root, "testsuite", name=run["run_id"])
    counts = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}

    def case(name: str, kind: str | None, msg: str) -> None:
        c = ET.SubElement(suite, "testcase", classname="changesafety", name=_clean(name))
        counts["tests"] += 1
        if kind:
            ET.SubElement(c, kind, message=_clean(msg))
            counts[{"failure": "failures", "error": "errors", "skipped": "skipped"}[kind]] += 1

    for t in run["tasks"]:
        o = t["outcome"]
        if o == "SUCCESS":
            case(t["task_id"], None, "")
        elif not t["required"]:
            case(t["task_id"], "skipped", f"optional {o}: {t['reason']}")
        else:
            case(t["task_id"], "failure" if o == "TEST_FAILED" else "error", f"{o}: {t['reason']}")
    verdict = run["verdict"]
    kind = None if verdict == "PASS" else "failure" if verdict == "FAIL" else "error"
    case("verdict", kind, verdict)
    suite.attrib.update({k: str(v) for k, v in counts.items()})
    return ET.tostring(root, encoding="unicode") + "\n"
