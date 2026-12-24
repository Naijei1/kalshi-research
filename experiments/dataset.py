from decimal import Decimal
from typing import Any

from common import FeeModel, parse_ts

HOUR = 3600
REFERENCE_LOOKBACK = 24 * HOUR
MIN_REFERENCE_GAP = 1 * HOUR
SHORT_LIFE_FRACTION_DIVISOR = 2


def reference_ts(market: dict[str, Any]) -> int | None:
    close_ts = parse_ts(market.get("close_time"))
    if close_ts is None:
        return None
    open_ts = parse_ts(market.get("open_time"))
    lookback = REFERENCE_LOOKBACK
    if open_ts is not None and close_ts - open_ts < 2 * REFERENCE_LOOKBACK:
        lookback = max(MIN_REFERENCE_GAP, (close_ts - open_ts) // SHORT_LIFE_FRACTION_DIVISOR)
    return close_ts - lookback


def clean_trades(rows: list[list[Any]]) -> list[list[Any]]:
    cleaned = [r for r in rows if not r[4] and 0 < int(r[1]) < 10000]
    cleaned.sort(key=lambda r: (r[0], int(r[1])))
    return cleaned


def last_trade_at_or_before(trades: list[list[Any]], ts: int) -> list[Any] | None:
    found = None
    for row in trades:
        if row[0] <= ts:
            found = row
        else:
            break
    return found


def build_dataset(
    settled: dict[str, Any],
    tapes: dict[str, Any],
    fees: dict[str, FeeModel],
) -> list[dict[str, Any]]:
    by_ticker = {m["ticker"]: m for m in settled["markets"]}
    out: list[dict[str, Any]] = []
    for ticker in sorted(tapes["tapes"]):
        market = by_ticker.get(ticker)
        if market is None or market["result"] not in ("yes", "no"):
            continue
        close_ts = parse_ts(market["close_time"])
        ref_ts = reference_ts(market)
        if close_ts is None or ref_ts is None:
            continue
        trades = clean_trades(tapes["tapes"][ticker])
        before_close = [t for t in trades if t[0] <= close_ts]
        ref = last_trade_at_or_before(before_close, ref_ts)
        fee = fees.get(market["series_ticker"], FeeModel.default())
        out.append(
            {
                "ticker": ticker,
                "event_ticker": market["event_ticker"],
                "series_ticker": market["series_ticker"],
                "category": market["category"] or "Unknown",
                "title": market["title"],
                "result": market["result"],
                "yes": 1 if market["result"] == "yes" else 0,
                "volume": Decimal(market["volume"]),
                "close_ts": close_ts,
                "reference_ts": ref_ts,
                "reference_price": None if ref is None else int(ref[1]),
                "reference_trade_ts": None if ref is None else int(ref[0]),
                "trades": before_close,
                "fee": fee,
            }
        )
    return out


def priced_rows(dataset: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [d for d in dataset if d["reference_price"] is not None]
