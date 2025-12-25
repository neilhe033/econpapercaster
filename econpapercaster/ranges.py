from __future__ import annotations
from dataclasses import dataclass


@dataclass(frozen=True)
class RangeSpec:
    start: int  # inclusive, 1-based
    end: int    # inclusive, 1-based


def _parse_spec(spec: str, max_n: int) -> RangeSpec:
    s = (spec or "").strip()
    if s == "" or s == "0":
        return RangeSpec(1, max_n)

    if ":" in s:
        # "7:" -> 7..max_n
        left, right = s.split(":", 1)
        if right.strip() != "":
            raise ValueError(f'Only "A:" is supported, got "{spec}"')
        a = int(left.strip())
        return RangeSpec(a, max_n)

    if "-" in s:
        a_str, b_str = s.split("-", 1)
        a = int(a_str.strip())
        b = int(b_str.strip())
        return RangeSpec(a, b)

    # single number "N" -> 1..N
    n = int(s)
    return RangeSpec(1, n)


def parse_indices_1based(spec: str, max_n: int) -> list[int]:
    r = _parse_spec(spec, max_n)
    a = max(1, r.start)
    b = min(max_n, r.end)
    if a > b:
        return []
    return list(range(a, b + 1))
