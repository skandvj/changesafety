"""Human-readable rendering of an analysis report."""

from typing import Any

_VERB = {
    "import": "imports",
    "owns": "contains",
    "declared": "declares a dependency on",
    "member": "is part of",
}


def safe(text: object) -> str:
    """Escape control and format characters taken from repository content."""
    return "".join(c if c.isprintable() else c.encode("unicode_escape").decode() for c in str(text))


def _short(node: str) -> str:
    kind, _, name = node.partition(":")
    return name if kind == "module" else f"[{name}]"


def step_evidence(step: dict[str, Any]) -> dict[str, Any] | None:
    """The edge that best explains one hop, preferring static evidence."""
    if step["kind"] != "import":
        return None
    ev: dict[str, Any] = next((e for e in step["evidence"] if e.get("resolution") != "declared"),
                              step["evidence"][0])  # fmt: skip
    return ev


def explain_step(step: dict[str, Any]) -> str:
    """One hop of an explanation path, with the evidence behind it."""
    verb = _VERB[step["kind"]]
    ev = step_evidence(step)
    if ev is not None and ev.get("relation", "IMPORTS") != "IMPORTS":
        verb = ev["relation"].lower().replace("_", " ")
    line = f"{_short(step['node'])} {verb} {_short(step['cause'])}"
    if ev is not None:
        if ev.get("resolution") == "declared":
            line += "  (declared in manifest)"
        else:
            where = f"line {ev['line']}: " if ev["line"] else ""
            line += f"  ({where}{ev['statement']}"
            if ev["conditional"]:
                line += f"; conditional under {' / '.join(ev['context'])}"
            line += ")"
    if len(step["sides"]) == 1:
        line += f"  [{step['sides'][0]} only]"
    return safe(line)


def _why(item: dict[str, Any]) -> list[str]:
    lines = [f"      {explain_step(step)}" for step in reversed(item["path"])]
    lines.append(safe(f"      because: {item['seed_reason']}"))
    return lines


def render_text(report: dict[str, Any]) -> str:
    cmp = report["comparison"]
    out = [
        "ChangeSafety analysis (facts only, no verdict)",
        f"Base: {cmp['base']['commit']}",
        f"Head: {cmp['head']['commit']}",
        f"Comparison: {cmp['mode']}",
    ]

    def section(title: str, items: list[Any]) -> None:
        out.extend(["", f"{title} ({len(items)})"])

    section("Changed files", report["changed_files"])
    for f in report["changed_files"]:
        out.append(safe(f"  {f['status']:<12} {f['path']}"))
        if ign := f["ignore_request"]:
            note = "candidate for later review" if ign["candidate"] else ign["ineligible_reason"]
            out.append(safe(f"      ignore requested, not honored ({note})"))

    if report["manifest_changes"]:
        section("Manifest changes", report["manifest_changes"])
        for m in report["manifest_changes"]:
            fields = ", ".join(f["field"] for f in m["fields"])
            out.append(safe(f"  {m['change']:<12} {m['section']} {m['id']} ({fields})"))

    v2 = 2 in (cmp["base"].get("manifest_version"), cmp["head"].get("manifest_version"))
    for key, title, ident in (
        ("affected_modules", "Affected artifacts" if v2 else "Affected modules", "module"),
        ("affected_components", "Affected components", "component"),
    ):
        section(title, report[key])
        for item in report[key]:
            out.append(safe(f"  {item[ident]}"))
            out.extend(_why(item))

    section("Proposed checks (not planned or run)", report["proposed_checks"])
    for c in report["proposed_checks"]:
        reasons = "; ".join(f"{r['kind']} {r['detail']}" for r in c["reasons"])
        out.append(safe(f"  {c['check']}: {reasons}"))

    cov = report["coverage"]
    out.extend(["", f"Coverage: {cov['status']} ({len(cov['gaps'])} gaps)"])
    for g in cov["gaps"]:
        where = f"{g['path']}:{g['line']}" if g["line"] else g["path"]
        out.append(safe(f"  UNKNOWN {g['kind']} {where} {g['detail']} [{', '.join(g['sides'])}]"))

    out.extend(["", "Limitations:"])
    out.extend(f"  - {text}" for text in report["limitations"])
    out.extend(["", f"Digest: {report['report_digest']}"])
    return "\n".join(out) + "\n"


def render_plan(plan: dict[str, Any]) -> str:
    i = plan["inputs"]
    out = ["ChangeSafety plan (dry run, no verdict)", f"Plan: {plan['plan_id']}",
           f"Base: {plan['effective_base']}", f"Head: {i['head']}", f"Mode: {plan['mode']}",
           f"Approval: {plan['approval']['policy_version'] if plan['approval'] else 'none'}",
           "", f"Tasks ({len(plan['tasks'])})"]  # fmt: skip
    for t in plan["tasks"]:
        need = "required" if t["required"] else "optional"
        after = f" after {', '.join(t['depends_on'])}" if t["depends_on"] else ""
        out.append(f"  {t['id']} [{need}, {t['executor']}, {t['timeout_seconds']}s]{after}: "
                   f"{t['disposition']} {t['detail']}".rstrip())  # fmt: skip
        out += [f"      {r['kind']} {r['detail']}".rstrip() for r in t["reasons"]]
    for title, rows in (
        (
            "Policy violations",
            [f"{v['id']}: {v['reason']} ({v['binding']})" for v in plan["violations"]],
        ),
        (
            "Residual gaps",
            [f"{g['kind']} {g['path']} {g['detail']}" for g in plan["residual_gaps"]],
        ),
        ("Gaps needing fallback evidence", [g["component"] for g in plan["fallback_gaps"]]),
        ("Blockers", plan["blockers"]),
    ):
        if rows:
            out += ["", f"{title} ({len(rows)})", *(f"  {r}" for r in rows)]
    if plan["no_checks_required"]:
        out += ["", f"No checks required: {plan['no_checks_required']}"]
    return "\n".join(safe(line) for line in out) + "\n"


