"""HTTP API for the coordinator."""

import hashlib
import hmac
from collections.abc import Callable
from typing import Annotated, Any, Literal

import psycopg
from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from changesafety import telemetry as tel
from changesafety.coordinator.service import Coordinator
from changesafety.errors import ChangeSafetyError, InputError, ToolError
from changesafety.evidence.junit import to_junit
from changesafety.evidence.summary import run_summary
from changesafety.evidence.view import run_view
from changesafety.storage.postgres import Conflict, NotFound


class PlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base: str = Field(max_length=256)
    head: str = Field(max_length=256)
    compare: Literal["direct", "merge-base"] = "direct"


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plan_id: str = Field(max_length=80)
    trust_head: str | None = Field(default=None, max_length=64)


def _error(status: int, kind: str, message: str) -> JSONResponse:
    return JSONResponse({"error": kind, "message": message}, status_code=status)


class _Unauthorized(Exception):
    pass


class _Traced:
    """ASGI middleware: one span per API request. Only the route
    template is recorded, never the raw path, query, headers, or body."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        up = None
        if scope["type"] == "http":
            up = next((tel.parse(v.decode("latin-1")) for k, v in scope["headers"]
                       if k == b"traceparent"), None)  # fmt: skip
        # Clients poll with GET, so reads are traced only when the caller asks.
        if scope["type"] != "http" or not scope["path"].startswith("/v1/") or (
                up is None and scope["method"] != "POST"):  # fmt: skip
            await self.app(scope, receive, send)
            return
        method = scope["method"] if scope["method"] in ("GET", "POST") else "OTHER"
        with tel.span(f"http {method}", up, kind="server", root=up is None) as sp:

            async def reply(msg: Any) -> None:
                if msg["type"] == "http.response.start":
                    route = getattr(scope.get("route"), "path", "unmatched")
                    sp.set(route=route, status=msg["status"])
                    if msg["status"] >= 500:
                        sp.fail("server_error")
                await send(msg)

            await self.app(scope, receive, reply)


def create_app(coord: Coordinator, token: str,
               dispatch: Callable[[], dict[str, int]] | None = None) -> FastAPI:  # fmt: skip
    if len(token) < 16:
        raise InputError("API token must be at least 16 characters")

    def auth(authorization: Annotated[str, Header()] = "") -> None:
        if not hmac.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
            raise _Unauthorized

    app = FastAPI(title="ChangeSafety", docs_url=None, redoc_url=None, openapi_url=None,
                  telemetry={"tracing": False, "metrics": False, "logs": False,
                             "auto_configure": False})  # fmt: skip
    if tel.enabled():
        app.add_middleware(_Traced)
    guard = [Depends(auth)]

    @app.exception_handler(_Unauthorized)
    def unauthorized(_: Request, __: Exception) -> JSONResponse:
        return _error(401, "unauthorized", "missing or invalid bearer token")

    @app.exception_handler(ChangeSafetyError)
    def domain(_: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, ChangeSafetyError)
        status = 500
        if isinstance(exc, NotFound):
            status = 404
        elif isinstance(exc, Conflict):
            status = 409
        elif isinstance(exc, InputError):
            status = 400
        return _error(status, exc.kind, str(exc))

    @app.exception_handler(psycopg.OperationalError)
    def unavailable(_: Request, __: Exception) -> JSONResponse:
        return _error(503, "unavailable", "database unavailable")

    @app.get("/healthz")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/v1/plans", dependencies=guard)
    def create_plan(req: PlanRequest) -> dict[str, Any]:
        return coord.create_plan(req.base, req.head, req.compare)

    @app.get("/v1/plans/{plan_id}", dependencies=guard)
    def get_plan(plan_id: str) -> dict[str, Any]:
        return coord.store.get_plan(plan_id)

    @app.post("/v1/runs", status_code=202, dependencies=guard)
    def submit(
        req: RunRequest, idempotency_key: Annotated[str, Header(min_length=1, max_length=128)]
    ) -> dict[str, str]:
        return {"run_id": coord.submit(req.plan_id, idempotency_key, req.trust_head)}

    @app.get("/v1/runs", dependencies=guard)
    def list_runs(limit: Annotated[int, Query(ge=1, le=200)] = 50) -> list[dict[str, Any]]:
        return coord.store.list_runs(limit)

    @app.get("/v1/runs/{run_id}", dependencies=guard)
    def get_run(run_id: str) -> dict[str, Any]:
        return coord.store.get_run(run_id)

    @app.get("/v1/runs/{run_id}/view", dependencies=guard)
    def view(run_id: str) -> dict[str, Any]:
        run = coord.store.get_run(run_id)
        return run_view(run, coord.store.get_plan(run["plan_id"]),
                        coord.store.timings(run_id))  # fmt: skip

    @app.get("/v1/runs/{run_id}/summary", dependencies=guard)
    def summary(run_id: str) -> dict[str, Any]:
        run = coord.store.get_run(run_id)
        return run_summary(run, coord.store.get_plan(run["plan_id"]),
                           coord.store.timings(run_id))  # fmt: skip

    @app.post("/v1/runs/{run_id}/cancel", dependencies=guard)
    def cancel(run_id: str) -> dict[str, Any]:
        coord.store.cancel(run_id)
        return coord.store.get_run(run_id)

    @app.get("/v1/runs/{run_id}/junit", dependencies=guard)
    def junit(run_id: str) -> Response:
        run = coord.store.get_run(run_id)
        if "verdict" not in run:
            raise Conflict("run has not finished")
        return Response(to_junit(run), media_type="application/xml")

    @app.get("/v1/runs/{run_id}/artifacts/{path:path}", dependencies=guard)
    def artifact(run_id: str, path: str) -> Response:
        run = coord.store.get_run(run_id)
        known = {a["path"]: a["digest"] for t in run["tasks"] for a in t["artifacts"]}
        if path not in known:  # only files named by accepted evidence
            raise NotFound("unknown artifact")
        try:
            data = (coord.cfg.state_dir / "runs" / run_id / path).read_bytes()
        except OSError:
            raise NotFound("artifact file is missing") from None
        if "sha256:" + hashlib.sha256(data).hexdigest() != known[path]:
            raise ToolError("stored artifact does not match its digest")
        return Response(data, media_type="application/octet-stream")

    @app.get("/v1/workers", dependencies=guard)
    def workers() -> list[dict[str, Any]]:
        return coord.store.list_workers()

    @app.post("/v1/workers/{worker_id}/drain", dependencies=guard)
    def drain(worker_id: str) -> dict[str, Any]:
        return {"worker_id": worker_id, "state": "DRAINING",
                "active": coord.store.drain_worker(worker_id)}  # fmt: skip

    @app.get("/v1/metrics", dependencies=guard)
    def metrics() -> dict[str, dict[str, int]]:
        out = coord.store.counts()
        if pool := coord.store.pool_stats():
            out["db_pool"] = pool
        if dispatch:
            out["dispatch"] = dispatch()
        return out

    return app
