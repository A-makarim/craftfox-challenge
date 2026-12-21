"""Exact money helpers. Money is int cents; quantities are Decimal. No floats anywhere."""
from __future__ import annotations

import re
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP

_NUM = re.compile(r"^-?\d{1,3}(?:([.,])\d{3})*(?:([.,])\d+)?$|^-?\d+(?:[.,]\d+)?$")


def rhu(x: Decimal | int) -> int:
    """Round half-up to an integer."""
    return int(Decimal(x).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def ceil_int(x: Decimal | int) -> int:
    return int(Decimal(x).to_integral_value(rounding=ROUND_CEILING))


def ceil_div(a: int, b: int) -> int:
    """Integer ceiling division for non-negative a, positive b."""
    return -(-a // b)


def parse_locale_number(raw: str, market: str) -> Decimal:
    """Parse DE ('1.295,00', '1,44') and UK ('1,580.00', '2.88') numbers exactly.

    Both separators present: the right-most is the decimal mark. One separator type:
    a single group of exactly 3 digits after it (or several groups) means thousands;
    otherwise DE reads ',' and UK reads '.' as the decimal mark.
    Malformed input (double signs, bad grouping, non-finite) raises ValueError.
    """
    s = raw.strip().replace("\u00a0", "").replace(" ", "")
    if not _NUM.match(s):
        raise ValueError(f"malformed number: {raw!r}")
    neg = s.startswith("-")
    s = s.lstrip("-")
    has_c, has_d = "," in s, "." in s
    dec: str | None
    if has_c and has_d:
        dec = "," if s.rfind(",") > s.rfind(".") else "."
        if s.count(dec) != 1:
            raise ValueError(f"malformed number: {raw!r}")
    elif has_c or has_d:
        sep = "," if has_c else "."
        groups = s.split(sep)
        thousands_like = len(groups) > 2 or len(groups[1]) == 3
        native = "," if market == "DE" else "."
        if len(groups) > 2:
            if any(len(group) != 3 for group in groups[1:]):
                raise ValueError(f"malformed grouping: {raw!r}")
            dec = None
        elif sep == native:
            dec = sep
        else:
            dec = None if thousands_like else sep
    else:
        dec = None
    for t in {",", "."} - ({dec} if dec else set()):
        s = s.replace(t, "")
    if dec:
        s = s.replace(dec, ".")
    v = Decimal(s)
    if not v.is_finite():
        raise ValueError(f"non-finite number: {raw!r}")
    return -v if neg else v


def to_cents(raw: str, market: str) -> int:
    return rhu(parse_locale_number(raw, market) * 100)
