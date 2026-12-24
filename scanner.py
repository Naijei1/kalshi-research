import argparse
import hashlib
import json
import sys
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from client import (
    BASE_URL,
    KalshiPublicClient,
    load_snapshot,
    new_snapshot_base,
    save_snapshot,
)
from logger import JsonlLogger
from math_ops import (
    is_quoted,
    is_range_partition,
    is_sports,
    maker_fee_micro,
    median,
    micro_to_cents,
    spread,
    taker_fee_micro,
    units_to_cents,
)
from models import (
    ONE_DOLLAR,
    Event,
    FeeSchedule,
    Market,
    OrderBook,
    SeriesInfo,
)

ROOT = Path(__file__).resolve().parent
ACTIVE = "active"
TOP_LIQUID_MARKETS = 50
TOP_BRACKET_EVENTS = 15
TOP_WIDE_SPREAD_MARKETS = 40
WIDE_SPREAD_UNITS = 400
MIN_VOLUME_24H = Decimal(100)
MIN_OPEN_INTEREST = Decimal(500)
MM_CANDIDATE_LIMIT = 25
BRACKET_TABLE_LIMIT = 40


@dataclass(frozen=True)
class LegQuote:
    ticker: str
    label: str
    yes_bid: int | None
    yes_ask: int | None
    yes_bid_size: Decimal | None
    yes_ask_size: Decimal | None


@dataclass(frozen=True)
class MarketView:
    market: Market
    event: Event
    category: str
    fees: FeeSchedule
    book: OrderBook | None

    def yes_bid(self) -> int | None:
        if self.book is not None:
            best = self.book.best_yes_bid()
            return None if best is None else best.price
        return self.market.yes_bid

    def yes_ask(self) -> int | None:
        if self.book is not None:
            return self.book.best_yes_ask()
        return self.market.yes_ask


def decimal_str(value: Decimal | int | None, places: int = 2) -> str | None:
    if value is None:
        return None
    quantum = Decimal(1).scaleb(-places)
    return str(Decimal(value).quantize(quantum))


def cents_str(units: int | Decimal | None) -> str | None:
    return decimal_str(units_to_cents(units), 2)


def qty_str(value: Decimal) -> str:
    return str(value.quantize(Decimal("0.01")))


def fee_schedule_for(event: Event, series_by_ticker: dict[str, SeriesInfo]) -> FeeSchedule:
    series = series_by_ticker.get(event.series_ticker)
    if series is None:
        return FeeSchedule(fee_type="quadratic", multiplier=Decimal(1))
    return FeeSchedule(fee_type=series.fee_type, multiplier=series.fee_multiplier)


def classify_events(
    raw_events: list[dict[str, Any]], series_by_ticker: dict[str, SeriesInfo]
) -> tuple[list[Event], list[Event]]:
    kept: list[Event] = []
    sports: list[Event] = []
    for raw in raw_events:
        event = Event.from_api(raw)
        if is_sports(event, series_by_ticker.get(event.series_ticker)):
            sports.append(event)
        else:
            kept.append(event)
    kept.sort(key=lambda e: e.event_ticker)
    sports.sort(key=lambda e: e.event_ticker)
    return kept, sports


def active_markets(events: list[Event]) -> list[tuple[Event, Market]]:
    pairs = [(e, m) for e in events for m in e.markets if m.status == ACTIVE]
    pairs.sort(key=lambda p: p[1].ticker)
    return pairs


def liquidity_key(market: Market) -> tuple[Decimal, Decimal, str]:
    return (-market.volume_24h, -market.open_interest, market.ticker)


def event_volume(event: Event) -> Decimal:
    return sum((m.volume_24h for m in event.markets if m.status == ACTIVE), Decimal(0))


