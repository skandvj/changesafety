"""Machine-readable next actions for people and coding agents."""

from typing import Any


def next_action(verdict: str | None, source: str = "commit") -> str:
    if verdict == "PASS":
        if source == "worktree":
            return "Commit the change, then run check on the commit before merge."
        return "No further ChangeSafety action is required for this commit."
    if verdict == "FAIL":
        return "Fix the failing checks, then run check again."
    if verdict == "INCONCLUSIVE":
        return "Repair the missing evidence named in this report, then run check again."
    if verdict == "NO_VERDICT":
        return "Read the impact report. This command does not give a verdict."
    return "Inspect the error and run check again."


def reasons(run: dict[str, Any]) -> list[dict[str, str]]:
    out = []
    for task in run.get("tasks", ()):
        if task.get("outcome") != "SUCCESS":
            out.append(
                {
                    "id": str(task.get("task_id", "")),
                    "outcome": str(task.get("outcome", "")),
                    "reason": str(task.get("reason", "")),
                }
            )
    return out
