from decimal import Decimal
from typing import Any

from common import ONE_DOLLAR, parse_ts
from dataset import clean_trades
from strategies import buy_no_pnl, buy_yes_pnl

from common import FeeModel
from discovery_common import cents, ratio

HOUR = 3600
EARLY_FRACTION = Decimal("0.10")
EARLY_HOURS = 6
MIN_TRADES = 10
LONGSHOT_MAX = 1500
FAVORITE_MIN = 8500
BUCKETS = (
    ("1-10c", 0, 1000),
    ("10-30c", 1000, 3000),
    ("30-70c", 3000, 7000),
    ("70-90c", 7000, 9000),
    ("90-99c", 9000, 10001),
)


def ceil_fraction(n: int, fraction: Decimal) -> int:
    raw = Decimal(n) * fraction
    whole = int(raw)
    return max(1, whole + (1 if raw > whole else 0))


def vwap(trades: list[list[Any]]) -> int | None:
    if not trades:
        return None
    weight = Decimal(0)
    total = Decimal(0)
    for row in trades:
        count = Decimal(str(row[2]))
        if count <= 0:
            count = Decimal(1)
        weight += count
        total += count * Decimal(int(row[1]))
    return int((total / weight).to_integral_value())


def split_by_count(trades: list[list[Any]]) -> tuple[list[list[Any]], list[list[Any]], list[list[Any]]] | None:
    n = len(trades)
    if n < MIN_TRADES:
        return None
    k = ceil_fraction(n, EARLY_FRACTION)
    if 2 * k >= n:
        return None
    return trades[:k], trades[k : n - k], trades[n - k :]


def split_by_time(trades: list[list[Any]], close_ts: int) -> tuple[list[list[Any]], list[list[Any]], list[list[Any]]] | None:
    if len(trades) < MIN_TRADES:
        return None
    first = trades[0][0]
    early_end = first + EARLY_HOURS * HOUR
    late_start = close_ts - EARLY_HOURS * HOUR
    if late_start <= early_end:
        return None
    early = [t for t in trades if t[0] <= early_end]
    late = [t for t in trades if t[0] >= late_start]
    mid = [t for t in trades if early_end < t[0] < late_start]
    if not early or not late:
        return None
    return early, mid, late


def brier(price: int, yes: int) -> Decimal:
    p = Decimal(price) / Decimal(ONE_DOLLAR)
    return (p - Decimal(yes)) ** 2


def build_rows(
    settled: dict[str, Any],
    tapes: dict[str, list[list[Any]]],
    fees: dict[str, FeeModel],
) -> list[dict[str, Any]]:
    by_ticker = {m["ticker"]: m for m in settled["markets"]}
    rows = []
    for ticker in sorted(tapes):
        market = by_ticker.get(ticker)
        if market is None or market["result"] not in ("yes", "no"):
            continue
        close_ts = parse_ts(market.get("close_time"))
        if close_ts is None:
            continue
        trades = [t for t in clean_trades(tapes[ticker]) if t[0] <= close_ts]
        rows.append(
            {
                "ticker": ticker,
                "event_ticker": market["event_ticker"],
                "series_ticker": market["series_ticker"],
                "category": market["category"] or "Unknown",
                "yes": 1 if market["result"] == "yes" else 0,
                "close_ts": close_ts,
                "open_ts": parse_ts(market.get("open_time")),
                "trades": trades,
                "fee": fees.get(market["series_ticker"], FeeModel.default()),
            }
        )
    return rows


def phase_prices(row: dict[str, Any], splitter: str) -> dict[str, int] | None:
    if splitter == "count":
        parts = split_by_count(row["trades"])
    else:
        parts = split_by_time(row["trades"], row["close_ts"])
    if parts is None:
        return None
    early, mid, late = parts
    out = {"early": vwap(early), "late": vwap(late)}
    mid_price = vwap(mid)
    if mid_price is not None:
        out["mid"] = mid_price
    if any(v is None for v in out.values()):
        return None
    return out