def select_orderbook_targets(events: list[Event]) -> tuple[list[str], list[str]]:
    pairs = active_markets(events)
    liquid = sorted((m for _, m in pairs), key=liquidity_key)[:TOP_LIQUID_MARKETS]
    bracket_events = [
        e
        for e in events
        if e.mutually_exclusive and sum(1 for m in e.markets if m.status == ACTIVE) >= 2
    ]
    bracket_events.sort(key=lambda e: (-event_volume(e), e.event_ticker))
    top_brackets = bracket_events[:TOP_BRACKET_EVENTS]
    wide = [
        m
        for _, m in pairs
        if is_quoted(m.yes_bid, m.yes_ask)
        and m.yes_ask - m.yes_bid >= WIDE_SPREAD_UNITS
        and (m.volume_24h >= MIN_VOLUME_24H or m.open_interest >= MIN_OPEN_INTEREST)
    ]
    wide.sort(key=liquidity_key)
    targets = {m.ticker for m in liquid}
    targets.update(m.ticker for m in wide[:TOP_WIDE_SPREAD_MARKETS])
    for e in top_brackets:
        targets.update(m.ticker for m in e.markets if m.status == ACTIVE)
    return sorted(targets), [e.event_ticker for e in top_brackets]


def category_stats(events: list[Event]) -> list[dict[str, Any]]:
    groups: dict[str, list[Market]] = {}
    event_counts: dict[str, int] = {}
    for e in events:
        category = e.category or "Uncategorized"
        event_counts[category] = event_counts.get(category, 0) + 1
        for m in e.markets:
            if m.status == ACTIVE:
                groups.setdefault(category, []).append(m)
    rows = []
    for category in sorted(set(groups) | set(event_counts)):
        markets = groups.get(category, [])
        spreads = [
            spread(m.yes_bid, m.yes_ask)
            for m in markets
            if is_quoted(m.yes_bid, m.yes_ask)
        ]
        rows.append(
            {
                "category": category,
                "events": event_counts.get(category, 0),
                "active_markets": len(markets),
                "two_sided_markets": len(spreads),
                "median_spread_cents": cents_str(median([s for s in spreads if s is not None])),
                "volume_24h": qty_str(sum((m.volume_24h for m in markets), Decimal(0))),
                "open_interest": qty_str(sum((m.open_interest for m in markets), Decimal(0))),
            }
        )
    rows.sort(key=lambda r: (-r["active_markets"], r["category"]))
    return rows


def leg_fee_cents(fees: FeeSchedule, price: int, maker: bool) -> Decimal:
    micro = (
        maker_fee_micro(fees.fee_type, fees.multiplier, 1, price)
        if maker
        else taker_fee_micro(fees.fee_type, fees.multiplier, 1, price)
    )
    return micro_to_cents(micro)


