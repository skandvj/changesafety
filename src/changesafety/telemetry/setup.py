"""Turn telemetry and structured logging on for the life of one command."""

import json
import logging
import os
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from urllib.parse import urlsplit

from changesafety import telemetry
from changesafety.errors import InputError

ENV = "CHANGESAFETY_TELEMETRY"


class JsonFormatter(logging.Formatter):
    """One JSON object per line. Free-form arguments and tracebacks are left
    out because they can quote repository content or connection details."""

    def __init__(self, service: str) -> None:
        super().__init__()
        self.service = service

    def format(self, record: logging.LogRecord) -> str:
        doc: dict[str, object] = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(), "service": self.service,
            "event": str(record.msg), **telemetry.log_fields(),
            **getattr(record, "fields", {}),
        }  # fmt: skip
        args = record.args if isinstance(record.args, tuple) else ()
        errors = [a for a in args if isinstance(a, BaseException)]
        if record.exc_info and record.exc_info[1] is not None:
            errors.append(record.exc_info[1])
        if errors:
            doc["error"] = telemetry.error_kind(errors[0])
        return json.dumps(doc, default=str)


class _WarnOnce(logging.Handler):
    """The SDK logs every failed export. Say once that export is failing."""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.said = False

    def emit(self, record: logging.LogRecord) -> None:
        if not self.said:
            self.said = True
            print("changesafety: warning: telemetry export is failing; "
                  "results are unaffected", file=sys.stderr)  # fmt: skip


def _backend(spec: str, service: str) -> telemetry.Backend | None:
    if spec in ("", "off"):
        return None
    mode, _, target = spec.partition(":")
    if mode == "file" and target:
        pass
    elif mode == "otlp":
        if target:
            u = urlsplit(target)
            if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
                raise InputError("telemetry endpoint must be an http(s) URL without credentials")
    else:
        raise InputError("telemetry must be off, file:PATH, otlp, or otlp:http://HOST:4318")
    try:
        from changesafety.telemetry import otel
    except ImportError:
        raise InputError("install the 'telemetry' extra: pip install -e '.[telemetry]'") from None
    if mode == "file":
        try:
            return otel.to_file(service, target)
        except OSError as exc:
            raise InputError(f"cannot open telemetry file: {exc.strerror}") from None
    try:
        return otel.to_otlp(service, target)
    except ImportError:
        raise InputError("install the 'telemetry' extra: pip install -e '.[telemetry]'") from None


def close(backend: telemetry.Backend, limit: float = 5.0) -> bool:
    """Flush in the background so an unreachable collector cannot hold up exit."""
    t = threading.Thread(target=lambda: telemetry.guard(backend.shutdown), daemon=True)
    t.start()
    t.join(limit)
    return not t.is_alive()


@contextmanager
def configured(spec: str | None, service: str, log_format: str | None = None) -> Iterator[None]:
    fmt = log_format or os.environ.get("CHANGESAFETY_LOG_FORMAT", "text")
    if fmt not in ("text", "json"):
        raise InputError("CHANGESAFETY_LOG_FORMAT must be text or json")
    backend = _backend(spec if spec is not None else os.environ.get(ENV, ""), service)
    handler: logging.Handler | None = None
    logger, before = telemetry.log, (telemetry.log.level, telemetry.log.propagate)
    if fmt == "json":
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(JsonFormatter(service))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
    sdk, warn = logging.getLogger("opentelemetry"), _WarnOnce()
    if backend:
        sdk.addHandler(warn)
        sdk.propagate = False
    telemetry.install(backend, events=handler is not None)
    try:
        yield
    finally:
        telemetry.install(None)
        # An abandoned flush stays silenced so it cannot print after we return.
        if backend and close(backend):
            sdk.removeHandler(warn)
            sdk.propagate = True
        if handler:
            logger.removeHandler(handler)
            logger.setLevel(before[0])
            logger.propagate = before[1]
