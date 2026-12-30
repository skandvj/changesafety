import hashlib
import json
import subprocess
import sys

import pytest

from changesafety.errors import InputError
from changesafety.git.adapter import TreeEntry
from changesafety.remote.protocol import is_loopback, pack_source, sha256, unpack_source

DATA = b"print(1)\n"
OID = hashlib.sha1(b"blob %d\0" % len(DATA) + DATA).hexdigest()


def raw(header, body=DATA):
    h = json.dumps(header).encode()
    return len(h).to_bytes(8, "big") + h + body


def test_roundtrip():
    tree = {"a/b.py": TreeEntry("a/b.py", "100755", OID, len(DATA))}
    bundle = pack_source(tree, {OID: DATA})
    assert unpack_source(bundle, sha256(bundle)) == (tree, {OID: DATA})
    with pytest.raises(InputError):
        unpack_source(bundle, sha256(b"other"))


@pytest.mark.parametrize("bundle", [
    b"",
    raw({}),
    raw([["../x", "100644", OID, 9]]),
    raw([["/x", "100644", OID, 9]]),
    raw([[".git/config", "100644", OID, 9]]),
    raw([["x", "120000", OID, 9]]),
    raw([["x", "100644", "0" * 40, 9]]),
    raw([["x", "100644", OID, 99]]),
    raw([["x", "100644", OID, 9]], DATA + b"!"),
    raw([["x", "100644", OID, 9]] * 2, DATA * 2),
    raw([[1, 2, 3, 4]]),
])  # fmt: skip
def test_hostile_bundles(bundle):
    with pytest.raises(InputError):
        unpack_source(bundle, sha256(bundle))


def test_loopback():
    assert is_loopback("127.0.0.1:1")
    assert is_loopback("[::1]:1")
    assert not is_loopback("0.0.0.0:1")
    assert not is_loopback("example.com:1")


def test_worker_needs_no_database_driver():
    code = "import sys, changesafety.remote.command; assert 'psycopg' not in sys.modules"
    subprocess.run([sys.executable, "-c", code], check=True)