def _usage(u: dict[str, Any]) -> list[str]:
    out = ["Recorded usage (experimental, advisory only)"]
    if u["status"] != "compared":
        out.append(f"  No prediction: {u['detail']}")
    else:
        out.append(f"  Would select {u['selected_files']} of {u['total_files']} test files "
                   f"({u['selected_tests']} of {u['total_tests']} tests), using the recording "
                   f"from {u['baseline']['commit'][:12]}")  # fmt: skip
        out += [f"  {c['how']:<20} {c['path']}" for c in u["changes"]]
        if not u["all"]:
            for t, why in u["selected"].items():
                out.append(f"    {t}: " + ", ".join(f"{r['kind']} {r['path']}" for r in why))
        out.append(f"  Failing test files it would have missed: {len(u['missed_files'])}")
        out += [f"    {t}" for t in u["missed_files"]]
    out.append("  Recording saved for later runs" if u["recorded"] else "  No recording saved")
    return out


_TONE = {
    "PASS": "32",
    "SUCCESS": "32",
    "FAIL": "31",
    "TEST_FAILED": "31",
    "ERROR": "31",
    "INCONCLUSIVE": "33",
    "INFRA_FAILED": "31",
    "TIMED_OUT": "31",
}


def _paint(text: str, tone: str, color: bool) -> str:
    return f"\033[{tone}m{text}\033[0m" if color and tone else text


def render_check(
    report: dict[str, Any], plan: dict[str, Any], run: dict[str, Any], *, color: bool = False
) -> str:
    """Short everyday result for `changesafety check`."""
    cmp = report["comparison"]
    base, head = cmp["base"]["commit"], cmp["head"]["commit"]
    verdict = str(run.get("verdict", "none"))
    out = [
        "ChangeSafety",
        f"  change   {base[:12]} → {head[:12]}",
        f"  mode     {plan['mode']}",
        f"  plan     {plan['plan_id']}",
        f"  run      {run['run_id']}",
        "",
        f"Changed ({len(report['changed_files'])})",
    ]
    for f in report["changed_files"]:
        out.append(safe(f"  {f['status']:<12} {f['path']}"))
    names = [c["component"] for c in report["affected_components"]]
    out += ["", f"Affected ({len(names)})"]
    out.append("  " + (", ".join(names) if names else "none"))
    out += ["", f"Checks ({len(run['tasks'])})"]
    for t in run["tasks"]:
        outcome = str(t["outcome"])
        mark = _paint(safe(f"{outcome:<13}"), _TONE.get(outcome, ""), color)
        out.append(f"  {mark} {safe(t['task_id'])}")
    if s := run.get("shadow"):
        missed = len(s["missed_failures"])
        out += [
            "",
            f"Shadow: selected {s['selected_checks']} of {s['total_checks']} checks; "
            f"failures missed by selection: {missed}",
        ]
    if line := _selection_line(run.get("selection")):
        out += ["", line]
    out += ["", _paint(safe(verdict), _TONE.get(verdict, ""), color)]
    if verdict != "PASS":
        out.append("Run with --verbose to see the full analysis, plan, and evidence.")
    return "\n".join(line if "\033[" in line else safe(line) for line in out) + "\n"


def render_run(run: dict[str, Any]) -> str:
    out = [
        f"ChangeSafety run {run['run_id']}",
        f"Plan: {run['plan_id']}",
        f"Head: {run['head']}",
        "",
    ]
    for t in run["tasks"]:
        out.append(f"  {t['outcome']:<13} {t['task_id']} ({t['duration_ms']} ms): {t['reason']}")
    for f in run.get("flags", []):
        out.append(f"  [{f['level']}] {f['code']} {f['subject']}")
    if s := run.get("shadow"):
        out += ["", f"Selected {s['selected_checks']} of {s['total_checks']} checks; "
                f"failures missed by selection: {len(s['missed_failures'])}"]  # fmt: skip
    if u := run.get("usage"):
        out += ["", *_usage(u)]
    if line := _selection_line(run.get("selection")):
        out += ["", line]
        if missed := (run.get("selection") or {}).get("missed_failures"):
            out.append(f"  Failures the test selection would have missed: {len(missed)}")
    out += ["", f"Verdict: {run.get('verdict', 'none (run ' + run['state'] + ')')}"]
    return "\n".join(safe(line) for line in out) + "\n"


def _selection_line(sel: dict[str, Any] | None) -> str | None:
    if not sel:
        return None
    mode = sel.get("mode", "shadow")
    status = sel.get("status")
    if status == "compared":
        n, total = len(sel.get("tests", [])), sel.get("total", 0)
        ran = "ran the full suite" if sel.get("ran") == "all" else "ran the selected tests"
        extra = f"; {sel['full']}" if sel.get("full") else ""
        return f"Test selection ({mode}): would run {n} of {total} tests; {ran}{extra}"
    detail = sel.get("detail") or status or "unavailable"
    return f"Test selection ({mode}): {detail}"
