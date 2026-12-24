from typing import Any

from decimal import Decimal
from common import mean_decimal, ratio_str, units_to_cents_str
from dataset import priced_rows
from strategies import buy_no_pnl, buy_yes_pnl, summarize_trades

FOCUS_CATEGORIES = (
    "Mentions",
    "Entertainment",
    "Climate and Weather",
    "Economics",
    "Politics",
    "Financials",
    "Science and Technology",
    "Crypto",
)


def category_row(category: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    yes_rate = None if n == 0 else ratio_str(sum(r["yes"] for r in rows), n)
    implied = mean_decimal([r["reference_price"] for r in rows])
    no_taker = []
    no_maker = []
    yes_taker = []
    mid_no = []
    mid_yes = []
    for r in rows:
        p = r["reference_price"]
        gross, net = buy_no_pnl(p, r["yes"], r["fee"], maker=False)
        no_taker.append({"ticker": r["ticker"], "close_ts": r["close_ts"], "gross": gross, "net": net})
        gross, net = buy_no_pnl(p, r["yes"], r["fee"], maker=True)
        no_maker.append({"ticker": r["ticker"], "close_ts": r["close_ts"], "gross": gross, "net": net})
        gross, net = buy_yes_pnl(p, r["yes"], r["fee"], maker=False)
        yes_taker.append({"ticker": r["ticker"], "close_ts": r["close_ts"], "gross": gross, "net": net})
        if 2000 <= p <= 8000:
            gross, net = buy_no_pnl(p, r["yes"], r["fee"], maker=False)
            mid_no.append({"ticker": r["ticker"], "close_ts": r["close_ts"], "gross": gross, "net": net})
            gross, net = buy_yes_pnl(p, r["yes"], r["fee"], maker=False)
            mid_yes.append({"ticker": r["ticker"], "close_ts": r["close_ts"], "gross": gross, "net": net})
    bias = None
    if n and implied is not None:
        bias = units_to_cents_str(implied - (Decimal(sum(r["yes"] for r in rows)) * 10000) / Decimal(n))
    events = len({r["event_ticker"] for r in rows})
    return {
        "category": category,
        "markets": n,
        "events": events,
        "yes_settled": sum(r["yes"] for r in rows),
        "realized_yes_rate": yes_rate,
        "mean_implied_yes_cents": units_to_cents_str(implied),
        "implied_minus_realized_cents": bias,
        "short_yes_buy_no_taker": summarize_trades(no_taker),
        "short_yes_buy_no_maker": summarize_trades(no_maker),
        "buy_yes_taker": summarize_trades(yes_taker),
        "mid_range_20_80c_markets": len(mid_no),
        "mid_range_short_yes_taker": summarize_trades(mid_no),
        "mid_range_buy_yes_taker": summarize_trades(mid_yes),
    }


def run(dataset: list[dict[str, Any]]) -> dict[str, Any]:
    rows = priced_rows(dataset)
    categories = sorted({r["category"] for r in rows})
    table = [category_row(c, [r for r in rows if r["category"] == c]) for c in categories]
    table.sort(key=lambda c: (-c["markets"], c["category"]))
    focus = [c for c in table if c["category"] in FOCUS_CATEGORIES]
    mentions = [r for r in rows if r["category"] == "Mentions"]
    mention_examples = []
    for r in sorted(mentions, key=lambda r: (-r["reference_price"], r["ticker"]))[:5]:
        mention_examples.append(
            {
                "ticker": r["ticker"],
                "title": r["title"],
                "reference_yes_cents": units_to_cents_str(r["reference_price"]),
                "result": r["result"],
            }
        )
    for r in sorted(mentions, key=lambda r: (r["reference_price"], r["ticker"]))[:5]:
        mention_examples.append(
            {
                "ticker": r["ticker"],
                "title": r["title"],
                "reference_yes_cents": units_to_cents_str(r["reference_price"]),
                "result": r["result"],
            }
        )
    return {
        "experiment": "exp5_mentions_bias",
        "title": "Mentions and quirky-category base-rate bias",
        "sample_with_reference_price": len(rows),
        "focus_categories": list(FOCUS_CATEGORIES),
        "all_categories": table,
        "focus_table": focus,
        "overall": category_row("ALL", rows),
        "mentions_examples": mention_examples,
        "note": "prices are last trade prints, not executable asks; mutually exclusive brackets inside one event are correlated, so event counts are shown beside market counts",
    }
