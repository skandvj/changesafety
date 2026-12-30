"""Check every pinned Python package for known vulnerabilities listed on PyPI.

Usage: python scripts/audit_deps.py [LOCK_FILE]

Uses only the standard library. Exits 0 when nothing is known, 1 when PyPI
lists a vulnerability, and 2 when a package could not be checked.
"""

import http.client
import json
import re
import sys
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

LOCK = Path(__file__).parents[1] / "requirements-dev.lock"
PIN = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*)==([A-Za-z0-9.!+_-]+)")


def pins(text: str) -> list[tuple[str, str]]:
    out = []
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        m = PIN.fullmatch(line)
        if not m:
            raise ValueError(f"line {n} is not an exact pin: {line}")
        out.append((m[1], m[2]))
    if not out:
        raise ValueError("no pinned packages found")
    return out


def fetch(name: str, version: str) -> dict:
    url = f"https://pypi.org/pypi/{quote(name)}/{quote(version)}/json"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def check(pin: tuple[str, str], get: Callable[[str, str], dict]) -> tuple[str, list[str]]:
    """Returns ("ok" | "vulnerable" | "unknown", messages)."""
    label = "==".join(pin)
    try:
        found = get(*pin)["vulnerabilities"]
        if not isinstance(found, list):
            raise TypeError("vulnerabilities is not a list")
        live = [v for v in found if not v.get("withdrawn")]
        msgs = [f"{label}: {v['id']} (fixed in {', '.join(v.get('fixed_in') or []) or 'none'})"
                for v in live]  # fmt: skip
    except (
        OSError,
        http.client.HTTPException,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
    ) as exc:
        return "unknown", [f"{label}: could not check ({exc})"]
    return ("vulnerable", msgs) if msgs else ("ok", [])


def audit(text: str, get: Callable[[str, str], dict] = fetch) -> int:
    try:
        todo = pins(text)
    except ValueError as exc:
        print(exc)
        return 2
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda p: check(p, get), todo))
    for _, msgs in results:
        for m in msgs:
            print(m)
    states = [s for s, _ in results]
    bad, unknown = states.count("vulnerable"), states.count("unknown")
    print(f"{len(todo)} packages: {bad} with known vulnerabilities, {unknown} not checked")
    return 1 if bad else 2 if unknown else 0


if __name__ == "__main__":
    sys.exit(audit((Path(sys.argv[1]) if len(sys.argv) > 1 else LOCK).read_text()))