def bracket_check(
    event: Event, views: dict[str, MarketView], fees: FeeSchedule
) -> dict[str, Any] | None:
    legs = [m for m in event.markets if m.status == ACTIVE]
    if len(legs) < 2 or len(legs) != len(event.markets):
        return None
    quotes: list[LegQuote] = []
    for m in legs:
        view = views.get(m.ticker)
        if view is None or view.book is None:
            return None
        book = view.book
        bid_level = book.best_yes_bid()
        quotes.append(
            LegQuote(
                ticker=m.ticker,
                label=m.yes_sub_title or m.title,
                yes_bid=None if bid_level is None else bid_level.price,
                yes_ask=book.best_yes_ask(),
                yes_bid_size=None if bid_level is None else bid_level.size,
                yes_ask_size=book.best_yes_ask_size(),
            )
        )
    quotes.sort(key=lambda q: q.ticker)
    n = len(quotes)
    exhaustive = is_range_partition(legs)
    asks = [q.yes_ask for q in quotes]
    bids = [q.yes_bid if q.yes_bid is not None else 0 for q in quotes]
    sum_asks = None if any(a is None for a in asks) else sum(a for a in asks if a is not None)
    sum_bids = sum(bids)
    ask_taker_fees = (
        None
        if sum_asks is None
        else sum((leg_fee_cents(fees, a, False) for a in asks if a is not None), Decimal(0))
    )
    ask_maker_fees = (
        None
        if sum_asks is None
        else sum((leg_fee_cents(fees, a, True) for a in asks if a is not None), Decimal(0))
    )
    no_prices = [ONE_DOLLAR - b for b in bids]
    no_taker_fees = sum((leg_fee_cents(fees, p, False) for p in no_prices), Decimal(0))
    no_maker_fees = sum((leg_fee_cents(fees, p, True) for p in no_prices), Decimal(0))
    buy_all_gross = None if sum_asks is None else Decimal(ONE_DOLLAR - sum_asks)
    sell_all_gross = Decimal(sum_bids - ONE_DOLLAR)
    buy_all_taker = None if buy_all_gross is None or ask_taker_fees is None else units_to_cents(buy_all_gross) - ask_taker_fees
    buy_all_maker = None if buy_all_gross is None or ask_maker_fees is None else units_to_cents(buy_all_gross) - ask_maker_fees
    sell_all_taker = units_to_cents(sell_all_gross) - no_taker_fees
    sell_all_maker = units_to_cents(sell_all_gross) - no_maker_fees
    depth_buy = None
    if sum_asks is not None:
        sizes = [q.yes_ask_size for q in quotes]
        depth_buy = min(s for s in sizes if s is not None) if all(s is not None for s in sizes) else None
    bid_sizes = [q.yes_bid_size if q.yes_bid_size is not None else Decimal(0) for q in quotes]
    depth_sell = min(bid_sizes) if bid_sizes else None
    return {
        "event_ticker": event.event_ticker,
        "title": event.title,
        "category": event.category or "Uncategorized",
        "legs": n,
        "exhaustive_range_partition": exhaustive,
        "fee_type": fees.fee_type,
        "fee_multiplier": str(fees.multiplier),
        "sum_yes_asks_cents": cents_str(sum_asks),
        "sum_yes_bids_cents": cents_str(sum_bids),
        "buy_all_yes_gross_edge_cents": cents_str(buy_all_gross),
        "buy_all_yes_net_taker_cents": decimal_str(buy_all_taker, 2),
        "buy_all_yes_net_maker_cents": decimal_str(buy_all_maker, 2),
        "buy_all_yes_min_depth": None if depth_buy is None else qty_str(depth_buy),
        "sell_all_yes_gross_edge_cents": cents_str(sell_all_gross),
        "sell_all_yes_net_taker_cents": decimal_str(sell_all_taker, 2),
        "sell_all_yes_net_maker_cents": decimal_str(sell_all_maker, 2),
        "sell_all_yes_min_depth": None if depth_sell is None else qty_str(depth_sell),
        "legs_detail": [
            {
                "ticker": q.ticker,
                "label": q.label,
                "yes_bid_cents": cents_str(q.yes_bid),
                "yes_ask_cents": cents_str(q.yes_ask),
            }
            for q in quotes
        ],
    }


def best_bracket_edge(row: dict[str, Any]) -> Decimal:
    candidates = []
    if row["exhaustive_range_partition"] and row["buy_all_yes_net_maker_cents"] is not None:
        candidates.append(Decimal(row["buy_all_yes_net_maker_cents"]))
    candidates.append(Decimal(row["sell_all_yes_net_maker_cents"]))
    return max(candidates)


