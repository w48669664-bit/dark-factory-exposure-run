"""Immutable ordering keys. Only the keys normalize spellings."""
import re
from functools import lru_cache

ECOSYSTEMS = ("plain", "wren", "heron", "crane")
NUMBER = r"(?:0|[1-9][0-9]{0,8})"
TRIPLE = rf"({NUMBER})\.({NUMBER})\.({NUMBER})"
IDS = r"[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*"
PATTERNS = {
    "plain": re.compile(TRIPLE),
    "wren": re.compile(rf"{TRIPLE}(?:-({IDS}))?(?:\+{IDS})?"),
    "heron": re.compile(rf"(?:({NUMBER})!)?({NUMBER}(?:\.{NUMBER}){{0,4}})(?:(a|b|rc|\.post|\.dev)({NUMBER}))?"),
    "crane": re.compile(rf"(?:({NUMBER}):)?([0-9][0-9A-Za-z.+~]*)(?:-([0-9A-Za-z.+~]+))?"),
}


def crane_part(part):
    # Explicit end markers put ~ before a missing run and letters after it.
    ranks = {"~": -1, ".": 128, "+": 129}
    result = []
    for letters, digits in re.findall(r"([^0-9]*)([0-9]*)", part):
        if len(digits) > 9:
            raise ValueError("digit run too long")
        run = tuple(ranks.get(ch, ord(ch)) for ch in letters) + (0,)
        result.append((run, int(digits or 0)))
    return tuple(result)


@lru_cache(maxsize=16384)
def version_key(value, eco):
    match = PATTERNS[eco].fullmatch(value)
    if not match:
        raise ValueError("invalid version")
    parts = match.groups()
    if eco == "plain":
        return tuple(map(int, parts))
    if eco == "wren":
        pre = parts[3]
        ids = []
        for item in pre.split(".") if pre else ():
            if item.isdigit():
                if not re.fullmatch(NUMBER, item):
                    raise ValueError("invalid prerelease number")
                ids.append((1, int(item)))
            else:
                ids.append((0, item))
        return tuple(map(int, parts[:3])), pre is None, tuple(ids)
    if eco == "heron":
        epoch, release, suffix, number = parts
        components = tuple(map(int, release.split(".")))
        rank = (".dev", "a", "b", "rc", None, ".post").index(suffix)
        return int(epoch or 0), components + (0,) * (5 - len(components)), rank, int(number or 0)
    epoch, upstream, revision = parts
    return int(epoch or 0), crane_part(upstream), crane_part(revision or "0")
