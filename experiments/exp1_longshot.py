from decimal import Decimal
from typing import Any

from common import mean_decimal, ratio_str, units_to_cents_str
from dataset import priced_rows
from strategies import buy_no_pnl, buy_yes_pnl, summarize_trades

BUCKETS = (
    ("1-5c", 100, 500),
    ("5-10c", 500, 1000),
    ("10-20c", 1000, 2000),
    ("20-30c", 2000, 3000),
    ("30-40c", 3000, 4000),
    ("40-50c", 4000, 5000),
    ("50-60c", 5000, 6000),
    ("60-70c", 6000, 7000),
    ("70-80c", 7000, 8000),
    ("80-90c", 8000, 9000),
    ("90-95c", 9000, 9500),
    ("95-99c", 9500, 9901),
)
LONGSHOT_LOW = 100
LONGSHOT_HIGH = 1000
FAVORITE_LOW = 9000
FAVORITE_HIGH = 9901


def bucket_for(price: int) -> str | None:
    for name, low, high in BUCKETS:
        if low <= price < high:
            return name
    return None


def calibration(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for name, low, high in BUCKETS:
        members = [r for r in rows if low <= r["reference_price"] < high]
        wins = sum(r["yes"] for r in members)
        implied = mean_decimal([r["reference_price"] for r in members])
        realized = None if not members else ratio_str(wins, len(members))
        gap = None
        if members and implied is not None:
            gap = units_to_cents_str(implied - (Decimal(wins) * 10000) / Decimal(len(members)))
        out.append(
            {
                "bucket": name,
                "markets": len(members),
                "yes_settled": wins,
                "mean_implied_cents": units_to_cents_str(implied),
                "realized_yes_rate": realized,
                "implied_minus_realized_cents": gap,
            }
        )
    return out


def longshot_no_trades(rows: list[dict[str, Any]], maker: bool) -> list[dict[str, Any]]:
    trades = []
    for r in rows:
        p = r["reference_price"]
        if LONGSHOT_LOW <= p < LONGSHOT_HIGH:
            gross, net = buy_no_pnl(p, r["yes"], r["fee"], maker)
            trades.append({"ticker": r["ticker"], "close_ts": r["close_ts"], "gross": gross, "net": net, "category": r["category"], "price": p})
    return trades


def favorite_yes_trades(rows: list[dict[str, Any]], maker: bool) -> list[dict[str, Any]]:
    trades = []
    for r in rows:
        p = r["reference_price"]
        if FAVORITE_LOW <= p < FAVORITE_HIGH:
            gross, net = buy_yes_pnl(p, r["yes"], r["fee"], maker)
            trades.append({"ticker": r["ticker"], "close_ts": r["close_ts"], "gross": gross, "net": net, "category": r["category"], "price": p})
    return trades


def examples(trades: list[dict[str, Any]], limit: int = 6) -> list[dict[str, Any]]:
    ordered = sorted(trades, key=lambda t: (t["net"], t["ticker"]))
    picks = ordered[: limit // 2] + ordered[-(limit - limit // 2):] if ordered else []
    seen = set()
    out = []
    for t in picks:
        if t["ticker"] in seen:
            continue
        seen.add(t["ticker"])
        out.append(
            {
                "ticker": t["ticker"],
                "category": t["category"],
                "yes_price_cents": units_to_cents_str(t["price"]),
                "gross_cents": units_to_cents_str(t["gross"]),
                "net_cents": units_to_cents_str(t["net"]),
            }
        )
    return out


def run(dataset: list[dict[str, Any]]) -> dict[str, Any]:
    rows = priced_rows(dataset)
    ls_taker = longshot_no_trades(rows, maker=False)
    ls_maker = longshot_no_trades(rows, maker=True)
    fav_taker = favorite_yes_trades(rows, maker=False)
    fav_maker = favorite_yes_trades(rows, maker=True)
    by_category = {}
    for category in sorted({t["category"] for t in ls_taker}):
        by_category[category] = summarize_trades([t for t in ls_taker if t["category"] == category])
    return {
        "experiment": "exp1_longshot",
        "title": "Longshot tax / penny-No harvester",
        "sample_markets_with_tapes": len(dataset),
        "sample_with_reference_price": len(rows),
        "reference_rule": "last non-block trade at or before close-24h, or close minus half the market lifetime when lifetime < 48h (minimum 1h)",
        "calibration": calibration(rows),
        "buy_no_on_1_to_10c_longshots": {
            "taker": summarize_trades(ls_taker),
            "maker": summarize_trades(ls_maker),
            "by_category_taker": by_category,
            "examples": examples(ls_taker),
        },
        "buy_yes_on_90_to_99c_favorites": {
            "taker": summarize_trades(fav_taker),
            "maker": summarize_trades(fav_maker),
            "examples": examples(fav_taker),
        },
    }
