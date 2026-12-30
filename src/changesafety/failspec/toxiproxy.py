"""Minimal client for the Toxiproxy HTTP API, restricted to loopback."""

import http.client
import json
from typing import Any

from changesafety.errors import ToolError
from changesafety.failspec.contract import Fault


def http_json(port: int, method: str, path: str, body: Any = None,
              timeout: float = 5.0) -> tuple[int, Any]:  # fmt: skip
    """One request to 127.0.0.1. http.client ignores proxy settings and redirects."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        data = None if body is None else json.dumps(body)
        conn.request(method, path, data, {"Content-Type": "application/json"})
        resp = conn.getresponse()
        raw = resp.read(1_000_000)
        try:
            return resp.status, json.loads(raw) if raw else None
        except ValueError:
            return resp.status, None
    finally:
        conn.close()


class Toxiproxy:
    def __init__(self, port: int, aliases: tuple[str, ...]) -> None:
        self.port, self.aliases = port, aliases

    def call(self, method: str, path: str, body: Any = None) -> Any:
        try:
            status, out = http_json(self.port, method, path, body)
        except (OSError, http.client.HTTPException) as exc:
            raise ToolError(f"toxiproxy unavailable: {exc}") from None
        if status >= 300:
            raise ToolError(f"toxiproxy {method} {path} returned {status}")
        return out

    def create(self, name: str, listen: int, upstream: str) -> None:
        self.call("POST", "/proxies", {"name": name, "listen": f"0.0.0.0:{listen}",
                                       "upstream": upstream, "enabled": True})  # fmt: skip

    def _path(self, alias: str) -> str:
        if alias not in self.aliases:
            raise ToolError(f"{alias!r} is not a dependency of this fixture")
        return f"/proxies/{alias}"

    def inject(self, f: Fault) -> None:
        p = self._path(f.target)
        if f.type == "unavailable":
            self.call("POST", p, {"enabled": False})
        elif f.type == "latency":
            self.call("POST", p + "/toxics", {"name": "fault", "type": "latency",
                      "stream": "downstream", "attributes": {"latency": f.latency_ms}})  # fmt: skip
        else:
            # Commands arrive but replies never return: the ambiguous case.
            self.call("POST", p + "/toxics", {"name": "fault", "type": "timeout",
                      "stream": "downstream", "attributes": {"timeout": 0}})  # fmt: skip
        if not self.active(f):
            raise ToolError("toxiproxy did not apply the fault")

    def active(self, f: Fault) -> bool:
        s = self.call("GET", self._path(f.target))
        if f.type == "unavailable":
            return s["enabled"] is False
        return any(t["type"] == f.type for t in s["toxics"])

    def clear(self) -> None:
        self.call("POST", "/reset")
        for a in self.aliases:
            s = self.call("GET", self._path(a))
            if not s["enabled"] or s["toxics"]:
                raise ToolError(f"fault on {a} could not be removed")
