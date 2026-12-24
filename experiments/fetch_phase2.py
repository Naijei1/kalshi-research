import argparse
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

from common import (
    BASE_URL,
    DEFAULT_LIVE_SNAPSHOT,
    ROOT,
    SETTLED_PREFIX,
    TAPES_PREFIX,
    PublicApi,
    canonical_json,
    is_sports_record,
    latest_snapshot,
    load_json,
    parse_price,
    parse_ts,
    save_immutable,
    series_categories,
)
from logger import JsonlLogger, utc_now_iso

SETTLED_EVENT_PAGE_LIMIT = 200
SETTLED_EVENT_MAX_PAGES = 600
MIN_VOLUME = Decimal(10)
TAPE_PAGE_LIMIT = 1000
TAPE_MAX_PAGES = 3
LOOKBACK_SECONDS = 73 * 3600
DEFAULT_SETTLED_SNAPSHOT = ROOT / "snapshots" / "phase2_settled_20261224T233141Z.json"
TAPE_SAMPLE_TOTAL = 400
TAPE_SAMPLE_CATEGORIES = (
    "Mentions",
    "Entertainment",
    "Climate and Weather",
    "Economics",
    "Politics",
    "Financials",
    "Science and Technology",
    "Crypto",
)
QUOTAS = {
    "Mentions": 100000,
    "Science and Technology": 100000,
    "Politics": 450,
    "Economics": 350,
    "Entertainment": 450,
    "Climate and Weather": 400,
    "Financials": 300,
    "Crypto": 300,
    "Elections": 400,
    "Commodities": 150,
    "Companies": 100000,
    "Social": 100000,
    "AI": 100000,
    "World": 100000,
    "Health": 100000,
    "Transportation": 100000,
    "Business": 100000,
    "Education": 100000,
}
MARKET_FIELDS = (
    "ticker",
    "event_ticker",
    "series_ticker",
    "category",
    "event_title",
    "title",
    "yes_sub_title",
    "result",
    "volume",
    "open_time",
    "close_time",
    "settlement_ts",
    "last_price",
    "previous_price",
    "strike_type",
    "mutually_exclusive",
)


def compact_market(event: dict[str, Any], market: dict[str, Any]) -> dict[str, Any]:
    return {
        "ticker": str(market["ticker"]),
        "event_ticker": str(market.get("event_ticker") or event.get("event_ticker") or ""),
        "series_ticker": str(event.get("series_ticker") or ""),
        "category": str(event.get("category") or ""),
        "event_title": str(event.get("title") or ""),
        "title": str(market.get("title") or ""),
        "yes_sub_title": str(market.get("yes_sub_title") or ""),
        "result": str(market.get("result") or ""),
        "volume": str(market.get("volume_fp") or "0"),
        "open_time": str(market.get("open_time") or ""),
        "close_time": str(market.get("close_time") or ""),
        "settlement_ts": str(market.get("settlement_ts") or ""),
        "last_price": parse_price(market.get("last_price_dollars")),
        "previous_price": parse_price(market.get("previous_price_dollars")),
        "strike_type": str(market.get("strike_type") or ""),
        "mutually_exclusive": bool(event.get("mutually_exclusive", False)),
    }


def collect_settled(api: PublicApi, series_cats: dict[str, tuple[str, ...]], logger: JsonlLogger) -> dict[str, Any]:
    cursor = ""
    pages = 0
    events_seen = 0
    sports_events = 0
    kept: dict[str, dict[str, Any]] = {}
    skipped_result = 0
    skipped_volume = 0
    while pages < SETTLED_EVENT_MAX_PAGES:
        params: dict[str, Any] = {
            "limit": SETTLED_EVENT_PAGE_LIMIT,
            "status": "settled",
            "with_nested_markets": "true",
        }
        if cursor:
            params["cursor"] = cursor
        page = api.get("/events", params)
        pages += 1
        for event in page.get("events") or []:
            events_seen += 1
            series_ticker = str(event.get("series_ticker") or "")
            event_ticker = str(event.get("event_ticker") or "")
            if is_sports_record(str(event.get("category") or ""), series_ticker, event_ticker, series_cats):
                sports_events += 1
                continue
            for market in event.get("markets") or []:
                if str(market.get("result") or "") not in ("yes", "no"):
                    skipped_result += 1
                    continue
                if Decimal(str(market.get("volume_fp") or "0")) < MIN_VOLUME:
                    skipped_volume += 1
                    continue
                row = compact_market(event, market)
                kept[row["ticker"]] = row
        cursor = page.get("cursor") or ""
        if pages % 25 == 0:
            logger.log("settled_progress", pages=pages, events=events_seen, kept=len(kept))
        if not cursor:
            break
    markets = [kept[t] for t in sorted(kept)]
    logger.log(
        "settled_collected",
        pages=pages,
        events=events_seen,
        sports_events=sports_events,
        kept=len(markets),
        exhausted=not cursor,
    )
    return {
        "schema_version": 1,
        "kind": "phase2_settled_markets",
        "base_url": api.base_url,
        "fetched_at_utc": utc_now_iso(),
        "pages": pages,
        "events_seen": events_seen,
        "sports_events_filtered": sports_events,
        "skipped_non_binary_result": skipped_result,
        "skipped_low_volume": skipped_volume,
        "min_volume": str(MIN_VOLUME),
        "pagination_exhausted": not cursor,
        "markets": markets,
    }


