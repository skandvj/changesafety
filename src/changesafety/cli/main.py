"""Command-line interface."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import NoReturn

from changesafety import ANALYZER_VERSION
from changesafety import telemetry as tel
from changesafety.analysis.manifest import DEFAULT_MANIFEST_PATH
from changesafety.analysis.pipeline import COMPARE_MODES, analyze
from changesafety.cli.options import approval_file
from changesafety.errors import ChangeSafetyError, InputError
from changesafety.evidence.canonical import pretty
from changesafety.evidence.render import render_plan, render_run, render_text, safe

NOTICE = "notice: only committed content is analyzed; uncommitted changes are ignored."
WORKTREE_NOTICE = (
    "notice: analyzing uncommitted worktree files; this local check is not a CI verdict."
)
_GROUPS = (
    ("Everyday commands", (
        "check", "analyze", "approval-template", "plan", "verify", "report", "summary",
    )),
    ("Durable mode", ("migrate", "serve", "worker", "remote-worker")),
    ("Resilience checks", ("failspec",)),
    ("Help", ("help",)),
)  # fmt: skip
_STATE_HELP = "where plans and runs are stored (default: ~/.local/state/changesafety)"
_APPROVAL_HELP = "approval file outside the repository (or $CHANGESAFETY_APPROVAL)"


class _Parser(argparse.ArgumentParser):
    def __init__(self, *args: object, **kwargs: object) -> None:
        kwargs.setdefault("formatter_class", argparse.RawDescriptionHelpFormatter)
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]

    def error(self, message: str) -> NoReturn:
        # argparse defaults to exit 2, which is reserved for INCONCLUSIVE.
        self.print_usage(sys.stderr)
        self.exit(InputError.exit_code, f"changesafety: invalid_input: {safe(message)}\n")

    def format_help(self) -> str:
        if self.prog != "changesafety":
            return super().format_help()
        return _root_help(self)


def _root_help(parser: argparse.ArgumentParser) -> str:
    sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    texts = {item.dest: item.help or "" for item in sub._choices_actions}
    lines = [
        parser.description or "",
        "",
        "Usage:",
        "  changesafety <command> [flags]",
        "  changesafety help [command]",
        "",
    ]
    for title, names in _GROUPS:
        lines.append(f"{title}:")
        width = max(len(name) for name in names)
        for name in names:
            lines.append(f"  {name:<{width}}  {texts.get(name, '')}")
        lines.append("")
    lines += [
        "Flags:",
        "  -h, --help     show this help and exit",
        "  --version      show the version and exit",
        "",
        "Examples:",
        "  changesafety approval-template > ../approval.yaml",
        "  # review that file, then:",
        "  changesafety check --approval ../approval.yaml",
        "  changesafety check --approval ../approval.yaml --json",
        "  changesafety check --approval ../approval.yaml --worktree --json",
        "",
        "Defaults: --repo .  --base HEAD~1  --head HEAD",
        "JSON: --json, or --format json",
        "Color: --no-color, or set NO_COLOR",
        "Approval: --approval FILE, or set CHANGESAFETY_APPROVAL",
        "Exit codes: 0 pass, 1 fail, 2 inconclusive, 3 error, 4 invalid input",
        "",
        "Run `changesafety <command> --help` for flags and examples.",
        "",
    ]
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="changesafety",
        description="See what a change affects, then run the approved checks.",
    )
    parser.add_argument("--version", action="version", version=ANALYZER_VERSION)
    sub = parser.add_subparsers(dest="command", metavar="COMMAND", parser_class=_Parser)

    def observed(p: argparse.ArgumentParser, logs: bool = False) -> None:
        p.add_argument(
            "--telemetry",
            metavar="TARGET",
            help="export traces and metrics: off, file:PATH, otlp, or "
            "otlp:http://HOST:4318 (default: $CHANGESAFETY_TELEMETRY or off)",
        )
        if logs:
            p.add_argument("--log-format", choices=("text", "json"),
                           help="coordinator log format (default: text, or "
                           "$CHANGESAFETY_LOG_FORMAT)")  # fmt: skip

    def revisions(p: argparse.ArgumentParser) -> None:
        p.add_argument("--repo", type=Path, default=Path("."),
                       help="repository root (default: .)")  # fmt: skip
        p.add_argument("--base", default="HEAD~1", help="base revision (default: HEAD~1)")
        p.add_argument("--head", default="HEAD", help="head revision (default: HEAD)")
        p.add_argument("--compare", choices=COMPARE_MODES, default="direct",
                       help="direct compares the two commits; merge-base starts from "
                       "their common ancestor (default: direct)")  # fmt: skip
        p.add_argument("--manifest", default=DEFAULT_MANIFEST_PATH,
                       help=f"manifest path inside the repository "
                       f"(default: {DEFAULT_MANIFEST_PATH})")  # fmt: skip
        p.add_argument("--worktree", action="store_true",
                       help="analyze uncommitted files in the working tree "
                       "(local agent loops; not a CI verdict)")  # fmt: skip

    def output(p: argparse.ArgumentParser, state: bool = True) -> None:
        if state:
            p.add_argument("--state-dir", type=Path, help=_STATE_HELP)
        p.add_argument("--format", choices=("text", "json"), default="text",
                       help="text for people, json for scripts (default: text)")  # fmt: skip
        p.add_argument("--json", action="store_true", help="print JSON (same as --format json)")

    a = sub.add_parser(
        "analyze",
        help="report the impact between two commits (no verdict)",
        description="Compare two commits and print what the change may affect. "
        "This command does not run tests and does not give a verdict.",
        epilog="Examples:\n"
        "  changesafety analyze\n"
        "  changesafety analyze --base origin/main --json\n",
    )
    revisions(a)
    output(a, state=False)
    a.add_argument("--include-graph", action="store_true", help="add full graphs to JSON output")
    observed(a)

    t = sub.add_parser(
        "approval-template",
        help="print a draft approval policy for review",
        description="Print a draft approval file for the head commit. "
        "Review it, keep it outside the repository, then pass it to check.",
        epilog="Examples:\n  changesafety approval-template > ../approval.yaml\n",
    )
    revisions(t)

    ck = sub.add_parser(
        "check",
        help="analyze, plan, and run the approved checks for one change",
        description="Analyze one change, plan the approved checks, run them, and print "
        "a short verdict. This is the everyday command.",
        epilog="Examples:\n"
        "  changesafety check --approval ../approval.yaml\n"
        "  changesafety check --approval ../approval.yaml --base origin/main\n"
        "  changesafety check --approval ../approval.yaml --json\n"
        "  changesafety check --approval ../approval.yaml --worktree --json\n"
        "  CHANGESAFETY_APPROVAL=../approval.yaml changesafety check\n",
    )
    revisions(ck)
    output(ck)
    ck.add_argument("--approval", type=Path, help=_APPROVAL_HELP)
    ck.add_argument("--trust-head", metavar="COMMIT",
                    help="full commit id you attest is trusted; check uses --head "
                    "when the approval file says trust: attested")  # fmt: skip
    ck.add_argument("--record-usage", action="store_true",
                    help="experimental: record which files tests use and report what an "
                    "earlier recording would have selected (shadow mode only)")  # fmt: skip
    ck.add_argument("--verbose", action="store_true",
                    help="print the full analysis, plan, and run")  # fmt: skip
    ck.add_argument("--no-color", action="store_true", help="never color the verdict")
    observed(ck)

    pl = sub.add_parser(
        "plan",
        help="build a dry-run verification plan",
        description="Build a verification plan and store it. This does not run tests.",
        epilog="Examples:\n  changesafety plan --approval ../approval.yaml\n",
    )
    revisions(pl)
    output(pl)
    pl.add_argument("--approval", type=Path, help=_APPROVAL_HELP + "; optional for plan")
    observed(pl)

    v = sub.add_parser(
        "verify",
        help="execute a plan in trusted local subprocesses",
        description="Run a stored plan in a clean copy of the head commit.",
        epilog="Examples:\n"
        "  changesafety verify --local --plan PLAN_ID --approval ../approval.yaml "
        "--trust-head COMMIT\n",
    )
    v.add_argument("--repo", type=Path, default=Path("."), help="repository root (default: .)")
    output(v)
    v.add_argument("--plan", required=True, metavar="PLAN_ID", help="plan id printed by plan")
    v.add_argument("--local", action="store_true", required=True,
                   help="run the checks on this machine")  # fmt: skip
    v.add_argument("--approval", type=Path, help=_APPROVAL_HELP)
    v.add_argument("--trust-head", metavar="COMMIT",
                   help="full commit id you attest is trusted")  # fmt: skip
    v.add_argument("--record-usage", action="store_true",
                   help="experimental: record which files tests use and report what an "
                   "earlier recording would have selected (shadow mode only)")  # fmt: skip
    observed(v)

    rp = sub.add_parser("report", help="show a stored run",
                        description="Print a stored run and its verdict.",
                        epilog="Examples:\n  changesafety report RUN_ID\n")  # fmt: skip
    rp.add_argument("--repo", type=Path, default=Path("."), help="repository root (default: .)")
    output(rp)
    rp.add_argument("run_id", help="run id printed by check or verify")

    sm = sub.add_parser(
        "summary",
        help="show progress, timing, and retries of a run",
        description="Show progress, timing, retries, and coverage of one run.",
    )
    sm.add_argument("--repo", type=Path, default=Path("."), help="repository root (default: .)")
    output(sm)
    sm.add_argument("run_id", help="run id printed by check or verify")
    sm.add_argument("--coordinator", metavar="URL",
                    help="ask a coordinator (CHANGESAFETY_API_TOKEN)")  # fmt: skip
    sm.add_argument("--wait", type=_positive, metavar="SECONDS",
                    help="wait up to this long for the run to finish")  # fmt: skip

    f = sub.add_parser(
        "failspec",
        help="inspect contracts and manage FailSpec fixtures",
        description="Validate resilience contracts and manage their fixtures.",
    )
    fs = f.add_subparsers(dest="action", required=True, parser_class=_Parser)
    fc = fs.add_parser("check", help="validate a contract and print its digest")
    fc.add_argument("contract", type=Path, help="FailSpec contract file")
    fs.add_parser("pull", help="download the pinned container images")
    fs.add_parser("quarantine", help="list fixtures whose cleanup failed")
    fs.add_parser("release", help="remove quarantined fixtures")

    sub.add_parser("migrate", help="apply database migrations (CHANGESAFETY_DSN)",
                   description="Apply database migrations. Needs CHANGESAFETY_DSN.")  # fmt: skip

    for name, text in (("serve", "run the coordinator API on localhost"),
                       ("worker", "run a worker for the coordinator")):  # fmt: skip
        p = sub.add_parser(name, help=text, description=text[0].upper() + text[1:] + ".")
        p.add_argument("--repo", type=Path, required=True, help="repository root")
        p.add_argument(
            "--approval", type=Path, required=True, help="approval file outside the repository"
        )
        p.add_argument("--state-dir", type=Path, help=_STATE_HELP)
        p.add_argument("--lease-seconds", type=_positive, default=30,
                       help="task lease length in seconds (default: 30)")  # fmt: skip
        p.add_argument("--max-attempts", type=_positive, default=3,
                       help="attempts per task (default: 3)")  # fmt: skip
        p.add_argument("--db-pool", type=_positive, help="maximum database connections")
        observed(p, logs=True)
        if name == "serve":
            p.add_argument("--port", type=_positive, default=8765, help="HTTP port (default: 8765)")
            p.add_argument("--grpc", metavar="HOST:PORT", help="also accept remote workers")
            p.add_argument("--no-wait", action="store_true",
                           help="answer acquire calls immediately")  # fmt: skip
            p.add_argument("--redis", action="store_true",
                           help="deliver work hints through CHANGESAFETY_REDIS_URL")  # fmt: skip
            p.add_argument("--tls-cert", type=Path, help="TLS certificate file")
            p.add_argument("--tls-key", type=Path, help="TLS private key file")

    r = sub.add_parser(
        "remote-worker",
        help="run a worker that connects over gRPC",
        description="Run a worker that connects to a coordinator over gRPC.",
    )
    r.add_argument("--coordinator", default="127.0.0.1:8766", metavar="HOST:PORT",
                   help="coordinator address (default: 127.0.0.1:8766)")  # fmt: skip
    r.add_argument("--name", default="worker", help="worker name (default: worker)")
    r.add_argument("--concurrency", type=_positive, default=1,
                   help="checks to run at once (default: 1)")  # fmt: skip
    r.add_argument("--drain-seconds", type=_positive, default=300,
                   help="seconds to finish in-flight work on shutdown (default: 300)")  # fmt: skip
    r.add_argument("--ca", type=Path, help="CA certificate; enables TLS")
    observed(r, logs=True)

    hp = sub.add_parser("help", help="show help for a command")
    hp.add_argument("topic", nargs="?", help="command name")
    return parser


def _positive(value: str) -> int:
    n = int(value)
    if n < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return n


def _failspec(args: argparse.Namespace) -> int:
    from changesafety.executors.failspec_executor import contract_digest
    from changesafety.failspec.contract import parse_contract
    from changesafety.failspec.fixture import Quarantine, pull_images

    if args.action == "check":
        try:
            data = args.contract.read_bytes()
        except OSError as exc:
            raise InputError(f"cannot read contract: {exc}") from None
        c = parse_contract(data)
        print(f"{c.name}: valid, at most {c.worst_case_ms // 1000}s plus setup")
        print(contract_digest(data))
    elif args.action == "pull":
        pull_images()
        print("images ready")
    elif args.action == "quarantine":
        print("\n".join(Quarantine().entries()) or "nothing quarantined")
    else:
        print(f"released {len(Quarantine().release())} fixture(s)")
    return 0


def _verification(args: argparse.Namespace) -> int:
    import yaml

    from changesafety.analysis.pipeline import run_analysis
    from changesafety.executors.registry import all_executors
    from changesafety.executors.runner import verify
    from changesafety.planning.planner import approval_template, make_plan
    from changesafety.policy.approval import ensure_outside, load_approval
    from changesafety.policy.verdict import EXIT_CODES, Verdict
    from changesafety.storage.local import LocalStore, default_state_dir

    if args.command == "approval-template":
        a = run_analysis(args.repo, args.base, args.head, compare=args.compare,
                         manifest_path=args.manifest, worktree=args.worktree)  # fmt: skip
        sys.stdout.write(yaml.safe_dump(approval_template(a), sort_keys=False))
        return 0
    store = LocalStore(
        ensure_outside(args.state_dir or default_state_dir(), args.repo, "state directory")
    )
    if args.command == "report":
        doc = store.get_run(args.run_id)
        sys.stdout.write(pretty(doc) if args.format == "json" else render_run(doc))
        return EXIT_CODES[Verdict(doc["verdict"])] if "verdict" in doc else 2
    approval = None
    if args.command == "verify" or args.approval or os.environ.get("CHANGESAFETY_APPROVAL"):
        approval = load_approval(approval_file(args.approval), args.repo)
    if args.command == "plan":
        with tel.span("plan", root=True):
            doc, _ = make_plan(args.repo, args.base, args.head, approval, all_executors(),
                               compare=args.compare, manifest_path=args.manifest,
                               worktree=args.worktree)  # fmt: skip
        store.put_plan(doc)
        print(WORKTREE_NOTICE if args.worktree else NOTICE, file=sys.stderr)
        sys.stdout.write(pretty(doc) if args.format == "json" else render_plan(doc))
        return 0
    doc = verify(args.repo, args.plan, approval, store, all_executors(),
                 trust_head=args.trust_head, record_usage=args.record_usage)  # fmt: skip
    sys.stdout.write(pretty(doc) if args.format == "json" else render_run(doc))
    return EXIT_CODES[Verdict(doc["verdict"])]


_SERVICES = {"serve": "changesafety-coordinator", "worker": "changesafety-worker",
             "remote-worker": "changesafety-worker"}  # fmt: skip


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command in (None, "help"):
        return _help(parser, getattr(args, "topic", None))
    if getattr(args, "json", False):
        args.format = "json"
    if args.command == "analyze" and args.include_graph and args.format != "json":
        parser.error("--include-graph requires --format json")
    try:
        if hasattr(args, "telemetry"):
            from changesafety.telemetry.setup import configured

            service = _SERVICES.get(args.command, "changesafety")
            with configured(args.telemetry, service, getattr(args, "log_format", "text")):
                return _dispatch(args)
        return _dispatch(args)
    except ChangeSafetyError as exc:
        print(f"changesafety: {exc.kind}: {safe(exc)}", file=sys.stderr)
        return exc.exit_code
    except Exception as exc:
        # An uncaught traceback would exit 1, which is reserved for FAIL.
        print(f"changesafety: tool_error: {type(exc).__name__}: {safe(exc)}", file=sys.stderr)
        return ChangeSafetyError.exit_code


def _help(parser: argparse.ArgumentParser, topic: str | None) -> int:
    if not topic:
        parser.print_help()
        return 0
    try:
        parser.parse_args([topic, "--help"])
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


def _dispatch(args: argparse.Namespace) -> int:
    try:
        if args.command == "summary":
            from changesafety.cli import summary

            return summary.run(args)
        if args.command == "check":
            from changesafety.cli import check

            print(WORKTREE_NOTICE if args.worktree else NOTICE, file=sys.stderr)
            return check.run(args)
        if args.command == "failspec":
            return _failspec(args)
        if args.command == "remote-worker":
            try:
                from changesafety.remote import command
            except ImportError:
                raise InputError("install the 'server' extra: pip install -e '.[server]'") from None
            return command.run(args)
        if args.command in ("migrate", "serve", "worker"):
            try:
                from changesafety.coordinator import commands
            except ImportError:
                raise InputError("install the 'server' extra: pip install -e '.[server]'") from None
            return commands.run(args)
        if args.command != "analyze":
            return _verification(args)
        with tel.span("analyze", root=True):
            report = analyze(
                args.repo,
                args.base,
                args.head,
                compare=args.compare,
                manifest_path=args.manifest,
                include_graph=args.include_graph,
                worktree=args.worktree,
            )
    except ChangeSafetyError as exc:
        print(f"changesafety: {exc.kind}: {safe(exc)}", file=sys.stderr)
        return exc.exit_code
    except Exception as exc:
        # An uncaught traceback would exit 1, which is reserved for FAIL.
        print(f"changesafety: tool_error: {type(exc).__name__}: {safe(exc)}", file=sys.stderr)
        return ChangeSafetyError.exit_code
    print(WORKTREE_NOTICE if args.worktree else NOTICE, file=sys.stderr)
    if args.format == "json":
        from changesafety.evidence.agent import next_action

        source = str(report["comparison"].get("source") or "commit")
        sys.stdout.write(pretty({**report, "next": next_action("NO_VERDICT", source)}))
    else:
        sys.stdout.write(render_text(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
