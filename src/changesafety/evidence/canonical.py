"""Canonical JSON encoding and content digests."""

import dataclasses
import hashlib
import json
from collections.abc import Mapping
from typing import Any

type JSON = Any


def to_jsonable(value: object) -> JSON:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: to_jsonable(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, Mapping):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [to_jsonable(v) for v in value]
    if isinstance(value, set | frozenset):
        return sorted(to_jsonable(v) for v in value)
    if value is None or isinstance(value, str | int | bool):
        return value
    raise TypeError(f"cannot canonicalize {type(value).__name__}")


def canonical_bytes(value: object) -> bytes:
    return json.dumps(
        to_jsonable(value), sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")


def digest(value: object) -> str:
    return "sha256:" + hashlib.sha256(canonical_bytes(value)).hexdigest()


def pretty(value: object) -> str:
    return json.dumps(to_jsonable(value), sort_keys=True, indent=2, ensure_ascii=True) + "\n"
