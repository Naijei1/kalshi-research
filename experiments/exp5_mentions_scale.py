from decimal import Decimal
from typing import Any

from common import units_to_cents_str
from dataset import priced_rows
from exp1_scale import MONTHS, event_clustered, month_from_ts
from strategies import buy_no_pnl, buy_yes_pnl, summarize_trades

MID_LOW = 2000
MID_HIGH = 8000
EARNINGS_PREFIX = "KXEARNINGSMENTION"
BUCKETS = (
    ("1-20c", 100, 2000),
    ("20-40c", 2000, 4000),
    ("40-60c", 4000, 6000),
    ("60-80c", 6000, 8001),
    ("80-99c", 8001, 9901),
)


def mentions_group(series_ticker: str) -> str:
    if series_ticker.startswith(EARNINGS_PREFIX):
        return "earnings_call_mentions"
    return "political_speech_other_mentions"


def annotate(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for r in rows:
        if r["category"] != "Mentions" or r["reference_price"] is None:
            continue
        item = dict(r)
        item["month"] = month_from_ts(r["close_ts"])
        item["group"] = mentions_group(r["series_ticker"])
        out.append(item)
    return out


def short_yes_trades(rows: list[dict[str, Any]], maker: bool = False) -> list[dict[str, Any]]:
    trades = []
    for r in rows:
        gross, net = buy_no_pnl(r["reference_price"], r["yes"], r["fee"], maker)
        trades.append(
            {
                "ticker": r["ticker"],
                "event_ticker": r["event_ticker"],
                "close_ts": r["close_ts"],
                "gross": gross,
                "net": net,
                "yes": r["yes"],
            }
        )
    return trades


def buy_yes_trades(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    trades = []
    for r in rows:
        gross, net = buy_yes_pnl(r["reference_price"], r["yes"], r["fee"], maker=False)
        trades.append(
            {
                "ticker": r["ticker"],
                "event_ticker": r["event_ticker"],
                "close_ts": r["close_ts"],
                "gross": gross,
                "net": net,
                "yes": r["yes"],
            }
        )
    return trades


def mid_range(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in rows if MID_LOW <= r["reference_price"] <= MID_HIGH]


def summarize_slice(rows: list[dict[str, Any]]) -> dict[str, Any]:
    short = short_yes_trades(rows)
    summary = summarize_trades(short)
    summary.update(event_clustered(short))
    n = len(rows)
    implied = None if n == 0 else sum(Decimal(r["reference_price"]) for r in rows) / Decimal(n)
    realized = None if n == 0 else Decimal(sum(r["yes"] for r in rows)) / Decimal(n)
    return {
        "markets": n,
        "events": len({r["event_ticker"] for r in rows}),
        "yes_settled": sum(r["yes"] for r in rows),
        "mean_reference_yes_cents": units_to_cents_str(implied),
        "realized_yes_rate": None if realized is None else str(realized.quantize(Decimal("0.0001"))),
        "short_yes_buy_no_taker": summary,
        "short_yes_buy_no_maker": summarize_trades(short_yes_trades(rows, maker=True)),
        "buy_yes_taker": summarize_trades(buy_yes_trades(rows)),
    }


def split_by(rows: list[dict[str, Any]], key: str, order: tuple[str, ...]) -> list[dict[str, Any]]:
    out = []
    for name in order:
        members = [r for r in rows if r[key] == name]
        item = summarize_slice(members)
        item[key] = name
        out.append(item)
    return out


def bucket_table(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for name, low, high in BUCKETS:
        members = [r for r in rows if low <= r["reference_price"] < high]
        item = summarize_slice(members)
        item["bucket"] = name
        out.append(item)
    return out


def examples(rows: list[dict[str, Any]], limit: int = 10) -> list[dict[str, Any]]:
    trades = []
    for r in mid_range(rows):
        gross, net = buy_no_pnl(r["reference_price"], r["yes"], r["fee"], maker=False)
        trades.append((net, r))
    trades.sort(key=lambda x: (x[0], x[1]["ticker"]))
    picks = trades[: limit // 2] + trades[-(limit // 2):]
    out = []
    seen = set()
    for net, r in picks:
        if r["ticker"] in seen:
            continue
        seen.add(r["ticker"])
        out.append(
            {
                "ticker": r["ticker"],
                "title": r["title"],
                "group": r["group"],
                "month": r["month"],
                "reference_yes_cents": units_to_cents_str(r["reference_price"]),
                "result": r["result"],
                "short_yes_net_cents": units_to_cents_str(net),
            }
        )
    return out


def run(dataset: list[dict[str, Any]], base_tape_tickers: set[str]) -> dict[str, Any]:
    rows = annotate(priced_rows(dataset))
    mid = mid_range(rows)
    base_mid = [r for r in mid if r["ticker"] in base_tape_tickers]
    new_mid = [r for r in mid if r["ticker"] not in base_tape_tickers]
    groups = ("earnings_call_mentions", "political_speech_other_mentions")
    cross = []
    for g in groups:
        for m in MONTHS:
            members = [r for r in mid if r["group"] == g and r["month"] == m]
            item = summarize_slice(members)
            item["group"] = g
            item["month"] = m
            cross.append(item)
    return {
        "experiment": "exp5_mentions_scale",
        "title": "Double-down: Mentions short-Yes at scale",
        "mentions_markets_with_tapes": sum(1 for d in dataset if d["category"] == "Mentions"),
        "mentions_with_reference_price": len(rows),
        "mentions_events": len({r["event_ticker"] for r in rows}),
        "mid_range_rule": "reference yes price between 20c and 80c inclusive",
        "all_prices": summarize_slice(rows),
        "mid_range_20_80c": summarize_slice(mid),
        "mid_range_round1_base_tapes_only": summarize_slice(base_mid),
        "mid_range_new_tapes_only": summarize_slice(new_mid),
        "mid_range_by_group": split_by(mid, "group", groups),
        "mid_range_by_month": split_by(mid, "month", MONTHS),
        "mid_range_by_group_and_month": cross,
        "all_prices_by_group": split_by(rows, "group", groups),
        "buckets_all_mentions": bucket_table(rows),
        "mid_range_examples": examples(rows),
    }
