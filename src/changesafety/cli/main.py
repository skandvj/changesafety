"""Command-line interface."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import NoReturn

from changesafety import ANALYZER_VERSION
from changesafety import telemetry as tel
from changesafety.analysis.manifest import DEFAULT_MANIFEST_PATH
from changesafety.analysis.pipeline import COMPARE_MODES, analyze
from changesafety.errors import ChangeSafetyError, InputError
from changesafety.evidence.canonical import pretty
from changesafety.evidence.render import render_plan, render_run, render_text, safe

NOTICE = "notice: only committed content is analyzed; uncommitted changes are ignored."


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # argparse defaults to exit 2, which is reserved for INCONCLUSIVE.
        self.print_usage(sys.stderr)
        self.exit(InputError.exit_code, f"changesafety: invalid_input: {safe(message)}\n")


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="changesafety", description="Change-impact analysis and trusted verification."
    )
    parser.add_argument("--version", action="version", version=ANALYZER_VERSION)
    sub = parser.add_subparsers(dest="command", required=True)
    a = sub.add_parser("analyze", help="report the impact between two commits (no verdict)")
    a.add_argument("--repo", type=Path, default=Path("."), help="repository root (default: .)")
    a.add_argument("--base", required=True, help="base revision")
    a.add_argument("--head", required=True, help="head revision")
    a.add_argument("--compare", choices=COMPARE_MODES, default="direct")
    a.add_argument("--manifest", default=DEFAULT_MANIFEST_PATH, help="path inside the repository")
    a.add_argument("--format", choices=("text", "json"), default="text")
    a.add_argument("--include-graph", action="store_true", help="add full graphs to JSON output")

    def observed(p: argparse.ArgumentParser, logs: bool = False) -> None:
        p.add_argument(
            "--telemetry",
            metavar="TARGET",
            help="export traces and metrics: off, file:PATH, otlp, or "
            "otlp:http://HOST:4318 (default: $CHANGESAFETY_TELEMETRY or off)",
        )
        if logs:
            p.add_argument("--log-format", choices=("text", "json"))

    observed(a)

    def common(
        name: str, help_: str, revs: bool = True, state: bool = True
    ) -> argparse.ArgumentParser:
        p: argparse.ArgumentParser = sub.add_parser(name, help=help_)
        p.add_argument("--repo", type=Path, default=Path("."))
        if revs:
            p.add_argument("--base", required=True)
            p.add_argument("--head", required=True)
            p.add_argument("--compare", choices=COMPARE_MODES, default="direct")
            p.add_argument("--manifest", default=DEFAULT_MANIFEST_PATH)
        if state:
            p.add_argument("--state-dir", type=Path, help="where plans and runs are stored")
            p.add_argument("--format", choices=("text", "json"), default="text")
        return p

    common("approval-template", "print a draft approval policy for review", state=False)
    pl = common("plan", "build a dry-run verification plan")
    pl.add_argument("--approval", type=Path)
    observed(pl)
    v = common("verify", "execute a plan in trusted local subprocesses", revs=False)
    v.add_argument("--plan", required=True)
    v.add_argument("--local", action="store_true", required=True)
    v.add_argument("--approval", type=Path, required=True)
    v.add_argument("--trust-head", help="full commit id you attest is trusted")
    v.add_argument("--record-usage", action="store_true",
                   help="experimental: record which files tests use and report what an "
                   "earlier recording would have selected (shadow mode only)")  # fmt: skip
    observed(v)
    common("report", "show a stored run", revs=False).add_argument("run_id")
    sm = common("summary", "show progress, timing, and retries of a run", revs=False)
    sm.add_argument("run_id")
    sm.add_argument(
        "--coordinator", metavar="URL", help="ask a coordinator (CHANGESAFETY_API_TOKEN)"
    )
    sm.add_argument("--wait", type=_positive, metavar="SECONDS",
                    help="wait up to this long for the run to finish")  # fmt: skip
    f = sub.add_parser("failspec", help="inspect contracts and manage FailSpec fixtures")
    fs = f.add_subparsers(dest="action", required=True)
    fs.add_parser("check", help="validate a contract and print its digest").add_argument(
        "contract", type=Path)  # fmt: skip
    fs.add_parser("pull", help="download the pinned container images")
    fs.add_parser("quarantine", help="list fixtures whose cleanup failed")
    fs.add_parser("release", help="remove quarantined fixtures")
    sub.add_parser("migrate", help="apply database migrations (CHANGESAFETY_DSN)")
    for name, text in (("serve", "run the coordinator API on localhost"),
                       ("worker", "run a worker for the coordinator")):  # fmt: skip
        p = sub.add_parser(name, help=text)
        p.add_argument("--repo", type=Path, required=True)
        p.add_argument("--approval", type=Path, required=True)
        p.add_argument("--state-dir", type=Path)
        p.add_argument("--lease-seconds", type=_positive, default=30)
        p.add_argument("--max-attempts", type=_positive, default=3)
        p.add_argument("--db-pool", type=_positive, help="maximum database connections")
        observed(p, logs=True)
        if name == "serve":
            p.add_argument("--port", type=_positive, default=8765)
            p.add_argument("--grpc", metavar="HOST:PORT", help="also accept remote workers")
            p.add_argument("--no-wait", action="store_true",
                           help="answer acquire calls immediately")  # fmt: skip
            p.add_argument("--redis", action="store_true",
                           help="deliver work hints through CHANGESAFETY_REDIS_URL")  # fmt: skip
            p.add_argument("--tls-cert", type=Path)
            p.add_argument("--tls-key", type=Path)
    r = sub.add_parser("remote-worker", help="run a worker that connects over gRPC")
    r.add_argument("--coordinator", default="127.0.0.1:8766", metavar="HOST:PORT")
    r.add_argument("--name", default="worker")
    r.add_argument("--concurrency", type=_positive, default=1)
    r.add_argument("--drain-seconds", type=_positive, default=300)
    r.add_argument("--ca", type=Path, help="CA certificate; enables TLS")
    observed(r, logs=True)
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
                         manifest_path=args.manifest)  # fmt: skip
        sys.stdout.write(yaml.safe_dump(approval_template(a), sort_keys=False))
        return 0
    store = LocalStore(
        ensure_outside(args.state_dir or default_state_dir(), args.repo, "state directory")
    )
    if args.command == "report":
        doc = store.get_run(args.run_id)
        sys.stdout.write(pretty(doc) if args.format == "json" else render_run(doc))
        return EXIT_CODES[Verdict(doc["verdict"])] if "verdict" in doc else 2
    approval = load_approval(args.approval, args.repo) if args.approval else None
    if args.command == "plan":
        with tel.span("plan", root=True):
            doc, _ = make_plan(args.repo, args.base, args.head, approval, all_executors(),
                               compare=args.compare, manifest_path=args.manifest)  # fmt: skip
        store.put_plan(doc)
        print(NOTICE, file=sys.stderr)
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


def _dispatch(args: argparse.Namespace) -> int:
    try:
        if args.command == "summary":
            from changesafety.cli import summary

            return summary.run(args)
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
            )
    except ChangeSafetyError as exc:
        print(f"changesafety: {exc.kind}: {safe(exc)}", file=sys.stderr)
        return exc.exit_code
    except Exception as exc:
        # An uncaught traceback would exit 1, which is reserved for FAIL.
        print(f"changesafety: tool_error: {type(exc).__name__}: {safe(exc)}", file=sys.stderr)
        return ChangeSafetyError.exit_code
    print(NOTICE, file=sys.stderr)
    sys.stdout.write(pretty(report) if args.format == "json" else render_text(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
