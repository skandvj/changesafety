"""The `summary` command, for local runs and runs held by a coordinator."""

import argparse
import http.client
import ipaddress
import json
import os
import re
import sys
import time
from typing import Any
from urllib.parse import urlsplit

from changesafety.errors import InputError, ToolError
from changesafety.evidence.canonical import pretty
from changesafety.evidence.summary import render_summary, run_summary
from changesafety.policy.approval import ensure_outside
from changesafety.policy.verdict import EXIT_CODES, Verdict
from changesafety.storage.local import LocalStore, default_state_dir


def _fetch(url: str, run_id: str) -> dict[str, Any]:
    token = os.environ.get("CHANGESAFETY_API_TOKEN", "")
    if not token:
        raise InputError("set the CHANGESAFETY_API_TOKEN environment variable")
    if not re.fullmatch(r"run-[0-9a-f]{32}", run_id):
        raise InputError(f"malformed run id {run_id[:80]!r}")
    try:
        u = urlsplit(url)
        host, port = u.hostname or "", u.port
    except ValueError:
        raise InputError("malformed coordinator URL") from None
    if u.scheme not in ("http", "https") or not host:
        raise InputError("coordinator URL must start with http:// or https://")
    if u.scheme == "http":
        try:
            local = host == "localhost" or ipaddress.ip_address(host).is_loopback
        except ValueError:
            local = False
        if not local:
            raise InputError("refusing to send the API token over plain http beyond localhost")
    kind = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
    conn = kind(host, port, timeout=15)  # never follows redirects
    try:
        conn.request("GET", f"{u.path.rstrip('/')}/v1/runs/{run_id}/summary",
                     headers={"Authorization": f"Bearer {token}"})  # fmt: skip
        r = conn.getresponse()
        body = r.read(20_000_000)
    except (OSError, http.client.HTTPException) as exc:
        raise ToolError(f"cannot reach coordinator: {exc}") from None
    finally:
        conn.close()
    if r.status in (401, 404):
        raise InputError("coordinator rejected the token" if r.status == 401 else "unknown run")
    if r.status != 200:
        raise ToolError(f"coordinator answered {r.status}")
    doc: dict[str, Any] = json.loads(body)
    return doc


def run(args: argparse.Namespace) -> int:
    def load() -> dict[str, Any]:
        if args.coordinator:
            return _fetch(args.coordinator, args.run_id)
        store = LocalStore(ensure_outside(args.state_dir or default_state_dir(), args.repo,
                                          "state directory"))  # fmt: skip
        doc = store.get_run(args.run_id)
        return run_summary(doc, store.get_plan(doc["plan_id"]))

    end = time.monotonic() + args.wait if args.wait else None
    last = None
    while True:
        s = load()
        if end is None or s["verdict"] or time.monotonic() >= end:
            break
        p = s["progress"]
        line = f"{p['finished']}/{p['total']} tasks finished"
        if line != last:
            print(line, file=sys.stderr)
            last = line
        time.sleep(1)
    sys.stdout.write(pretty(s) if args.format == "json" else render_summary(s))
    return EXIT_CODES[Verdict(s["verdict"])] if s["verdict"] else 2
