from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from common import ONE_DOLLAR, fee_models_from_series, parse_price, units_to_cents_str
from dataset import build_dataset, priced_rows
from fetch_round2 import live_longshot_candidates
from strategies import buy_no_pnl, summarize_trades

LONGSHOT_LOW = 100
LONGSHOT_HIGH = 1000
MONTHS = ("2026-10", "2026-11", "2026-12")
CATEGORY_ORDER = (
    "Climate and Weather",
    "Crypto",
    "Economics",
    "Mentions",
    "Politics",
    "Entertainment",
    "Financials",
    "Science and Technology",
    "Elections",
)
NO_PRICE_BANDS = (("90-93c", 9000, 9400), ("94-96c", 9400, 9700), ("97-99c", 9700, 10000))


def month_from_ts(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m")


def price_field_inventory(settled: dict[str, Any]) -> dict[str, Any]:
    markets = settled["markets"]
    keys = sorted({k for m in markets for k in m})
    price_keys = [k for k in keys if "price" in k or "bid" in k or "ask" in k]
    out: dict[str, Any] = {"markets": len(markets), "fields": keys, "price_fields": price_keys}
    for key in price_keys:
        values = [m.get(key) for m in markets]
        present = [v for v in values if v is not None]
        extreme = sum(1 for v in present if int(v) <= 300 or int(v) >= 9700)
        matches_result = 0
        for m in markets:
            v = m.get(key)
            if v is None:
                continue
            if (m["result"] == "yes" and int(v) >= 9000) or (m["result"] == "no" and int(v) <= 1000):
                matches_result += 1
        out[key] = {
            "present": len(present),
            "at_or_below_3c_or_at_or_above_97c": extreme,
            "share_extreme": None if not present else str((Decimal(extreme) / Decimal(len(present))).quantize(Decimal("0.0001"))),
            "consistent_with_final_outcome": matches_result,
            "share_consistent_with_final_outcome": None
            if not present
            else str((Decimal(matches_result) / Decimal(len(present))).quantize(Decimal("0.0001"))),
        }
    out["usable_as_pre_settlement_entry_price"] = False
    out["reason"] = (
        "last_price and previous_price on settled markets sit at the settled outcome for most markets, "
        "so entry prices come from trade tapes at the reference time instead"
    )
    return out


def longshot_trades(rows: list[dict[str, Any]], maker: bool) -> list[dict[str, Any]]:
    trades = []
    for r in rows:
        p = r["reference_price"]
        if p is None or not (LONGSHOT_LOW <= p < LONGSHOT_HIGH):
            continue
        gross, net = buy_no_pnl(p, r["yes"], r["fee"], maker)
        trades.append(
            {
                "ticker": r["ticker"],
                "event_ticker": r["event_ticker"],
                "close_ts": r["close_ts"],
                "gross": gross,
                "net": net,
                "category": r["category"],
                "price": p,
                "month": month_from_ts(r["close_ts"]),
                "yes": r["yes"],
            }
        )
    return trades


def event_clustered(trades: list[dict[str, Any]]) -> dict[str, Any]:
    by_event: dict[str, list[dict[str, Any]]] = {}
    for t in trades:
        by_event.setdefault(t["event_ticker"], []).append(t)
    event_means = []
    losing_events = 0
    for event in sorted(by_event):
        group = by_event[event]
        event_means.append(Decimal(sum(t["net"] for t in group)) / Decimal(len(group)))
        if any(t["yes"] == 1 for t in group):
            losing_events += 1
    mean = None if not event_means else sum(event_means, Decimal(0)) / Decimal(len(event_means))
    return {
        "events": len(by_event),
        "events_with_a_longshot_yes": losing_events,
        "event_weighted_net_ev_cents": units_to_cents_str(mean),
    }


def breakeven_note(trades: list[dict[str, Any]]) -> dict[str, Any]:
    wins = [t for t in trades if t["yes"] == 0]
    losses = [t for t in trades if t["yes"] == 1]
    if not wins:
        return {"losses": len(losses), "avg_win_net_cents": None, "wins_needed_per_loss": None}
    avg_win = Decimal(sum(t["net"] for t in wins)) / Decimal(len(wins))
    avg_loss = None if not losses else Decimal(-sum(t["net"] for t in losses)) / Decimal(len(losses))
    ratio = None if avg_loss is None or avg_win <= 0 else (avg_loss / avg_win).quantize(Decimal("0.01"))
    return {
        "losses": len(losses),
        "avg_win_net_cents": units_to_cents_str(avg_win),
        "avg_loss_net_cents": None if avg_loss is None else units_to_cents_str(avg_loss),
        "wins_needed_per_loss": None if ratio is None else str(ratio),
    }


def split_summary(trades: list[dict[str, Any]], key: str, order: tuple[str, ...] | None = None) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for t in trades:
        groups.setdefault(t[key], []).append(t)
    names = [n for n in order if n in groups] if order else sorted(groups)
    names += [n for n in sorted(groups) if n not in names]
    out = []
    for name in names:
        summary = summarize_trades(groups[name])
        summary[key] = name
        summary["yes_settled"] = sum(t["yes"] for t in groups[name])
        summary.update(event_clustered(groups[name]))
        out.append(summary)
    return out


def book_levels(book: dict[str, Any], side: str) -> list[tuple[int, Decimal]]:
    raw = (book.get("orderbook_fp") or {}).get(side) or []
    levels = []
    for price, size in raw:
        p = parse_price(price)
        if p is None:
            continue
        levels.append((p, Decimal(str(size))))
    levels.sort(key=lambda x: -x[0])
    return levels


def no_buy_depth(book: dict[str, Any]) -> dict[str, Any]:
    yes_bids = book_levels(book, "yes_dollars")
    no_bids = book_levels(book, "no_dollars")
    if not yes_bids:
        return {"fillable": False, "best_yes_bid_cents": None, "no_ask_cents": None, "contracts_at_best": "0", "no_ask_levels": []}
    best_yes_bid, size = yes_bids[0]
    best_no_bid = no_bids[0][0] if no_bids else None
    levels = [
        {"no_price_cents": units_to_cents_str(ONE_DOLLAR - p), "contracts": str(s)}
        for p, s in yes_bids[:3]
    ]
    return {
        "fillable": True,
        "best_yes_bid_cents": units_to_cents_str(best_yes_bid),
        "best_no_bid_cents": units_to_cents_str(best_no_bid),
        "no_ask_cents": units_to_cents_str(ONE_DOLLAR - best_yes_bid),
        "contracts_at_best": str(size),
        "dollars_at_best": str(((ONE_DOLLAR - best_yes_bid) * size / Decimal(10000)).quantize(Decimal("0.01"))),
        "no_ask_levels": levels,
    }


def median_decimal(values: list[Decimal]) -> Decimal | None:
    if not values:
        return None
    ordered = sorted(values)
    n = len(ordered)
    if n % 2 == 1:
        return ordered[n // 2]
    return (ordered[n // 2 - 1] + ordered[n // 2]) / Decimal(2)


def snapshot_fillability(live: dict[str, Any]) -> dict[str, Any]:
    candidates = live_longshot_candidates(live)
    fees = fee_models_from_series(live.get("series") or [])
    rows = []
    for c in candidates:
        yes_bid = c["yes_bid"] or 0
        yes_ask = c["yes_ask"]
        fillable = yes_bid > 0
        row = {
            "ticker": c["ticker"],
            "category": c["category"],
            "yes_bid": yes_bid,
            "yes_ask": yes_ask,
            "fillable": fillable,
        }
        if fillable:
            no_ask = ONE_DOLLAR - yes_bid
            fee = fees.get(c["series_ticker"])
            fee_units_value = 0 if fee is None else fee.taker_units(no_ask)
            row["no_ask"] = no_ask
            row["no_spread"] = yes_ask - yes_bid
            row["fee"] = fee_units_value
        rows.append(row)
    fillable_rows = [r for r in rows if r["fillable"]]
    in_band = [r for r in fillable_rows if 9000 <= r["no_ask"] <= 9900]
    bands = []
    for name, low, high in NO_PRICE_BANDS:
        members = [r for r in fillable_rows if low <= r["no_ask"] < high]
        bands.append(
            {
                "no_ask_band": name,
                "markets": len(members),
                "median_no_spread_cents": units_to_cents_str(median_decimal([Decimal(r["no_spread"]) for r in members])),
            }
        )
    by_category = []
    for category in sorted({r["category"] for r in rows}):
        group = [r for r in rows if r["category"] == category]
        f = [r for r in group if r["fillable"]]
        by_category.append(
            {
                "category": category,
                "longshot_markets_yes_ask_1_to_10c": len(group),
                "with_yes_bid_fillable_no_buy": len(f),
                "fillable_share": str((Decimal(len(f)) / Decimal(len(group))).quantize(Decimal("0.0001"))),
                "median_no_ask_cents": units_to_cents_str(median_decimal([Decimal(r["no_ask"]) for r in f])),
                "median_yes_spread_cents": units_to_cents_str(median_decimal([Decimal(r["no_spread"]) for r in f])),
            }
        )
    return {
        "snapshot_rule": "active non-sports markets whose yes ask is between 1c and 10c in the Phase 1 live snapshot",
        "longshot_markets": len(rows),
        "fillable_no_buy": len(fillable_rows),
        "fillable_share": None if not rows else str((Decimal(len(fillable_rows)) / Decimal(len(rows))).quantize(Decimal("0.0001"))),
        "no_ask_between_90c_and_99c": len(in_band),
        "median_no_ask_cents": units_to_cents_str(median_decimal([Decimal(r["no_ask"]) for r in fillable_rows])),
        "median_yes_spread_cents": units_to_cents_str(median_decimal([Decimal(r["no_spread"]) for r in fillable_rows])),
        "median_taker_fee_cents": units_to_cents_str(median_decimal([Decimal(r["fee"]) for r in fillable_rows])),
        "no_ask_bands": bands,
        "by_category": by_category,
    }


def live_book_checks(external: dict[str, Any], live: dict[str, Any]) -> dict[str, Any]:
    candidates = {c["ticker"]: c for c in live_longshot_candidates(live)}
    fees = fee_models_from_series(live.get("series") or [])
    checks = []
    for ticker in external.get("live_longshot_book_tickers") or []:
        book = (external.get("live_longshot_orderbooks") or {}).get(ticker) or {}
        depth = no_buy_depth(book)
        c = candidates.get(ticker, {})
        entry = {
            "ticker": ticker,
            "category": c.get("category"),
            "snapshot_yes_bid_cents": units_to_cents_str(c.get("yes_bid")),
            "snapshot_yes_ask_cents": units_to_cents_str(c.get("yes_ask")),
        }
        entry.update(depth)
        if depth["fillable"]:
            no_ask = ONE_DOLLAR - parse_price(Decimal(depth["best_yes_bid_cents"]) / Decimal(100))
            fee = fees.get(c.get("series_ticker", ""))
            entry["taker_fee_cents"] = units_to_cents_str(0 if fee is None else fee.taker_units(no_ask))
            entry["net_win_if_no_cents"] = units_to_cents_str(ONE_DOLLAR - no_ask - (0 if fee is None else fee.taker_units(no_ask)))
        checks.append(entry)
    fillable = [c for c in checks if c["fillable"]]
    return {
        "books_fetched": len(checks),
        "books_with_yes_bid_fillable": len(fillable),
        "books_without_yes_bid": len(checks) - len(fillable),
        "median_contracts_at_best_no_ask": None
        if not fillable
        else str(median_decimal([Decimal(c["contracts_at_best"]) for c in fillable])),
        "checks": checks,
    }


def loss_examples(trades: list[dict[str, Any]], rows_by_ticker: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for t in sorted(trades, key=lambda t: (t["net"], t["ticker"])):
        if t["yes"] == 1 or len(out) < 0:
            row = rows_by_ticker.get(t["ticker"], {})
            out.append(
                {
                    "ticker": t["ticker"],
                    "category": t["category"],
                    "title": row.get("title"),
                    "month": t["month"],
                    "reference_yes_cents": units_to_cents_str(t["price"]),
                    "net_cents": units_to_cents_str(t["net"]),
                }
            )
        if len(out) >= 8:
            break
    return out


def run(
    settled: dict[str, Any],
    dataset: list[dict[str, Any]],
    live: dict[str, Any],
    external: dict[str, Any],
    base_tape_tickers: set[str],
    exp1_selected: set[str],
) -> dict[str, Any]:
    rows = priced_rows(dataset)
    taker = longshot_trades(rows, maker=False)
    maker = longshot_trades(rows, maker=True)
    rows_by_ticker = {r["ticker"]: r for r in rows}
    weather = [t for t in taker if t["category"] == "Climate and Weather"]
    non_weather = [t for t in taker if t["category"] != "Climate and Weather"]
    overall = summarize_trades(taker)
    overall.update(event_clustered(taker))
    new_only = [t for t in taker if t["ticker"] in exp1_selected]
    base_only = [t for t in taker if t["ticker"] in base_tape_tickers]
    return {
        "experiment": "exp1_scale",
        "title": "Double-down: Penny-No harvester at scale plus live fillability",
        "price_field_inventory": price_field_inventory(settled),
        "tape_markets_total": len(dataset),
        "tape_markets_with_reference_price": len(rows),
        "reference_rule": "last non-block trade at or before close-24h, or close minus half the market lifetime when lifetime < 48h (minimum 1h)",
        "buy_no_on_1_to_10c_longshots": {
            "taker": overall,
            "maker": summarize_trades(maker),
            "breakeven": breakeven_note(taker),
            "round1_base_tapes_only": summarize_trades(base_only),
            "new_round2_exp1_tapes_only": summarize_trades(new_only),
            "by_month_taker": split_summary(taker, "month", MONTHS),
            "by_category_taker": split_summary(taker, "category", CATEGORY_ORDER),
            "weather_vs_non_weather_taker": {
                "weather": summarize_trades(weather),
                "non_weather": summarize_trades(non_weather),
            },
            "worst_trades": loss_examples(taker, rows_by_ticker),
        },
        "live_fillability_snapshot": snapshot_fillability(live),
        "live_orderbook_checks": live_book_checks(external, live),
    }
