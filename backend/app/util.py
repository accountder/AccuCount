"""金额换算与会计期间工具。

金额在库内一律为整数「分」。
"""
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

# 金额上限：留出安全余量，保证换算成分后仍是 SQLite 有符号 64 位整数。
MAX_SAFE_CENTS = 9_000_000_000_000_000_000
MAX_SAFE_YUAN = Decimal("90000000000000000")


def to_cents(value) -> int:
    """把 123.45 / '123.45' / Decimal 转成 12345 分。空值返回 0。

    非法格式、NaN/Infinity 或换算后超出 64 位整数安全范围时抛出 ValueError，
    由调用方转为业务错误，避免底层 decimal.InvalidOperation 冒泡成 HTTP 500。
    """
    if value is None or value == "":
        return 0
    if isinstance(value, bool):
        raise ValueError(f"金额格式不正确：{value}")
    if isinstance(value, int):
        if abs(value) > MAX_SAFE_CENTS // 100:
            raise ValueError(f"金额超出系统支持范围：{value}")
        return value * 100
    try:
        d = Decimal(str(value))
        if not d.is_finite() or abs(d) > MAX_SAFE_YUAN:
            raise ValueError(f"金额格式不正确或超出范围：{value}")
        cents = int(d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) * 100)
    except InvalidOperation:
        raise ValueError(f"金额格式不正确或超出范围：{value}")
    if abs(cents) > MAX_SAFE_CENTS:
        raise ValueError(f"金额超出系统支持范围：{value}")
    return cents


def from_cents(cents) -> float:
    if not cents:
        return 0.0
    return float(Decimal(int(cents)) / Decimal(100))


def money_str(cents) -> str:
    return f"{Decimal(int(cents or 0)) / Decimal(100):,.2f}"


def period_of(d) -> str:
    if isinstance(d, str):
        d = date.fromisoformat(d[:10])
    return f"{d.year:04d}-{d.month:02d}"


def period_to_date(code: str, end: bool = True) -> date:
    y, m = int(code[:4]), int(code[5:7])
    if end:
        nm_y, nm_m = (y + 1, 1) if m == 12 else (y, m + 1)
        from datetime import timedelta

        return date(nm_y, nm_m, 1) - timedelta(days=1)
    return date(y, m, 1)


def period_add(code: str, n: int) -> str:
    y, m = int(code[:4]), int(code[5:7])
    total = y * 12 + (m - 1) + n
    return f"{total // 12:04d}-{total % 12 + 1:02d}"


def year_of(code: str) -> int:
    return int(code[:4])


def year_periods(year: int):
    return [f"{year:04d}-{m:02d}" for m in range(1, 13)]


def period_range(start: str, end: str):
    out, cur = [], start
    while cur <= end:
        out.append(cur)
        cur = period_add(cur, 1)
    return out