def calibration_table(samples: list[tuple[int, int]]) -> list[dict[str, Any]]:
    out = []
    for name, low, high in BUCKETS:
        members = [(p, y) for p, y in samples if low <= p < high]
        n = len(members)
        item = {"bucket": name, "markets": n}
        if n:
            mean_p = sum(Decimal(p) for p, _ in members) / Decimal(n)
            realized = Decimal(sum(y for _, y in members)) / Decimal(n)
            item["mean_price_cents"] = cents(mean_p)
            item["realized_yes_rate"] = str(realized.quantize(Decimal("0.0001")))
            item["realized_minus_price_cents"] = cents(realized * Decimal(ONE_DOLLAR) - mean_p)
        out.append(item)
    return out


def phase_summary(rows: list[dict[str, Any]], prices: dict[str, dict[str, int]], phase: str) -> dict[str, Any]:
    samples = [(prices[r["ticker"]][phase], r["yes"]) for r in rows if phase in prices.get(r["ticker"], {})]
    n = len(samples)
    if n == 0:
        return {"markets": 0}
    briers = [brier(p, y) for p, y in samples]
    mean_p = sum(Decimal(p) for p, _ in samples) / Decimal(n)
    realized = Decimal(sum(y for _, y in samples)) / Decimal(n)
    longshots = [(p, y) for p, y in samples if p <= LONGSHOT_MAX]
    favorites = [(p, y) for p, y in samples if p >= FAVORITE_MIN]
    return {
        "markets": n,
        "brier_score": str((sum(briers, Decimal(0)) / Decimal(n)).quantize(Decimal("0.00001"))),
        "mean_price_cents": cents(mean_p),
        "realized_yes_rate": str(realized.quantize(Decimal("0.0001"))),
        "mean_abs_calibration_gap_cents": cents(
            sum((abs(Decimal(p) - Decimal(y) * Decimal(ONE_DOLLAR)) for p, y in samples), Decimal(0)) / Decimal(n)
        ),
        "longshot_yes_le_15c": {
            "markets": len(longshots),
            "mean_price_cents": cents(sum(Decimal(p) for p, _ in longshots) / Decimal(len(longshots))) if longshots else None,
            "realized_yes_rate": ratio(sum(y for _, y in longshots), len(longshots)),
        },
        "favorite_yes_ge_85c": {
            "markets": len(favorites),
            "mean_price_cents": cents(sum(Decimal(p) for p, _ in favorites) / Decimal(len(favorites))) if favorites else None,
            "realized_yes_rate": ratio(sum(y for _, y in favorites), len(favorites)),
        },
        "calibration_buckets": calibration_table(samples),
    }


def extreme_trades(rows: list[dict[str, Any]], prices: dict[str, dict[str, int]], phase: str) -> dict[str, Any]:
    fade_longshot = []
    buy_favorite = []
    for r in rows:
        p = prices.get(r["ticker"], {}).get(phase)
        if p is None:
            continue
        base = {"ticker": r["ticker"], "close_ts": r["close_ts"]}
        if p <= LONGSHOT_MAX:
            gross, net = buy_no_pnl(p, r["yes"], r["fee"], maker=False)
            fade_longshot.append(dict(base, gross=gross, net=net))
        if p >= FAVORITE_MIN:
            gross, net = buy_yes_pnl(p, r["yes"], r["fee"], maker=False)
            buy_favorite.append(dict(base, gross=gross, net=net))
    return {
        "fade_early_longshot_buy_no_when_yes_le_15c": summarize(fade_longshot),
        "buy_favorite_yes_when_yes_ge_85c": summarize(buy_favorite),
    }


