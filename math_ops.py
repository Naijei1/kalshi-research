from decimal import ROUND_CEILING, Decimal
from typing import Iterable, Sequence

from models import ONE_DOLLAR, Event, Market, SeriesInfo

TAKER_RATE = Decimal("0.07")
MAKER_RATE = Decimal("0.0175")
COMBO_MAKER_RATE = Decimal("0.035")
MICRO_PER_DOLLAR = Decimal(1000000)
MICRO_PER_CENTICENT = 100
SPORTS_CATEGORY = "sports"


def ceil_div(numerator: int, denominator: int) -> int:
    return -(-numerator // denominator)


def fee_micro_dollars(rate: Decimal, multiplier: Decimal, contracts: int, price: int) -> int:
    if contracts < 0:
        raise ValueError("contracts must be non-negative")
    if price < 0 or price > ONE_DOLLAR:
        raise ValueError("price out of range")
    raw = rate * multiplier * Decimal(contracts) * Decimal(price) * Decimal(ONE_DOLLAR - price)
    raw_micro = raw * MICRO_PER_DOLLAR / Decimal(ONE_DOLLAR * ONE_DOLLAR)
    return int(raw_micro.to_integral_value(rounding=ROUND_CEILING))


def round_up_to_centicent(micro: int) -> int:
    return ceil_div(micro, MICRO_PER_CENTICENT) * MICRO_PER_CENTICENT


def taker_fee_micro(schedule_type: str, multiplier: Decimal, contracts: int, price: int) -> int:
    return round_up_to_centicent(fee_micro_dollars(TAKER_RATE, multiplier, contracts, price))


def maker_fee_micro(schedule_type: str, multiplier: Decimal, contracts: int, price: int) -> int:
    if schedule_type == "quadratic_with_maker_fees":
        rate = MAKER_RATE
    elif schedule_type == "quadratic_with_combo_maker_fees":
        rate = COMBO_MAKER_RATE
    else:
        return 0
    return round_up_to_centicent(fee_micro_dollars(rate, multiplier, contracts, price))


def spread(bid: int | None, ask: int | None) -> int | None:
    if bid is None or ask is None:
        return None
    return ask - bid


def midpoint(bid: int | None, ask: int | None) -> Decimal | None:
    if bid is None or ask is None:
        return None
    return Decimal(bid + ask) / Decimal(2)


def is_quoted(bid: int | None, ask: int | None) -> bool:
    if bid is None or ask is None:
        return False
    return bid > 0 and ask < ONE_DOLLAR and ask > bid


def median(values: Sequence[int]) -> Decimal | None:
    if not values:
        return None
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2 == 1:
        return Decimal(ordered[mid])
    return Decimal(ordered[mid - 1] + ordered[mid]) / Decimal(2)


def units_to_cents(units: int | Decimal | None) -> Decimal | None:
    if units is None:
        return None
    return Decimal(units) / Decimal(100)


def micro_to_cents(micro: int) -> Decimal:
    return Decimal(micro) / Decimal(10000)


def is_sports(event: Event, series: SeriesInfo | None) -> bool:
    names = [event.category]
    if series is not None:
        names.append(series.category)
        names.extend(series.categories)
    if any(n.strip().lower() == SPORTS_CATEGORY for n in names):
        return True
    return event.series_ticker.upper().startswith("KXMVE") or event.event_ticker.upper().startswith(
        "KXMVE"
    )


def is_range_partition(markets: Sequence[Market]) -> bool:
    if len(markets) < 2:
        return False
    kinds = [m.strike_type for m in markets]
    lowers = [m for m in markets if m.strike_type in ("less", "less_or_equal")]
    uppers = [m for m in markets if m.strike_type in ("greater", "greater_or_equal")]
    betweens = [m for m in markets if m.strike_type == "between"]
    if len(lowers) != 1 or len(uppers) != 1:
        return False
    if len(lowers) + len(uppers) + len(betweens) != len(kinds):
        return False
    spans = []
    for m in betweens:
        if m.floor_strike is None or m.cap_strike is None:
            return False
        spans.append((m.floor_strike, m.cap_strike))
    spans.sort()
    for i in range(1, len(spans)):
        if spans[i][0] <= spans[i - 1][1]:
            return False
    return True


def sum_defined(values: Iterable[int | None]) -> int | None:
    total = 0
    for v in values:
        if v is None:
            return None
        total += v
    return total


