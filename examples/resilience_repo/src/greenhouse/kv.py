"""Just enough of the Redis protocol for this example."""

import os
import socket


class Unavailable(Exception):
    pass


def command(dep, *args, timeout=0.2):
    host, port = os.environ[f"{dep.upper()}_ADDR"].split(":")
    parts = [str(a).encode() for a in args]
    msg = b"*%d\r\n" % len(parts) + b"".join(b"$%d\r\n%s\r\n" % (len(p), p) for p in parts)
    try:
        with socket.create_connection((host, int(port)), timeout) as s:
            s.sendall(msg)
            f = s.makefile("rb")
            line = f.readline()
            if not line:
                raise Unavailable(f"{dep} closed the connection")
            kind, rest = line[:1], line[1:-2].decode()
            if kind == b"$":
                return None if rest == "-1" else f.read(int(rest) + 2)[:-2].decode()
            if kind == b":":
                return int(rest)
            if kind == b"-":
                raise Unavailable(rest)
            return rest
    except OSError as exc:
        raise Unavailable(f"{dep}: {exc}") from None
