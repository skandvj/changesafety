"""Sets of tests that stay small for both a handful and hundreds of thousands of tests."""

SPARSE = 64


class Not:
    __slots__ = ("m",)

    def __init__(self, m):
        self.m = m


class Bits:
    """Immutable set of small integers. Sparse sets keep a frozenset, dense ones an int bitmask."""
    __slots__ = ("s", "i")

    def __init__(self, s=None, i=0):
        self.s, self.i = s, i

    @staticmethod
    def of(xs):
        xs = xs if isinstance(xs, frozenset) else frozenset(xs)
        if not xs:
            return ZERO
        if len(xs) <= SPARSE:
            return Bits(xs)
        return Bits(None, _pack(xs))

    @staticmethod
    def full(n):
        return Bits(None, (1 << n) - 1) if n else ZERO

    def int(self):
        return self.i if self.s is None else _pack(self.s)

    def __iter__(self):
        if self.s is not None:
            return iter(self.s)
        return _unpack(self.i)

    def __len__(self):
        return len(self.s) if self.s is not None else self.i.bit_count()

    def __bool__(self):
        return self.s is not None or self.i != 0

    def __contains__(self, k):
        return k in self.s if self.s is not None else bool(self.i >> k & 1)

    def __hash__(self):
        return hash(self.s) if self.s is not None else hash(self.i)

    def __eq__(self, o):
        if isinstance(o, int):
            return not self and o == 0
        if self.s is not None and o.s is not None:
            return self.s == o.s
        return self.int() == o.int()

    def __or__(self, o):
        if not o:
            return self
        if not self:
            return o
        if self.s is not None and o.s is not None:
            return Bits.of(self.s | o.s)
        return Bits(None, self.int() | o.int())

    def __ror__(self, o):
        return self

    def __invert__(self):
        return Not(self)

    def __and__(self, o):
        if o.__class__ is Not:
            o = o.m
            if not o or not self:
                return self
            if self.s is not None:
                return Bits.of(frozenset(k for k in self.s if k not in o))
            return _dense(self.i & ~o.int())
        if not o or not self:
            return ZERO
        if self.s is not None:
            if o.s is not None:
                return Bits.of(self.s & o.s)
            return Bits.of(frozenset(k for k in self.s if o.i >> k & 1))
        if o.s is not None:
            return o & self
        return _dense(self.i & o.i)

    def __rand__(self, o):
        return ZERO

    def first(self):
        if not self:
            return ZERO
        k = min(self.s) if self.s is not None else (self.i & -self.i).bit_length() - 1
        return Bits(frozenset((k,)))


ZERO = Bits(None, 0)


def _dense(i):
    return Bits(None, i) if i else ZERO


def _pack(xs):
    buf = bytearray(max(xs) // 8 + 1)
    for k in xs:
        buf[k >> 3] |= 1 << (k & 7)
    return int.from_bytes(buf, "little")


def _unpack(i):
    b = i.to_bytes((i.bit_length() + 7) // 8, "little")
    for n, byte in enumerate(b):
        while byte:
            low = byte & -byte
            yield n * 8 + low.bit_length() - 1
            byte ^= low


def union(ms):
    ms = [m for m in ms if m]
    if not ms:
        return ZERO
    if len(ms) == 1:
        return ms[0]
    small = set()
    big = []
    for m in ms:
        if m.s is not None:
            small |= m.s
        else:
            big.append(m.i)
    if not big and len(small) <= SPARSE:
        return Bits(frozenset(small))
    if small:
        big.append(_pack(small))
    while len(big) > 1:
        big = [a | b for a, b in zip(big[::2], big[1::2])] + (big[-1:] if len(big) % 2 else [])
    return Bits(None, big[0])