def summarize(trades: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(trades)
    if n == 0:
        return {"trades": 0, "wins": 0, "net_ev_cents": None, "net_total_cents": "0.00", "win_rate": None}
    wins = sum(1 for t in trades if t["gross"] > 0)
    net_total = sum(t["net"] for t in trades)
    return {
        "trades": n,
        "wins": wins,
        "win_rate": ratio(wins, n),
        "gross_ev_cents": cents(sum(t["gross"] for t in trades) / n),
        "net_ev_cents": cents(net_total / n),
        "net_total_cents": cents(net_total),
        "worst_single_net_cents": cents(min(t["net"] for t in trades)),
    }


def spike_fade(rows: list[dict[str, Any]], prices: dict[str, dict[str, int]], threshold: int = 1500) -> dict[str, Any]:
    trades = []
    for r in rows:
        p = prices.get(r["ticker"], {})
        if "early" not in p or "mid" not in p:
            continue
        move = p["mid"] - p["early"]
        base = {"ticker": r["ticker"], "close_ts": r["close_ts"]}
        if move >= threshold:
            gross, net = buy_no_pnl(p["mid"], r["yes"], r["fee"], maker=False)
            trades.append(dict(base, gross=gross, net=net))
        elif move <= -threshold:
            gross, net = buy_yes_pnl(p["mid"], r["yes"], r["fee"], maker=False)
            trades.append(dict(base, gross=gross, net=net))
    result = summarize(trades)
    result["rule"] = "if mid-life VWAP is 15c or more above early VWAP, buy No at the mid VWAP; if 15c or more below, buy Yes; hold to settlement; taker fees"
    return result


def paired_brier_difference(rows: list[dict[str, Any]], prices: dict[str, dict[str, int]]) -> dict[str, Any]:
    diffs = []
    for r in rows:
        p = prices.get(r["ticker"], {})
        if "early" in p and "late" in p:
            diffs.append(brier(p["early"], r["yes"]) - brier(p["late"], r["yes"]))
    n = len(diffs)
    if n == 0:
        return {"markets": 0}
    mean = sum(diffs, Decimal(0)) / Decimal(n)
    var = sum(((d - mean) ** 2 for d in diffs), Decimal(0)) / Decimal(n - 1) if n > 1 else Decimal(0)
    se = (var / Decimal(n)).sqrt() if n > 1 else None
    return {
        "markets": n,
        "mean_early_minus_late_brier": str(mean.quantize(Decimal("0.00001"))),
        "standard_error": None if se is None else str(se.quantize(Decimal("0.00001"))),
        "t_stat": None if not se else str((mean / se).quantize(Decimal("0.01"))),
        "early_worse_than_late_markets": sum(1 for d in diffs if d > 0),
        "late_worse_than_early_markets": sum(1 for d in diffs if d < 0),
    }


def analyze_splitter(rows: list[dict[str, Any]], splitter: str) -> dict[str, Any]:
    prices = {}
    for r in rows:
        p = phase_prices(r, splitter)
        if p is not None:
            prices[r["ticker"]] = p
    eligible = [r for r in rows if r["ticker"] in prices]
    phases = ("early", "mid", "late")
    by_category = []
    for category in sorted({r["category"] for r in eligible}):
        members = [r for r in eligible if r["category"] == category]
        item = {"category": category, "markets": len(members)}
        for phase in phases:
            summary = phase_summary(members, prices, phase)
            item[f"{phase}_brier"] = summary.get("brier_score")
        by_category.append(item)
    return {
        "definition": (
            "early = first 10% of trades (rounded up), late = last 10% of trades, mid = trades in between; markets need at least 10 trades"
            if splitter == "count"
            else "early = trades within 6 hours after the first trade, late = trades within 6 hours before close, mid = trades in between; windows must not overlap and markets need at least 10 trades"
        ),
        "eligible_markets": len(eligible),
        "phases": {phase: phase_summary(eligible, prices, phase) for phase in phases},
        "paired_early_vs_late_brier": paired_brier_difference(eligible, prices),
        "extreme_price_trades": {phase: extreme_trades(eligible, prices, phase) for phase in phases},
        "fade_early_spike_at_mid": spike_fade(eligible, prices),
        "by_category": by_category,
    }


def run(settled: dict[str, Any], tapes: dict[str, list[list[Any]]], fees: dict[str, FeeModel]) -> dict[str, Any]:
    rows = build_rows(settled, tapes, fees)
    return {
        "experiment": "launch_mispricing",
        "taped_markets": len(rows),
        "price_basis": "contract-weighted average yes trade price (VWAP) within each life phase; trade prints, not executable asks",
        "count_split": analyze_splitter(rows, "count"),
        "time_split": analyze_splitter(rows, "time"),
    }