def market_making_candidates(views: list[MarketView]) -> list[dict[str, Any]]:
    rows = []
    for v in views:
        if v.book is None:
            continue
        bid = v.yes_bid()
        ask = v.yes_ask()
        if not is_quoted(bid, ask):
            continue
        s = spread(bid, ask)
        if s is None or s < WIDE_SPREAD_UNITS:
            continue
        if v.market.volume_24h < MIN_VOLUME_24H and v.market.open_interest < MIN_OPEN_INTEREST:
            continue
        book = v.book
        bid_level = book.best_yes_bid()
        maker_round_trip = leg_fee_cents(v.fees, bid + 100 if bid is not None else 0, True) + leg_fee_cents(
            v.fees, ask - 100 if ask is not None else 0, True
        )
        rows.append(
            {
                "ticker": v.market.ticker,
                "title": v.market.title,
                "category": v.category,
                "yes_bid_cents": cents_str(bid),
                "yes_ask_cents": cents_str(ask),
                "spread_cents": cents_str(s),
                "yes_bid_size": None if bid_level is None else qty_str(bid_level.size),
                "yes_ask_size": None if book.best_yes_ask_size() is None else qty_str(book.best_yes_ask_size()),
                "volume_24h": qty_str(v.market.volume_24h),
                "open_interest": qty_str(v.market.open_interest),
                "fee_type": v.fees.fee_type,
                "fee_multiplier": str(v.fees.multiplier),
                "maker_round_trip_fee_cents": decimal_str(maker_round_trip, 2),
            }
        )
    rows.sort(
        key=lambda r: (
            -Decimal(r["spread_cents"]),
            -Decimal(r["volume_24h"]),
            r["ticker"],
        )
    )
    return rows


def analyze(snapshot: dict[str, Any], logger: JsonlLogger) -> dict[str, Any]:
    series_by_ticker = {
        str(s["ticker"]): SeriesInfo.from_api(s) for s in snapshot.get("series") or []
    }
    kept, sports = classify_events(list(snapshot.get("events") or []), series_by_ticker)
    books = {
        ticker: OrderBook.from_api(ticker, raw)
        for ticker, raw in sorted((snapshot.get("orderbooks") or {}).items())
    }
    views: dict[str, MarketView] = {}
    for e in kept:
        fees = fee_schedule_for(e, series_by_ticker)
        for m in e.markets:
            if m.status == ACTIVE:
                views[m.ticker] = MarketView(
                    market=m,
                    event=e,
                    category=e.category or "Uncategorized",
                    fees=fees,
                    book=books.get(m.ticker),
                )
    fetched_views = [views[t] for t in sorted(books) if t in views]
    book_spreads = [
        spread(v.yes_bid(), v.yes_ask())
        for v in fetched_views
        if is_quoted(v.yes_bid(), v.yes_ask())
    ]
    listing_spreads = [
        spread(v.market.yes_bid, v.market.yes_ask)
        for v in views.values()
        if is_quoted(v.market.yes_bid, v.market.yes_ask)
    ]
    bracket_rows = []
    for e in kept:
        if not e.mutually_exclusive:
            continue
        row = bracket_check(e, views, fee_schedule_for(e, series_by_ticker))
        if row is not None:
            bracket_rows.append(row)
    bracket_rows.sort(key=lambda r: (-best_bracket_edge(r), r["event_ticker"]))
    mm_rows = market_making_candidates(fetched_views)
    ns_pairs = active_markets(kept)
    sports_active = sum(1 for e in sports for m in e.markets if m.status == ACTIVE)
    summary = {
        "events_total": len(kept) + len(sports),
        "events_non_sports": len(kept),
        "events_sports_filtered": len(sports),
        "active_markets_non_sports": len(ns_pairs),
        "active_markets_sports_filtered": sports_active,
        "non_sports_two_sided_markets": len(listing_spreads),
        "non_sports_median_spread_cents_listing": cents_str(median([s for s in listing_spreads if s is not None])),
        "orderbooks_fetched": len(books),
        "orderbooks_matched_non_sports": len(fetched_views),
        "orderbook_two_sided": len(book_spreads),
        "orderbook_median_spread_cents": cents_str(median([s for s in book_spreads if s is not None])),
        "orderbook_wide_spread_count": sum(1 for s in book_spreads if s is not None and s >= WIDE_SPREAD_UNITS),
        "non_sports_wide_spread_listing_count": sum(
            1
            for v in views.values()
            if is_quoted(v.market.yes_bid, v.market.yes_ask)
            and v.market.yes_ask - v.market.yes_bid >= WIDE_SPREAD_UNITS
        ),
        "non_sports_wide_spread_active_listing_count": sum(
            1
            for v in views.values()
            if is_quoted(v.market.yes_bid, v.market.yes_ask)
            and v.market.yes_ask - v.market.yes_bid >= WIDE_SPREAD_UNITS
            and (v.market.volume_24h >= MIN_VOLUME_24H or v.market.open_interest >= MIN_OPEN_INTEREST)
        ),
        "bracket_events_checked": len(bracket_rows),
        "market_making_candidates": len(mm_rows),
    }
    fee_counts: dict[str, int] = {}
    for e in kept:
        s = series_by_ticker.get(e.series_ticker)
        key = "unknown" if s is None else f"{s.fee_type}|{s.fee_multiplier}"
        fee_counts[key] = fee_counts.get(key, 0) + 1
    logger.log(
        "analysis_complete",
        orderbooks=len(books),
        non_sports_markets=len(ns_pairs),
        bracket_events=len(bracket_rows),
        mm_candidates=len(mm_rows),
    )
    return {
        "schema_version": 1,
        "source": {
            "base_url": snapshot.get("base_url"),
            "fetched_at_utc": snapshot.get("fetched_at_utc"),
        },
        "summary": summary,
        "non_sports_event_fee_schedules": {k: fee_counts[k] for k in sorted(fee_counts)},
        "categories": category_stats(kept),
        "market_making_candidates": mm_rows[:MM_CANDIDATE_LIMIT],
        "bracket_checks": bracket_rows[:BRACKET_TABLE_LIMIT],
        "bracket_checks_all_count": len(bracket_rows),
    }


