"""Repository-relative path validation and glob matching.

Glob semantics (case-sensitive, whole-path match):
  *   any run of characters inside one segment
  ?   exactly one character inside one segment
  **  as a whole segment: zero or more segments. A trailing `dir/**` matches
      everything below `dir` but not `dir` itself.
"""

from functools import cache

from changesafety.errors import ConfigError
from changesafety.limits import DEFAULT_LIMITS, Limits

_FORBIDDEN = set("[]{}!\\")


def validate_rel_path(value: str, what: str, limits: Limits = DEFAULT_LIMITS) -> str:
    if not value or len(value) > limits.max_pattern_length:
        raise ConfigError(f"{what}: empty or too long: {value[:80]!r}")
    if any(ord(c) < 0x20 or ord(c) == 0x7F or 0xD800 <= ord(c) <= 0xDFFF for c in value):
        raise ConfigError(f"{what}: unsupported characters in {value!r}")
    if "\\" in value or value.startswith(("/", "~")) or ":" in value.split("/")[0]:
        raise ConfigError(f"{what}: must be a relative POSIX path: {value!r}")
    for part in value.split("/"):
        if part in ("", ".", "..") or part.lower() == ".git":
            raise ConfigError(f"{what}: path is not canonical or escapes the root: {value!r}")
    return value


def validate_pattern(value: str, what: str, limits: Limits = DEFAULT_LIMITS) -> str:
    validate_rel_path(value, what, limits)
    if _FORBIDDEN & set(value):
        raise ConfigError(f"{what}: unsupported glob syntax in {value!r}")
    for part in value.split("/"):
        if "**" in part and part != "**":
            raise ConfigError(f"{what}: '**' must be a whole path segment in {value!r}")
    return value


def _segment_match(pattern: str, text: str) -> bool:
    """Greedy wildcard match with single backtrack point: O(len(p) * len(t))."""
    p = t = 0
    star, mark = -1, 0
    while t < len(text):
        if p < len(pattern) and pattern[p] in ("?", text[t]) and pattern[p] != "*":
            p += 1
            t += 1
        elif p < len(pattern) and pattern[p] == "*":
            star, mark = p, t
            p += 1
        elif star >= 0:
            mark += 1
            p, t = star + 1, mark
        else:
            return False
    return all(c == "*" for c in pattern[p:])


@cache
def matches(pattern: str, path: str) -> bool:
    if "*" not in pattern and "?" not in pattern:
        return pattern == path
    pats, segs = pattern.split("/"), path.split("/")
    # reach[j]: the pattern prefix consumed so far can match the first j segments.
    reach = [True] + [False] * len(segs)
    for i, pat in enumerate(pats):
        nxt = [False] * (len(segs) + 1)
        if pat == "**":
            trailing = i == len(pats) - 1
            for j in range(len(segs) + 1):
                carried = j > 0 and (nxt[j - 1] or reach[j - 1])
                nxt[j] = carried or (reach[j] and not trailing)
        else:
            for j, seg in enumerate(segs):
                if reach[j] and _segment_match(pat, seg):
                    nxt[j + 1] = True
        reach = nxt
        if not any(reach):
            return False
    return reach[-1]


def matching(patterns: tuple[str, ...], path: str) -> list[str]:
    return [p for p in patterns if matches(p, path)]


def under(root: str, path: str) -> str | None:
    """Return `path` relative to `root`, or None when it lies outside."""
    if root == ".":
        return path
    return path[len(root) + 1 :] if path.startswith(root + "/") else None
