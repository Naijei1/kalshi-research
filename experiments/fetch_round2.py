import argparse
import gzip
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from typing import Any

from common import (
    DEFAULT_LIVE_SNAPSHOT,
    ROOT,
    PublicApi,
    canonical_json,
    load_json,
    parse_price,
    save_immutable,
    series_categories,
)
from fetch_phase2 import collect_tapes, evenly_spaced
from logger import JsonlLogger, utc_now_iso

SETTLED_SNAPSHOT = ROOT / "snapshots" / "phase2_settled_20261224T233141Z.json"
BASE_TAPES_SNAPSHOT = ROOT / "snapshots" / "phase2_tapes_20261224T234704Z.json"
ROUND2_TAPES_PREFIX = "round2_tapes_"
ROUND2_EXTERNAL_PREFIX = "round2_external_"
EXP1_TARGET = 200
EXP1_MONTH_TARGETS = (("2026-10", 40), ("2026-11", 80), ("2026-12", 80))
EXP1_CATEGORIES = (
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
MENTIONS_TARGET = 200
LIVE_BOOK_TARGET = 25
LIVE_BOOK_CATEGORIES = (
    "Climate and Weather",
    "Crypto",
    "Economics",
    "Mentions",
    "Politics",
    "Entertainment",
    "Financials",
    "Science and Technology",
)
WEATHER_SERIES = (
    ("KXHIGHNY", "KNYC", "NYC", -5),
    ("KXHIGHAUS", "KAUS", "AUS", -6),
    ("KXHIGHDEN", "KDEN", "DEN", -7),
    ("KXHIGHCHI", "KMDW", "MDW", -6),
    ("KXHIGHMIA", "KMIA", "MIA", -5),
    ("KXHIGHLAX", "KLAX", "LAX", -8),
)
WEATHER_DATE_TOKEN = "26DEC24"
POLYMARKET_URL = "https://gamma-api.polymarket.com/events"
POLYMARKET_PAGES = 3
POLYMARKET_PAGE_SIZE = 100
METAR_URL = "https://aviationweather.gov/api/data/metar?ids=KNYC,KAUS,KDEN,KMDW,KMIA,KLAX&format=json&hours=30"
IEM_URL = (
    "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py?station=NYC&station=AUS&station=DEN"
    "&station=MDW&station=MIA&station=LAX&data=tmpf&year1=2026&month1=12&day1=24&year2=2026&month2=12&day2=25"
    "&tz=UTC&format=onlycomma&latlon=no&missing=M&trace=T&direct=no&report_type=1&report_type=2"
)
WORKERS = 6
CROSS_VENUE_KALSHI_EVENTS = (
    "KXFEDDECISION-27JAN",
    "KXFEDDECISION-27MAR",
    "KXFEDDECISION-27JUN",
    "KXCPIYOY-26DEC",
    "KXPRESNOMD-28",
    "KXPRESNOMR-28",
    "KXPRESPERSON-28",
    "KXFRENCHPRES-27",
    "KXLLM1-26DEC31",
    "KXTRUMPOUT27-27",
    "KXRECSSNBER-26",
    "KXALIENS-27",
    "KXBTCD-26DEC2517",
)
LONGSHOT_LOW = 100
LONGSHOT_HIGH = 1000


def month_of(market: dict[str, Any]) -> str:
    return str(market.get("close_time") or "")[:7]


def allocate(available: dict[Any, int], target: int, keys: list[Any]) -> dict[Any, int]:
    quotas = {k: 0 for k in keys}
    remaining = target
    while remaining > 0:
        open_keys = [k for k in keys if quotas[k] < available.get(k, 0)]
        if not open_keys:
            break
        share = max(1, remaining // len(open_keys))
        for k in open_keys:
            if remaining <= 0:
                break
            add = min(share, available.get(k, 0) - quotas[k], remaining)
            quotas[k] += add
            remaining -= add
    return quotas


def select_exp1_markets(markets: list[dict[str, Any]], exclude: set[str], target: int = EXP1_TARGET) -> list[dict[str, Any]]:
    pool = [m for m in markets if m["ticker"] not in exclude and m["category"] in EXP1_CATEGORIES]
    by_month: dict[str, list[dict[str, Any]]] = {}
    for m in pool:
        by_month.setdefault(month_of(m), []).append(m)
    month_avail = {month: len(by_month.get(month, [])) for month, _ in EXP1_MONTH_TARGETS}
    planned = sum(want for _, want in EXP1_MONTH_TARGETS)
    month_quota = {month: min((want * target) // planned, month_avail[month]) for month, want in EXP1_MONTH_TARGETS}
    shortfall = target - sum(month_quota.values())
    if shortfall > 0:
        extra = allocate({m: month_avail[m] - month_quota[m] for m in month_quota}, shortfall, [m for m, _ in EXP1_MONTH_TARGETS])
        for m in month_quota:
            month_quota[m] += extra[m]
    chosen: list[dict[str, Any]] = []
    for month, _ in EXP1_MONTH_TARGETS:
        group = by_month.get(month, [])
        by_cat: dict[str, list[dict[str, Any]]] = {}
        for m in group:
            by_cat.setdefault(m["category"], []).append(m)
        cats = [c for c in EXP1_CATEGORIES if c in by_cat]
        quotas = allocate({c: len(by_cat[c]) for c in cats}, month_quota[month], cats)
        for c in cats:
            ordered = sorted(by_cat[c], key=lambda m: m["ticker"])
            chosen.extend(evenly_spaced(ordered, quotas[c]))
    chosen.sort(key=lambda m: m["ticker"])
    return chosen


def select_mentions_markets(markets: list[dict[str, Any]], exclude: set[str], target: int = MENTIONS_TARGET) -> list[dict[str, Any]]:
    pool = [m for m in markets if m["category"] == "Mentions" and m["ticker"] not in exclude]
    by_month: dict[str, list[dict[str, Any]]] = {}
    for m in pool:
        by_month.setdefault(month_of(m), []).append(m)
    months = sorted(by_month)
    total = len(pool)
    if total <= target:
        chosen = list(pool)
    else:
        quotas = {m: min(len(by_month[m]), (target * len(by_month[m])) // total) for m in months}
        left = target - sum(quotas.values())
        extra = allocate({m: len(by_month[m]) - quotas[m] for m in months}, left, months)
        for m in months:
            quotas[m] += extra[m]
        chosen = []
        for m in months:
            ordered = sorted(by_month[m], key=lambda x: x["ticker"])
            chosen.extend(evenly_spaced(ordered, quotas[m]))
    chosen.sort(key=lambda m: m["ticker"])
    return chosen


def series_category_map(live: dict[str, Any]) -> dict[str, str]:
    out = {}
    for raw in live.get("series") or []:
        out[str(raw.get("ticker", ""))] = str(raw.get("category") or "")
    return out


def event_category(event: dict[str, Any], series_cats: dict[str, str]) -> str:
    return str(event.get("category") or series_cats.get(str(event.get("series_ticker") or ""), "") or "")


def live_longshot_candidates(live: dict[str, Any]) -> list[dict[str, Any]]:
    cats = series_category_map(live)
    sports_series = series_categories(live.get("series") or [])
    out = []
    for event in live.get("events") or []:
        category = event_category(event, cats)
        names = [category] + list(sports_series.get(str(event.get("series_ticker") or ""), ()))
        if any(n.strip().lower() == "sports" for n in names):
            continue
        for m in event.get("markets") or []:
            if str(m.get("status") or "") != "active":
                continue
            yes_ask = parse_price(m.get("yes_ask_dollars"))
            if yes_ask is None or not (LONGSHOT_LOW <= yes_ask <= LONGSHOT_HIGH):
                continue
            out.append(
                {
                    "ticker": str(m["ticker"]),
                    "category": category or "Unknown",
                    "series_ticker": str(event.get("series_ticker") or ""),
                    "yes_bid": parse_price(m.get("yes_bid_dollars")),
                    "yes_ask": yes_ask,
                }
            )
    out.sort(key=lambda r: r["ticker"])
    return out


def select_live_books(candidates: list[dict[str, Any]], target: int = LIVE_BOOK_TARGET) -> list[str]:
    by_cat: dict[str, list[dict[str, Any]]] = {}
    for c in candidates:
        if c["category"] in LIVE_BOOK_CATEGORIES:
            by_cat.setdefault(c["category"], []).append(c)
    cats = [c for c in LIVE_BOOK_CATEGORIES if c in by_cat]
    quotas = allocate({c: len(by_cat[c]) for c in cats}, target, cats)
    chosen: list[str] = []
    for c in cats:
        group = sorted(by_cat[c], key=lambda r: r["ticker"])
        with_bid = [r for r in group if (r["yes_bid"] or 0) > 0]
        without_bid = [r for r in group if (r["yes_bid"] or 0) <= 0]
        want_with = (quotas[c] + 1) // 2 if without_bid else quotas[c]
        want_with = min(want_with, len(with_bid))
        picks = evenly_spaced(with_bid, want_with)
        picks += evenly_spaced(without_bid, min(quotas[c] - len(picks), len(without_bid)))
        if len(picks) < quotas[c]:
            rest = [r for r in group if r not in picks]
            picks += evenly_spaced(rest, quotas[c] - len(picks))
        chosen.extend(r["ticker"] for r in picks)
    return sorted(set(chosen))


def fetch_orderbook(api: PublicApi, ticker: str) -> dict[str, Any]:
    try:
        return api.get(f"/markets/{ticker}/orderbook")
    except urllib.error.HTTPError as error:
        return {"error_status": error.code}


def fetch_many_orderbooks(api: PublicApi, tickers: list[str]) -> dict[str, Any]:
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        results = list(pool.map(lambda t: fetch_orderbook(api, t), tickers))
    return {t: r for t, r in zip(tickers, results)}


def fetch_weather_markets(api: PublicApi) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for series, _, _, _ in WEATHER_SERIES:
        markets, _ = api.paginate("/markets", {"series_ticker": series, "status": "open", "limit": 200}, "markets", 2)
        kept = []
        for m in markets:
            if WEATHER_DATE_TOKEN not in str(m.get("ticker") or ""):
                continue
            kept.append(
                {
                    "ticker": str(m["ticker"]),
                    "event_ticker": str(m.get("event_ticker") or ""),
                    "series_ticker": series,
                    "status": str(m.get("status") or ""),
                    "strike_type": str(m.get("strike_type") or ""),
                    "floor_strike": None if m.get("floor_strike") is None else str(m.get("floor_strike")),
                    "cap_strike": None if m.get("cap_strike") is None else str(m.get("cap_strike")),
                    "yes_sub_title": str(m.get("yes_sub_title") or ""),
                    "yes_bid": parse_price(m.get("yes_bid_dollars")),
                    "yes_ask": parse_price(m.get("yes_ask_dollars")),
                    "yes_bid_size": str(m.get("yes_bid_size_fp") or "0"),
                    "yes_ask_size": str(m.get("yes_ask_size_fp") or "0"),
                    "close_time": str(m.get("close_time") or ""),
                    "rules_primary": str(m.get("rules_primary") or ""),
                }
            )
        kept.sort(key=lambda r: r["ticker"])
        out[series] = kept
    return out


def http_get_bytes(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "kalshi-round2-experiments/1.0", "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(request, timeout=90) as response:
        body = response.read()
        if response.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
    return body


def fetch_polymarket() -> dict[str, Any]:
    pages = []
    for page_index in range(POLYMARKET_PAGES):
        url = (
            f"{POLYMARKET_URL}?active=true&closed=false&limit={POLYMARKET_PAGE_SIZE}"
            f"&offset={page_index * POLYMARKET_PAGE_SIZE}&order=volume24hr&ascending=false"
        )
        raw = json_loads(http_get_bytes(url))
        events = []
        for e in raw if isinstance(raw, list) else []:
            markets = []
            for m in e.get("markets") or []:
                markets.append(
                    {
                        "question": str(m.get("question") or ""),
                        "groupItemTitle": str(m.get("groupItemTitle") or ""),
                        "outcomes": m.get("outcomes"),
                        "outcomePrices": m.get("outcomePrices"),
                        "bestBid": m.get("bestBid"),
                        "bestAsk": m.get("bestAsk"),
                        "lastTradePrice": m.get("lastTradePrice"),
                        "closed": bool(m.get("closed", False)),
                        "active": bool(m.get("active", False)),
                        "endDate": str(m.get("endDate") or ""),
                        "slug": str(m.get("slug") or ""),
                    }
                )
            events.append(
                {
                    "title": str(e.get("title") or ""),
                    "slug": str(e.get("slug") or ""),
                    "endDate": str(e.get("endDate") or ""),
                    "tags": sorted(str(t.get("label") or "") for t in (e.get("tags") or [])),
                    "volume24hr": str(e.get("volume24hr") or "0"),
                    "markets": markets,
                }
            )
        pages.append({"url": url, "events": events})
    return {"pages": pages}


def json_loads(body: bytes) -> Any:
    import json

    return json.loads(body.decode("utf-8"))


def fetch_metar() -> dict[str, Any]:
    try:
        data = json_loads(http_get_bytes(METAR_URL))
        rows = []
        for r in data if isinstance(data, list) else []:
            rows.append(
                {
                    "icaoId": str(r.get("icaoId") or ""),
                    "obsTime": r.get("obsTime"),
                    "temp": r.get("temp"),
                    "maxT": r.get("maxT"),
                    "metarType": str(r.get("metarType") or ""),
                    "rawOb": str(r.get("rawOb") or ""),
                }
            )
        rows.sort(key=lambda r: (r["icaoId"], int(r["obsTime"] or 0), r["rawOb"]))
        return {"url": METAR_URL, "ok": True, "rows": rows}
    except (urllib.error.URLError, TimeoutError, ValueError) as error:
        return {"url": METAR_URL, "ok": False, "error": str(error), "rows": []}


def fetch_iem() -> dict[str, Any]:
    try:
        text = http_get_bytes(IEM_URL).decode("utf-8")
        return {"url": IEM_URL, "ok": True, "csv": text}
    except (urllib.error.URLError, TimeoutError) as error:
        return {"url": IEM_URL, "ok": False, "error": str(error), "csv": ""}


def fetch_tapes(api: PublicApi, settled: dict[str, Any], base_tapes: dict[str, Any], logger: JsonlLogger) -> dict[str, Any]:
    already = set(base_tapes["tapes"])
    exp1 = select_exp1_markets(settled["markets"], already)
    exp1_tickers = {m["ticker"] for m in exp1}
    mentions = select_mentions_markets(settled["markets"], already | exp1_tickers)
    selected = {m["ticker"]: m for m in exp1}
    for m in mentions:
        selected.setdefault(m["ticker"], m)
    ordered = [selected[t] for t in sorted(selected)]
    cutoff = api.get("/historical/cutoff")
    from common import parse_ts

    cutoff_ts = parse_ts(cutoff.get("trades_created_ts"))
    chunks = [ordered[i::WORKERS] for i in range(WORKERS)]

    def work(chunk: list[dict[str, Any]]) -> dict[str, Any]:
        worker_api = PublicApi(logger, pause_seconds=0.05)
        return collect_tapes(worker_api, chunk, cutoff_ts, logger)

    tapes: dict[str, Any] = {}
    sources: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for part in pool.map(work, chunks):
            tapes.update(part["tapes"])
            sources.update(part["sources"])
    return {
        "schema_version": 1,
        "kind": "round2_trade_tapes",
        "base_url": api.base_url,
        "fetched_at_utc": utc_now_iso(),
        "cutoff_ts": cutoff_ts,
        "settled_snapshot": SETTLED_SNAPSHOT.name,
        "base_tapes_snapshot": BASE_TAPES_SNAPSHOT.name,
        "exp1_selected_tickers": sorted(exp1_tickers),
        "mentions_selected_tickers": sorted(m["ticker"] for m in mentions),
        "sources": {k: sources[k] for k in sorted(sources)},
        "tapes": {k: tapes[k] for k in sorted(tapes)},
    }


def fetch_cross_venue_kalshi(api: PublicApi) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for event_ticker in CROSS_VENUE_KALSHI_EVENTS:
        page = api.get("/markets", {"event_ticker": event_ticker, "limit": 200})
        rows = []
        for m in page.get("markets") or []:
            rows.append(
                {
                    "ticker": str(m["ticker"]),
                    "event_ticker": event_ticker,
                    "status": str(m.get("status") or ""),
                    "yes_sub_title": str(m.get("yes_sub_title") or ""),
                    "title": str(m.get("title") or ""),
                    "strike_type": str(m.get("strike_type") or ""),
                    "floor_strike": None if m.get("floor_strike") is None else str(m.get("floor_strike")),
                    "cap_strike": None if m.get("cap_strike") is None else str(m.get("cap_strike")),
                    "yes_bid": parse_price(m.get("yes_bid_dollars")),
                    "yes_ask": parse_price(m.get("yes_ask_dollars")),
                    "yes_bid_size": str(m.get("yes_bid_size_fp") or "0"),
                    "yes_ask_size": str(m.get("yes_ask_size_fp") or "0"),
                    "close_time": str(m.get("close_time") or ""),
                    "rules_primary": str(m.get("rules_primary") or ""),
                }
            )
        rows.sort(key=lambda r: r["ticker"])
        out[event_ticker] = rows
    return out


def fetch_external(api: PublicApi, live: dict[str, Any], logger: JsonlLogger) -> dict[str, Any]:
    candidates = live_longshot_candidates(live)
    book_tickers = select_live_books(candidates)
    books = fetch_many_orderbooks(api, book_tickers)
    cross_venue_kalshi = fetch_cross_venue_kalshi(api)
    weather = fetch_weather_markets(api)
    weather_tickers = sorted(m["ticker"] for rows in weather.values() for m in rows)
    weather_books = fetch_many_orderbooks(api, weather_tickers)
    polymarket = fetch_polymarket()
    metar = fetch_metar()
    iem = fetch_iem()
    logger.log(
        "round2_external_fetched",
        live_books=len(books),
        weather_markets=len(weather_tickers),
        polymarket_events=sum(len(p["events"]) for p in polymarket["pages"]),
        metar_rows=len(metar["rows"]),
    )
    return {
        "schema_version": 1,
        "kind": "round2_external",
        "fetched_at_utc": utc_now_iso(),
        "live_snapshot": DEFAULT_LIVE_SNAPSHOT.name,
        "live_longshot_book_tickers": book_tickers,
        "live_longshot_orderbooks": books,
        "weather_markets": weather,
        "cross_venue_kalshi": cross_venue_kalshi,
        "cross_venue_kalshi_fetched_at_utc": utc_now_iso(),
        "weather_orderbooks": weather_books,
        "polymarket": polymarket,
        "metar": metar,
        "iem_asos": iem,
        "weather_series": [list(w) for w in WEATHER_SERIES],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fetch_round2")
    parser.add_argument("--snapshot-dir", type=Path, default=ROOT / "snapshots")
    parser.add_argument("--log", type=Path, default=ROOT / "logs" / "round2.jsonl")
    parser.add_argument("--skip-tapes", action="store_true")
    parser.add_argument("--skip-external", action="store_true")
    args = parser.parse_args(argv)
    logger = JsonlLogger(args.log)
    api = PublicApi(logger)
    result: dict[str, Any] = {}
    if not args.skip_tapes:
        settled = load_json(SETTLED_SNAPSHOT)
        base_tapes = load_json(BASE_TAPES_SNAPSHOT)
        tapes = fetch_tapes(api, settled, base_tapes, logger)
        path = save_immutable(tapes, args.snapshot_dir, ROUND2_TAPES_PREFIX)
        result["round2_tapes_snapshot"] = path.name
        result["round2_tape_markets"] = len(tapes["tapes"])
        result["exp1_selected"] = len(tapes["exp1_selected_tickers"])
        result["mentions_selected"] = len(tapes["mentions_selected_tickers"])
    if not args.skip_external:
        live = load_json(DEFAULT_LIVE_SNAPSHOT)
        external = fetch_external(api, live, logger)
        path = save_immutable(external, args.snapshot_dir, ROUND2_EXTERNAL_PREFIX)
        result["round2_external_snapshot"] = path.name
    result["requests"] = api.requests
    sys.stdout.write(canonical_json(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
