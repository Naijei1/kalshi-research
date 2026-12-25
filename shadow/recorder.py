import argparse
import gzip
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from typing import Any

SHADOW_DIR = Path(__file__).resolve().parent
if str(SHADOW_DIR) not in sys.path:
    sys.path.insert(0, str(SHADOW_DIR))

from core import (
    LEDGER_PATH,
    MAKER_CHECK,
    MAKER_FILL,
    RULES_PATH,
    SETTLEMENT,
    SIGNAL,
    Candidate,
    SeriesIndex,
    append_ledger,
    book_matches,
    book_quote,
    build_signal,
    candidate_from_market,
    close_hours_bounds,
    iso_from_ts,
    ledger_hashes,
    listing_matches,
    load_rules,
    logged_keys,
    parse_ts,
    read_ledger,
    rules_sha256,
    select_books,
    strategy_order,
)
from logger import JsonlLogger, utc_now_iso
from models import OrderBook
from scorer import fold_ledger, maker_fill_from_trades, settlement_record

BASE_URL = "https://api.elections.kalshi.com/trade-api/v2"
USER_AGENT = "kalshi-shadow-recorder/1.0"
MAX_ATTEMPTS = 6
TIMEOUT_SECONDS = 60
LISTING_WINDOWS = 10
FETCH_WORKERS = 10
TRADE_PAGE_LIMIT = 1000
TRADE_MAX_PAGES = 5
LOG_PATH = SHADOW_DIR.parent / "logs" / "shadow_recorder.jsonl"
UNBOUNDED_HORIZON_HOURS = 43800
UNBOUNDED_WINDOWS = 40


class PublicApi:
    def __init__(self, logger: JsonlLogger, base_url: str = BASE_URL) -> None:
        self.logger = logger
        self.base_url = base_url
        self.requests = 0
        self.retries = 0

    def get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        query = urllib.parse.urlencode(sorted((params or {}).items()))
        url = f"{self.base_url}{path}" + (f"?{query}" if query else "")
        delay = 1.0
        for attempt in range(1, MAX_ATTEMPTS + 1):
            self.requests += 1
            request = urllib.request.Request(
                url,
                headers={"User-Agent": USER_AGENT, "Accept": "application/json", "Accept-Encoding": "gzip"},
            )
            try:
                with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                    body = response.read()
                    if response.headers.get("Content-Encoding") == "gzip":
                        body = gzip.decompress(body)
                return json.loads(body.decode("utf-8"))
            except urllib.error.HTTPError as error:
                if error.code == 404:
                    return {}
                if error.code not in (429, 500, 502, 503, 504) or attempt == MAX_ATTEMPTS:
                    self.logger.log("http_error", url=url, status=error.code, attempt=attempt)
                    raise
                self.retries += 1
            except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
                if attempt == MAX_ATTEMPTS:
                    self.logger.log("http_error", url=url, error=str(error), attempt=attempt)
                    raise
                self.retries += 1
            time.sleep(delay)
            delay *= 2
        raise RuntimeError("unreachable")


