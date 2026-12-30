"""Limits, encoding, and transport rules shared by both ends of the protocol."""

import hashlib
import ipaddress
import json
import re
from collections.abc import Mapping
from typing import Any

import grpc as _grpc

from changesafety.errors import InputError
from changesafety.evidence.canonical import canonical_bytes
from changesafety.executors.checkout import MAX_CHECKOUT_BYTES
from changesafety.git.adapter import TreeEntry, decode_path
from changesafety.limits import DEFAULT_LIMITS
from changesafety.remote import worker_pb2, worker_pb2_grpc

# The generated bindings and grpcio ship without type information.
grpc: Any = _grpc
pb: Any = worker_pb2
rpc: Any = worker_pb2_grpc

CHUNK = 256 * 1024
MAX_MESSAGE = 16 * 1024 * 1024
MAX_DEADLINE = 600.0
MAX_ARTIFACT = 50_000_000
MAX_ATTEMPT_BYTES = 100_000_000
MAX_ARTIFACTS = 8
MAX_CONCURRENCY = 32
MAX_HEADER = 64 * 1024 * 1024
MAX_BUNDLE = MAX_CHECKOUT_BYTES + MAX_HEADER + 8

OPTIONS = [
    ("grpc.max_receive_message_length", MAX_MESSAGE),
    ("grpc.max_send_message_length", MAX_MESSAGE),
    ("grpc.so_reuseport", 0),
]

ARTIFACT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
LABEL = re.compile(r"[\x21-\x7e]{1,200}")
_OID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")

RETRYABLE = frozenset({grpc.StatusCode.UNAVAILABLE, grpc.StatusCode.DEADLINE_EXCEEDED,
                       grpc.StatusCode.ABORTED})  # fmt: skip


def sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def is_loopback(address: str) -> bool:
    host = address.rpartition(":")[0].strip("[]")
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def require_tls_off_host(address: str, tls: bool) -> None:
    if not tls and not is_loopback(address):
        raise InputError(f"refusing unencrypted gRPC on {address}; configure TLS")


# -- source bundles --------------------------------------------------------
# 8-byte big-endian header length, canonical JSON header, then blob bytes in
# header order. No archive format, so there are no links or modes to smuggle.


def pack_source(tree: Mapping[str, TreeEntry], blobs: Mapping[str, bytes]) -> bytes:
    entries = [tree[p] for p in sorted(tree)]
    header = canonical_bytes([[e.path, e.mode, e.oid, e.size] for e in entries])
    if len(header) > MAX_HEADER:
        raise InputError("source index exceeds the size limit")
    return b"".join([len(header).to_bytes(8, "big"), header, *(blobs[e.oid] for e in entries)])


def unpack_source(data: bytes, expected: str) -> tuple[dict[str, TreeEntry], dict[str, bytes]]:
    if len(data) > MAX_BUNDLE or sha256(data) != expected:
        raise InputError("source bundle does not match its digest")
    n = int.from_bytes(data[:8], "big")
    if len(data) < 8 + n or n > MAX_HEADER:
        raise InputError("malformed source bundle")
    tree: dict[str, TreeEntry] = {}
    blobs: dict[str, bytes] = {}
    pos = 8 + n
    try:
        header = json.loads(data[8:pos])
        if not isinstance(header, list) or len(header) > DEFAULT_LIMITS.max_tree_entries:
            raise InputError("malformed source bundle")
        for path, mode, oid, size in header:
            e = TreeEntry(decode_path(path.encode()), mode, oid, size)
            if (not e.is_regular or not _OID.fullmatch(oid) or type(size) is not int
                    or size < 0 or path in tree or pos + size > len(data)):  # fmt: skip
                raise InputError(f"invalid source entry {path!r}")
            blob = data[pos : pos + size]
            pos += size
            algo = "sha1" if len(oid) == 40 else "sha256"
            if hashlib.new(algo, b"blob %d\0" % size + blob).hexdigest() != oid:
                raise InputError(f"source content for {path!r} does not match its object id")
            tree[path], blobs[oid] = e, blob
    except (ValueError, TypeError, AttributeError):
        raise InputError("malformed source bundle") from None
    if pos != len(data):
        raise InputError("trailing bytes in source bundle")
    return tree, blobs


def chunks(data: bytes) -> list[bytes]:
    return [data[i : i + CHUNK] for i in range(0, len(data), CHUNK)]