def evenly_spaced(items: list[Any], quota: int) -> list[Any]:
    if quota >= len(items):
        return list(items)
    if quota <= 0:
        return []
    return [items[(i * len(items)) // quota] for i in range(quota)]


def select_tape_markets(markets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_category: dict[str, list[dict[str, Any]]] = {}
    for m in markets:
        by_category.setdefault(m["category"] or "Unknown", []).append(m)
    chosen: list[dict[str, Any]] = []
    for category in sorted(by_category):
        group = sorted(by_category[category], key=lambda m: m["ticker"])
        chosen.extend(evenly_spaced(group, QUOTAS.get(category, 50)))
    chosen.sort(key=lambda m: m["ticker"])
    return chosen


def stratified_quotas(available: dict[str, int], total: int, categories: tuple[str, ...]) -> dict[str, int]:
    quotas = {c: 0 for c in categories}
    remaining = total
    while remaining > 0:
        open_categories = [c for c in categories if quotas[c] < available.get(c, 0)]
        if not open_categories:
            break
        share = max(1, remaining // len(open_categories))
        for c in open_categories:
            if remaining <= 0:
                break
            add = min(share, available.get(c, 0) - quotas[c], remaining)
            quotas[c] += add
            remaining -= add
    return quotas


def select_stratified_tape_markets(
    markets: list[dict[str, Any]],
    total: int = TAPE_SAMPLE_TOTAL,
    categories: tuple[str, ...] = TAPE_SAMPLE_CATEGORIES,
) -> list[dict[str, Any]]:
    by_category: dict[str, list[dict[str, Any]]] = {}
    for m in markets:
        category = m["category"] or "Unknown"
        if category in categories:
            by_category.setdefault(category, []).append(m)
    quotas = stratified_quotas({c: len(v) for c, v in by_category.items()}, total, categories)
    chosen: list[dict[str, Any]] = []
    for category in categories:
        group = sorted(by_category.get(category, []), key=lambda m: m["ticker"])
        chosen.extend(evenly_spaced(group, quotas[category]))
    chosen.sort(key=lambda m: m["ticker"])
    return chosen


def resolve_settled_path(explicit: Path | None, snapshot_dir: Path) -> Path | None:
    if explicit is not None:
        return explicit
    if DEFAULT_SETTLED_SNAPSHOT.exists():
        return DEFAULT_SETTLED_SNAPSHOT
    return latest_snapshot(snapshot_dir, SETTLED_PREFIX)


def compact_trade(raw: dict[str, Any]) -> list[Any] | None:
    price = parse_price(raw.get("yes_price_dollars"))
    ts = parse_ts(raw.get("created_time"))
    if price is None or ts is None:
        return None
    return [
        ts,
        price,
        str(raw.get("count_fp") or "0"),
        str(raw.get("taker_side") or ""),
        bool(raw.get("is_block_trade", False)),
        str(raw.get("trade_id") or ""),
    ]


def fetch_trade_pages(api: PublicApi, path: str, ticker: str, close_ts: int | None) -> tuple[dict[str, list[Any]], int]:
    trades: dict[str, list[Any]] = {}
    cursor = ""
    pages = 0
    while pages < TAPE_MAX_PAGES:
        params: dict[str, Any] = {"ticker": ticker, "limit": TAPE_PAGE_LIMIT}
        if cursor:
            params["cursor"] = cursor
        page = api.get(path, params)
        pages += 1
        batch = page.get("trades") or []
        oldest: int | None = None
        for raw in batch:
            row = compact_trade(raw)
            if row is None:
                continue
            trades[row[5]] = row
            oldest = row[0] if oldest is None else min(oldest, row[0])
        cursor = page.get("cursor") or ""
        if not cursor or not batch:
            break
        if close_ts is not None and oldest is not None and oldest <= close_ts - LOOKBACK_SECONDS:
            break
    return trades, pages


def collect_tapes(
    api: PublicApi,
    selected: list[dict[str, Any]],
    cutoff_ts: int | None,
    logger: JsonlLogger,
) -> dict[str, Any]:
    tapes: dict[str, list[list[Any]]] = {}
    sources: dict[str, str] = {}
    for index, market in enumerate(selected):
        ticker = market["ticker"]
        close_ts = parse_ts(market["close_time"])
        live, _ = fetch_trade_pages(api, "/markets/trades", ticker, close_ts)
        merged = dict(live)
        source = "live"
        needs_history = cutoff_ts is not None and close_ts is not None and close_ts < cutoff_ts + LOOKBACK_SECONDS
        if needs_history or not live:
            historical, _ = fetch_trade_pages(api, "/historical/trades", ticker, close_ts)
            if historical:
                merged.update(historical)
                source = "live+historical" if live else "historical"
        rows = sorted(merged.values(), key=lambda r: (r[0], r[5]))
        tapes[ticker] = [r[:5] for r in rows]
        sources[ticker] = source
        if (index + 1) % 100 == 0:
            logger.log("tapes_progress", done=index + 1, total=len(selected), requests=api.requests)
    return {
        "schema_version": 1,
        "kind": "phase2_trade_tapes",
        "base_url": api.base_url,
        "fetched_at_utc": utc_now_iso(),
        "trade_row_fields": ["ts", "yes_price", "count", "taker_side", "is_block_trade"],
        "cutoff_ts": cutoff_ts,
        "sources": {k: sources[k] for k in sorted(sources)},
        "tapes": {k: tapes[k] for k in sorted(tapes)},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fetch_phase2")
    parser.add_argument("--snapshot-dir", type=Path, default=ROOT / "snapshots")
    parser.add_argument("--live-snapshot", type=Path, default=DEFAULT_LIVE_SNAPSHOT)
    parser.add_argument("--log", type=Path, default=ROOT / "logs" / "experiments.jsonl")
    parser.add_argument("--settled-only", action="store_true")
    parser.add_argument("--settled", type=Path, default=None)
    args = parser.parse_args(argv)
    logger = JsonlLogger(args.log)
    live = load_json(args.live_snapshot)
    series_cats = series_categories(live.get("series") or [])
    api = PublicApi(logger)
    logger.log("phase2_fetch_started")
    settled_input = resolve_settled_path(args.settled, args.snapshot_dir)
    if settled_input is None:
        settled = collect_settled(api, series_cats, logger)
        settled_path = save_immutable(settled, args.snapshot_dir, SETTLED_PREFIX)
    else:
        settled_path = settled_input
        settled = load_json(settled_path)
        logger.log("settled_reused", snapshot=settled_path.name, markets=len(settled["markets"]))
    result = {"settled_snapshot": settled_path.name, "settled_markets": len(settled["markets"])}
    if not args.settled_only:
        cutoff = api.get("/historical/cutoff")
        cutoff_ts = parse_ts(cutoff.get("trades_created_ts"))
        selected = select_stratified_tape_markets(settled["markets"])
        logger.log(
            "tape_selection",
            selected=len(selected),
            by_category={c: sum(1 for m in selected if m["category"] == c) for c in TAPE_SAMPLE_CATEGORIES},
        )
        tapes = collect_tapes(api, selected, cutoff_ts, logger)
        tapes["settled_snapshot"] = settled_path.name
        tapes["selected_tickers"] = [m["ticker"] for m in selected]
        tape_path = save_immutable(tapes, args.snapshot_dir, TAPES_PREFIX)
        result["tapes_snapshot"] = tape_path.name
        result["tape_markets"] = len(tapes["tapes"])
    result["requests"] = api.requests
    result["retries"] = api.retries
    logger.log("phase2_fetch_finished", **result)
    sys.stdout.write(canonical_json(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