def canonical_json(report: dict[str, Any]) -> str:
    return json.dumps(report, sort_keys=True, indent=2, ensure_ascii=True) + "\n"


def build_live_snapshot(logger: JsonlLogger, snapshot_dir: Path) -> Path:
    client = KalshiPublicClient(logger)
    base = new_snapshot_base(BASE_URL)
    logger.log("scan_started", base_url=BASE_URL)
    base["series"] = sorted(client.get_series(), key=lambda s: str(s.get("ticker", "")))
    base["events"] = sorted(client.get_open_events(), key=lambda e: str(e.get("event_ticker", "")))
    series_by_ticker = {str(s["ticker"]): SeriesInfo.from_api(s) for s in base["series"]}
    kept, sports = classify_events(base["events"], series_by_ticker)
    targets, brackets = select_orderbook_targets(kept)
    logger.log(
        "targets_selected",
        targets=len(targets),
        bracket_events=len(brackets),
        sports_events_filtered=len(sports),
    )
    orderbooks = {}
    for ticker in targets:
        orderbooks[ticker] = client.get_orderbook(ticker)
    snapshot = dict(base)
    snapshot["orderbooks"] = orderbooks
    snapshot["orderbook_tickers"] = targets
    snapshot["bracket_event_tickers"] = brackets
    path = save_snapshot(snapshot, snapshot_dir)
    logger.log(
        "snapshot_saved",
        path=str(path),
        requests=client.requests,
        retries=client.retries,
        orderbooks=len(orderbooks),
    )
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scanner")
    parser.add_argument("--replay", type=Path, default=None)
    parser.add_argument("--snapshot-dir", type=Path, default=ROOT / "snapshots")
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--log", type=Path, default=ROOT / "logs" / "scanner.jsonl")
    args = parser.parse_args(argv)
    logger = JsonlLogger(args.log)
    if args.replay is not None:
        snapshot_path = args.replay
        logger.log("replay_started", snapshot=str(snapshot_path))
    else:
        snapshot_path = build_live_snapshot(logger, args.snapshot_dir)
    snapshot = load_snapshot(snapshot_path)
    report = analyze(snapshot, logger)
    report["source"]["snapshot_file"] = snapshot_path.name
    output = canonical_json(report)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(output, encoding="utf-8")
    sys.stdout.write(output)
    logger.log(
        "report_written",
        snapshot=snapshot_path.name,
        sha256=hashlib.sha256(output.encode("utf-8")).hexdigest(),
        replay=args.replay is not None,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