def split_windows(low: int, high: int, count: int) -> list[tuple[int, int]]:
    edges = [low + (high - low) * i // count for i in range(count + 1)]
    return [(edges[i] + (1 if i else 0), edges[i + 1]) for i in range(count)]


def close_windows(now_ts: float, rules: dict[str, Any], count: int = LISTING_WINDOWS) -> list[tuple[int, int | None]]:
    bounds = [close_hours_bounds(s) for s in rules["strategies"].values()]
    low = int(now_ts + min(b[0] for b in bounds) * 3600) - 1
    highs = [b[1] for b in bounds]
    if all(h is not None for h in highs):
        high = int(now_ts + max(highs) * 3600) + 1
        return split_windows(low, high, count)
    finite = [h for h in highs if h is not None]
    horizon_hours = max([float(UNBOUNDED_HORIZON_HOURS)] + [float(h) for h in finite])
    horizon = int(now_ts + horizon_hours * 3600) + 1
    windows: list[tuple[int, int | None]] = list(split_windows(low, horizon, UNBOUNDED_WINDOWS))
    windows.append((horizon + 1, None))
    return windows


def fetch_window(api: PublicApi, lo: int, hi: int | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    cursor = ""
    while True:
        params: dict[str, Any] = {
            "limit": 1000,
            "status": "open",
            "mve_filter": "exclude",
            "min_close_ts": lo,
        }
        if hi is not None:
            params["max_close_ts"] = hi
        if cursor:
            params["cursor"] = cursor
        page = api.get("/markets", params)
        out.extend(page.get("markets") or [])
        cursor = page.get("cursor") or ""
        if not cursor:
            break
    return out


def fetch_live_listing(api: PublicApi, now_ts: float, rules: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    series = list(api.get("/series").get("series") or [])
    windows = close_windows(now_ts, rules)
    workers = min(FETCH_WORKERS, len(windows))
    with ThreadPoolExecutor(workers) as pool:
        pages = list(pool.map(lambda w: fetch_window(api, w[0], w[1]), windows))
    markets: dict[str, dict[str, Any]] = {}
    for page in pages:
        for market in page:
            markets[str(market["ticker"])] = market
    return series, [markets[t] for t in sorted(markets)]


def fetch_books(api: PublicApi, tickers: list[str]) -> dict[str, dict[str, Any]]:
    def one(ticker: str) -> tuple[str, dict[str, Any]]:
        return ticker, api.get(f"/markets/{urllib.parse.quote(ticker, safe='')}/orderbook")

    with ThreadPoolExecutor(FETCH_WORKERS) as pool:
        return dict(pool.map(one, tickers))


def fetch_market(api: PublicApi, ticker: str) -> dict[str, Any]:
    return dict(api.get(f"/markets/{urllib.parse.quote(ticker, safe='')}").get("market") or {})


def fetch_trades(api: PublicApi, ticker: str, since_ts: float) -> list[dict[str, Any]]:
    trades: list[dict[str, Any]] = []
    cursor = ""
    pages = 0
    while pages < TRADE_MAX_PAGES:
        params: dict[str, Any] = {"ticker": ticker, "limit": TRADE_PAGE_LIMIT, "min_ts": int(since_ts)}
        if cursor:
            params["cursor"] = cursor
        page = api.get("/markets/trades", params)
        pages += 1
        batch = page.get("trades") or []
        trades.extend(batch)
        cursor = page.get("cursor") or ""
        if not cursor or not batch:
            break
    return trades


def snapshot_inputs(snapshot: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, tuple[str, str]], dict[str, Any]]:
    series = list(snapshot.get("series") or [])
    markets: list[dict[str, Any]] = []
    event_meta: dict[str, tuple[str, str]] = {}
    if snapshot.get("events"):
        for event in snapshot["events"]:
            event_ticker = str(event.get("event_ticker") or "")
            event_meta[event_ticker] = (str(event.get("series_ticker") or ""), str(event.get("category") or ""))
            for market in event.get("markets") or []:
                item = dict(market)
                item.setdefault("event_ticker", event_ticker)
                markets.append(item)
    else:
        markets = list(snapshot.get("markets") or [])
    books = dict(snapshot.get("orderbooks") or {})
    return series, markets, event_meta, books


def build_candidates(
    markets: list[dict[str, Any]],
    series: list[dict[str, Any]],
    event_meta: dict[str, tuple[str, str]] | None,
) -> list[Candidate]:
    index = SeriesIndex.from_api(series)
    candidates = [candidate_from_market(m, index, event_meta) for m in markets]
    candidates.sort(key=lambda c: c.ticker)
    return candidates


def update_open_entries(
    states: dict[tuple[str, str], dict[str, Any]],
    rules: dict[str, Any],
    rules_hash: str,
    timestamp: str,
    now_ts: float,
    market_lookup: Any,
    trades_lookup: Any,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    capture = rules["capture"]
    new_records: list[dict[str, Any]] = []
    stats = {"maker_checks": 0, "maker_fills": 0, "settlements": 0, "settlement_lookups": 0}
    open_states = [states[k] for k in sorted(states) if states[k]["status"] == "open"]
    maker_pending = [
        s
        for s in open_states
        if s["signal"].get("maker_eligible") and not s["maker_filled"]
    ]
    maker_pending.sort(key=lambda s: (s["last_maker_check"] or "", s["signal"]["timestamp"], s["signal"]["ticker"]))
    trade_cache: dict[str, list[dict[str, Any]]] = {}
    for state in maker_pending[: int(capture["max_maker_trade_checks_per_run"])]:
        signal = state["signal"]
        ticker = signal["ticker"]
        close_ts = parse_ts(signal["close_time"])
        if ticker not in trade_cache:
            since = parse_ts(signal["timestamp"]) or 0.0
            trade_cache[ticker] = trades_lookup(ticker, since)
        stats["maker_checks"] += 1
        until = now_ts
        fill = maker_fill_from_trades(signal, trade_cache[ticker], until_ts=until)
        new_records.append(
            {
                "record_type": MAKER_CHECK,
                "status": "open",
                "timestamp": timestamp,
                "rules_sha256": rules_hash,
                "strategy_id": signal["strategy_id"],
                "ticker": ticker,
                "passive_no_bid_price": signal.get("passive_no_bid_price"),
                "trades_examined": len(trade_cache[ticker]),
                "crossed": fill is not None,
                "before_close": close_ts is None or now_ts < close_ts,
            }
        )
        if fill is not None:
            state["maker_filled"] = True
            stats["maker_fills"] += 1
            new_records.append(
                {
                    "record_type": MAKER_FILL,
                    "status": "open",
                    "timestamp": timestamp,
                    "rules_sha256": rules_hash,
                    "strategy_id": signal["strategy_id"],
                    "ticker": ticker,
                    "passive_no_bid_price": signal.get("passive_no_bid_price"),
                    "fill_trade_ts": fill["fill_trade_ts"],
                    "fill_no_price": fill["fill_no_price"],
                    "fill_trade_id": fill["fill_trade_id"],
                    "crossing_trades": fill["crossing_trades"],
                }
            )
    settle_candidates = sorted(
        open_states,
        key=lambda s: (s["signal"]["close_time"], s["signal"]["strategy_id"], s["signal"]["ticker"]),
    )
    market_cache: dict[str, dict[str, Any]] = {}
    lookups = 0
    for state in settle_candidates:
        signal = state["signal"]
        ticker = signal["ticker"]
        if ticker not in market_cache:
            if lookups >= int(capture["max_settlement_lookups_per_run"]):
                continue
            market_cache[ticker] = market_lookup(ticker)
            lookups += 1
        market = market_cache[ticker]
        if not market:
            continue
        state_with_rules = dict(state)
        state_with_rules["rules"] = rules
        record = settlement_record(state_with_rules, market, timestamp, rules_hash)
        if record is not None:
            state["settlement"] = record
            state["status"] = "settled"
            stats["settlements"] += 1
            new_records.append(record)
    stats["settlement_lookups"] = lookups
    return new_records, stats


def run_capture(
    rules_path: Path,
    ledger_path: Path,
    snapshot_path: Path | None,
    api: PublicApi | None,
    now_iso: str | None = None,
) -> dict[str, Any]:
    started = time.time()
    rules = load_rules(rules_path)
    rules_hash = rules_sha256(rules_path)
    ledger = read_ledger(ledger_path)
    existing_hashes = ledger_hashes(ledger)
    if existing_hashes and existing_hashes != {rules_hash}:
        raise SystemExit(
            f"rules hash mismatch: ledger has {sorted(existing_hashes)} but rules file is {rules_hash}"
        )
    states = fold_ledger(ledger)
    if snapshot_path is not None:
        snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
        timestamp = now_iso or str(snapshot.get("fetched_at_utc"))
        series, markets, event_meta, books = snapshot_inputs(snapshot)
        snapshot_trades = dict(snapshot.get("trades") or {})
        snapshot_details = dict(snapshot.get("market_details") or {})
        source = f"replay:{snapshot_path.name}"

        def book_lookup(tickers: list[str]) -> dict[str, dict[str, Any]]:
            return {t: books[t] for t in tickers if t in books}

        def market_lookup(ticker: str) -> dict[str, Any]:
            return dict(snapshot_details.get(ticker) or {})

        def trades_lookup(ticker: str, since: float) -> list[dict[str, Any]]:
            return list(snapshot_trades.get(ticker) or [])
    else:
        if api is None:
            raise ValueError("live capture requires an api client")
        timestamp = now_iso or utc_now_iso()
        series, markets = fetch_live_listing(api, parse_ts(timestamp) or time.time(), rules)
        event_meta = None
        source = "live"

        def book_lookup(tickers: list[str]) -> dict[str, dict[str, Any]]:
            return fetch_books(api, tickers)

        def market_lookup(ticker: str) -> dict[str, Any]:
            return fetch_market(api, ticker)

        def trades_lookup(ticker: str, since: float) -> list[dict[str, Any]]:
            return fetch_trades(api, ticker, since)

    now_ts = parse_ts(timestamp)
    if now_ts is None:
        raise ValueError("capture timestamp missing")
    candidates = build_candidates(markets, series, event_meta)
    order = strategy_order(rules)
    by_strategy: dict[str, list[Candidate]] = {}
    for strategy_id in order:
        by_strategy[strategy_id] = [c for c in candidates if listing_matches(strategy_id, c, now_ts, rules)]
    logged = logged_keys(ledger)
    cap = int(rules["capture"]["max_orderbooks_per_capture"])
    selectable = by_strategy
    if snapshot_path is not None:
        selectable = {s: [c for c in by_strategy[s] if c.ticker in books] for s in order}
    targets = select_books(selectable, logged, cap, order, rules)
    books_raw = book_lookup(targets)
    by_ticker = {c.ticker: c for c in candidates}
    new_signals: list[dict[str, Any]] = []
    rejected_by_book = 0
    for ticker in targets:
        raw_book = books_raw.get(ticker)
        if raw_book is None:
            continue
        quote = book_quote(OrderBook.from_api(ticker, raw_book))
        candidate = by_ticker[ticker]
        for strategy_id in order:
            if candidate not in by_strategy[strategy_id]:
                continue
            if (strategy_id, ticker) in logged:
                continue
            if not book_matches(strategy_id, candidate, quote, now_ts, rules):
                rejected_by_book += 1
                continue
            new_signals.append(build_signal(strategy_id, candidate, quote, timestamp, rules, rules_hash, source))
            logged.add((strategy_id, ticker))
    updates, update_stats = update_open_entries(
        states, rules, rules_hash, timestamp, now_ts, market_lookup, trades_lookup
    )
    append_ledger(ledger_path, updates + new_signals)
    summary = {
        "timestamp": timestamp,
        "source": source,
        "rules_sha256": rules_hash,
        "rules_version": rules["version"],
        "listed_markets": len(markets),
        "listing_candidates": {s: len(by_strategy[s]) for s in order},
        "listing_candidates_unlogged": {
            s: sum(1 for c in by_strategy[s] if (s, c.ticker) not in logged_keys(ledger)) for s in order
        },
        "orderbooks_requested": len(targets),
        "orderbooks_received": len(books_raw),
        "rejected_by_book": rejected_by_book,
        "new_signals": {s: sum(1 for r in new_signals if r["strategy_id"] == s) for s in order},
        "updates": update_stats,
        "ledger_records_appended": len(updates) + len(new_signals),
        "elapsed_seconds": round(time.time() - started, 2),
        "new_signal_tickers": {s: [r["ticker"] for r in new_signals if r["strategy_id"] == s] for s in order},
    }
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true")
    mode.add_argument("--replay", default=None)
    parser.add_argument("--ledger", default=str(LEDGER_PATH))
    parser.add_argument("--rules", default=str(RULES_PATH))
    args = parser.parse_args(argv)
    logger = JsonlLogger(LOG_PATH)
    snapshot_path = None if args.replay is None else Path(args.replay)
    api = None if snapshot_path is not None else PublicApi(logger)
    summary = run_capture(Path(args.rules), Path(args.ledger), snapshot_path, api)
    if api is not None:
        summary["http_requests"] = api.requests
        summary["http_retries"] = api.retries
    logger.log("shadow_capture", **{k: v for k, v in summary.items() if k != "timestamp"})
    print(json.dumps(summary, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
