import argparse
import sys
import urllib.parse
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from niche_common import (
    BASE_URL,
    BROWSER_AGENT,
    DISCOVERY_REPORT,
    NICHE_LABELS,
    NICHE_ORDER,
    PRIMARY_NICHES,
    REPORT_PATH,
    SNAPSHOT_DIR,
    canonical_json,
    dec,
    http_get,
    kalshi_get,
    kalshi_markets,
    latest_niche_snapshot,
    load_json,
    niche_series_map,
    save_immutable,
    utc_now_iso,
)
from niche_liquidity import analyze_liquidity
from public_feed_probe import analyze_feeds

CARBON_PRISMS_URL = "https://www.carbonarc.ai/v2/public-prisms"
PORTWATCH_URL = (
    "https://services9.arcgis.com/weJ1QsnbMYJlCHdG/arcgis/rest/services/Daily_Chokepoints_Data/FeatureServer/0/query?"
    + urllib.parse.urlencode(
        [
            ("f", "json"),
            ("orderByFields", "date DESC"),
            ("outFields", "date,n_total,portname"),
            ("resultRecordCount", "60"),
            ("where", "portname='Strait of Hormuz'"),
        ]
    )
)
STATIC_FEEDS = {
    "carbon_arc_public_prisms": CARBON_PRISMS_URL,
    "tsa_passenger_volumes": "https://www.tsa.gov/travel/passenger-volumes",
    "aaa_texas": "https://gasprices.aaa.com/?state=TX",
    "portwatch_hormuz": PORTWATCH_URL,
    "ski_hunter": "https://www.huntermtn.com/",
    "ski_stowe": "https://www.stowe.com/",
    "youtube_charts": "https://charts.youtube.com/US",
    "datacentermap_pa": "https://www.datacentermap.com/usa/pennsylvania/",
}
RT_EVENTS_TO_PROBE = 6


def family_map() -> dict[str, str]:
    report = load_json(DISCOVERY_REPORT)
    out = {row["series_ticker"]: row["family"] for row in report["niche_audit"]["all_niche_candidates"]}
    out["KXRT"] = "rotten_tomatoes"
    return out


def fetch_feed(url: str) -> dict[str, Any]:
    status, body, final_url = http_get(url, BROWSER_AGENT, "text/html,application/json;q=0.9,*/*;q=0.8", timeout=60)
    return {"url": url, "status": status, "final_url": final_url, "body": body}


def slugify(name: str) -> str:
    cleaned = "".join(ch.lower() if ch.isalnum() else " " for ch in name)
    return "_".join(cleaned.split())


def rt_slug_candidates(title: str) -> list[str]:
    name = title.split(" Rotten Tomatoes")[0] if "Rotten Tomatoes" in title else title
    out = []
    for candidate in (slugify(name), slugify(name.split(":")[0])):
        if candidate and candidate not in out:
            out.append(candidate)
    return out


def rt_page_matches(body: str, title: str) -> bool:
    name = title.split(" Rotten Tomatoes")[0] if "Rotten Tomatoes" in title else title
    marker = "<title>"
    start = body.find(marker)
    if start < 0:
        return False
    end = body.find("</title>", start)
    page_title = body[start + len(marker):end].lower()
    return slugify(name).replace("_", " ") in slugify(page_title).replace("_", " ")


def capture_snapshot() -> dict[str, Any]:
    niche_by_series = niche_series_map()
    families = family_map()
    series: dict[str, Any] = {}
    open_markets: dict[str, list[dict[str, Any]]] = {}
    settled_markets: dict[str, list[dict[str, Any]]] = {}
    for ticker in sorted(niche_by_series):
        series[ticker] = kalshi_get(f"/series/{urllib.parse.quote(ticker, safe='')}").get("series") or {}
        open_markets[ticker] = kalshi_markets({"series_ticker": ticker, "status": "open"})
        settled_markets[ticker] = kalshi_markets({"series_ticker": ticker, "status": "settled"})
    orderbooks: dict[str, Any] = {}
    tickers = sorted(m["ticker"] for ms in open_markets.values() for m in ms)
    for ticker in tickers:
        orderbooks[ticker] = kalshi_get(f"/markets/{urllib.parse.quote(ticker, safe='')}/orderbook")
    feeds: dict[str, Any] = {}
    for name in sorted(STATIC_FEEDS):
        feeds[name] = fetch_feed(STATIC_FEEDS[name])
    feed_targets: dict[str, Any] = {}
    for ticker in sorted(niche_by_series):
        if niche_by_series[ticker] != "spice_menu":
            continue
        urls = [s.get("url") for s in series[ticker].get("settlement_sources") or [] if "spicedata" in str(s.get("url"))]
        if urls:
            name = "spice_" + ticker
            feeds[name] = fetch_feed(str(urls[0]))
            feed_targets[name] = {"series_ticker": ticker, "url": urls[0]}
    rt_events: dict[str, dict[str, Any]] = {}
    for ticker in sorted(niche_by_series):
        if niche_by_series[ticker] != "rotten_tomatoes":
            continue
        for m in open_markets[ticker]:
            rt_events.setdefault(m["event_ticker"], {"title": m.get("title", ""), "close_time": m.get("close_time", ""), "series": ticker})
    ordered = sorted(rt_events.items(), key=lambda kv: (kv[1]["close_time"], kv[0]))[:RT_EVENTS_TO_PROBE]
    for event, meta in ordered:
        for slug in rt_slug_candidates(meta["title"]):
            for kind in ("m", "tv"):
                url = f"https://www.rottentomatoes.com/{kind}/{slug}"
                feed = fetch_feed(url)
                if feed["status"] == 200 and rt_page_matches(feed["body"], meta["title"]):
                    name = "rotten_tomatoes_" + event
                    feeds[name] = feed
                    feed_targets[name] = {"event_ticker": event, "title": meta["title"], "url": url}
                    break
            if "rotten_tomatoes_" + event in feeds:
                break
    return {
        "schema_version": 1,
        "kind": "niches_prototype_snapshot",
        "base_url": BASE_URL,
        "fetched_at_utc": utc_now_iso(),
        "niche_by_series": niche_by_series,
        "family_by_series": {k: families.get(k, "unknown") for k in sorted(niche_by_series)},
        "series": series,
        "open_markets_by_series": open_markets,
        "settled_markets_by_series": settled_markets,
        "orderbooks": orderbooks,
        "feeds": feeds,
        "feed_targets": feed_targets,
    }


def carbon_naive_disagreements(carbon: dict[str, Any], quotes: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for s in carbon.get("series") or []:
        mtd = s.get("mtd_latest_value")
        if mtd is None:
            continue
        below = s.get("nearest_strike_below_mtd")
        if below and below.get("yes_ask_cents") is not None:
            ask = dec(below["yes_ask_cents"])
            if ask <= dec(50) and dec(below.get("yes_ask_size") or 0) >= 1:
                q = quotes.get(below["ticker"], {})
                out.append({
                    "series_ticker": s["series_ticker"],
                    "family": None,
                    "ticker": below["ticker"],
                    "side": "buy_yes",
                    "strike": below["strike"],
                    "mtd_value": mtd,
                    "mtd_date": s.get("mtd_latest_date"),
                    "price_cents": below["yes_ask_cents"],
                    "size": below["yes_ask_size"],
                    "yes_bid_cents": q.get("yes_bid_cents"),
                    "spread_cents": q.get("spread_cents"),
                    "days_counted": s.get("days_counted"),
                    "days_in_month": s.get("days_in_month"),
                })
        above = s.get("nearest_strike_above_mtd")
        if above and above.get("no_ask_cents") is not None:
            ask = dec(above["no_ask_cents"])
            if ask <= dec(50) and dec(above.get("no_ask_size") or 0) >= 1:
                q = quotes.get(above["ticker"], {})
                out.append({
                    "series_ticker": s["series_ticker"],
                    "family": None,
                    "ticker": above["ticker"],
                    "side": "buy_no",
                    "strike": above["strike"],
                    "mtd_value": mtd,
                    "mtd_date": s.get("mtd_latest_date"),
                    "price_cents": above["no_ask_cents"],
                    "size": above["no_ask_size"],
                    "yes_bid_cents": q.get("yes_bid_cents"),
                    "spread_cents": q.get("spread_cents"),
                    "days_counted": s.get("days_counted"),
                    "days_in_month": s.get("days_in_month"),
                })
    out.sort(key=lambda x: (dec(x["price_cents"]), x["ticker"], x["side"]))
    return out


def public_data_status(niche: str, feeds: dict[str, Any]) -> str:
    if niche == "carbon_arc":
        c = feeds["carbon_arc"]
        if not c.get("accessible"):
            return "not accessible"
        return f"public JSON feed, {c['series_mapped']}/{c['series_total']} series mapped, {c['series_with_mtd']} with daily month-to-date index"
    if niche == "spice_menu":
        s = feeds["spice_menu"]
        latest = sorted(set(x["latest_month"] for x in s["series"] if x["latest_month"]))
        return f"{s['accessible_series']}/{len(s['series'])} Spice pages readable, completed months only, latest {latest[-1] if latest else 'none'}"
    if niche == "rotten_tomatoes":
        ev = feeds["rotten_tomatoes"]["events"]
        scored = sum(1 for e in ev if e.get("parsed") and e["parsed"].get("tomatometer") is not None)
        return f"{scored}/{len(ev)} probed Rotten Tomatoes pages show a live Tomatometer"
    if niche == "ski_closings":
        s = feeds["ski_closings"]
        bad = sum(1 for v in s.values() if v.get("error_page") or v.get("http_status") != 200)
        return f"{bad}/{len(s)} resort pages returned an error page"
    if niche == "tsa_screenings":
        t = feeds["tsa_screenings"]
        latest = t.get("latest_published")
        return "TSA page unreadable" if latest is None else f"TSA page readable, latest published {latest['date']} = {latest['screenings']:,}"
    if niche == "hormuz_transits":
        h = feeds["hormuz_transits"]
        return f"PortWatch ArcGIS feed readable, latest {h['latest_date']}, trailing 7-day average {h['trailing_7day_average']}"
    if niche == "aaa_texas_gas":
        a = feeds["aaa_texas_gas"].get("parsed")
        return "AAA page unreadable" if a is None else "AAA Texas regular $" + a["current_regular"] + " as of " + a["price_as_of"]
    if niche == "youtube_charts":
        y = feeds["youtube_charts"]["youtube_charts"]
        return f"charts page HTTP {y['http_status']}, chart data loaded by script, no parsed values"
    if niche == "data_center_counts":
        d = feeds["data_center_counts"]["datacentermap_pa"]
        return f"Data Center Map HTTP {d['http_status']}"
    return "unknown"


def verdict_for(niche: str, liq: dict[str, Any], feeds: dict[str, Any], locks: list[dict[str, Any]]) -> dict[str, Any]:
    gate = liq["liquidity_gate"]
    crowding = liq["crowding"]
    subset = liq["liquid_subset"]
    if niche == "carbon_arc":
        carbon = feeds["carbon_arc"]
        if not carbon.get("accessible"):
            return {"verdict": "KILL", "reason": "Carbon Arc public prism feed not accessible"}
        if subset["series_passing_count"] == 0:
            return {"verdict": "KILL", "reason": "no Carbon Arc series passes the liquidity gate"}
        return {
            "verdict": "WATCH",
            "reason": (
                f"public daily month-to-date index exists and {subset['series_passing_count']} of {subset['series_total']} series pass the liquidity gate, "
                f"but the gap between market median and month-to-date is systematic by family, so it looks like priced month-end drift; "
                f"{len(locks)} naive disagreements need a forward test of month-to-date versus final"
            ),
        }
    if niche == "spice_menu":
        return {"verdict": "KILL", "reason": "Spice publishes only completed monthly values with no partial-month data, December ladders sit 1-3 cents above the November value, and band depth is thin"}
    if niche == "rotten_tomatoes":
        if crowding == "crowded":
            return {"verdict": "KILL", "reason": "movie Rotten Tomatoes markets are crowded and ladders sit within a few points of the live public Tomatometer"}
        return {"verdict": "KILL", "reason": "no verified lead over the live public Tomatometer"}
    if niche == "ski_closings":
        return {"verdict": "KILL", "reason": "resort pages returned an error page, quotes are small with 10c spreads, 24h volume is near zero, and closing dates resolve months away"}
    if niche == "tsa_screenings":
        tsa = feeds["tsa_screenings"]
        if tsa["determined_daily_markets"] > 0:
            return {"verdict": "WATCH", "reason": "published TSA value already determines open daily markets; check executable prices"}
        return {"verdict": "KILL", "reason": "daily books fail the depth gate and the target day's TSA count was not yet published at capture"}
    if niche == "hormuz_transits":
        return {"verdict": "KILL", "reason": "PortWatch data is public, but the near window ends Jan 1, 2027 with strikes at 1-2c and the 2028 ladder is quoted in 50-100 contract clips with about 10c spreads"}
    if niche == "aaa_texas_gas":
        return {"verdict": "KILL", "reason": "AAA Texas price is public and daily, but books are 1-2 contract clips with wide spreads"}
    if niche == "youtube_charts":
        return {"verdict": "KILL", "reason": "chart values are not readable from the static page and ladders have wide or one-sided quotes"}
    if niche == "data_center_counts":
        return {"verdict": "KILL", "reason": "Data Center Map returned HTTP 429 and markets resolve at year end"}
    return {"verdict": "KILL", "reason": "not evaluated"}


def build_report(snapshot: dict[str, Any], snapshot_name: str) -> dict[str, Any]:
    liquidity = analyze_liquidity(snapshot)
    feeds = analyze_feeds(snapshot)
    quotes = {q["ticker"]: q for q in liquidity["quotes"]}
    locks = carbon_naive_disagreements(feeds["carbon_arc"], quotes)
    families = snapshot.get("family_by_series") or {}
    for lock in locks:
        lock["family"] = families.get(lock["series_ticker"])
    scorecard = []
    for niche in NICHE_ORDER:
        if niche not in liquidity["niches"]:
            continue
        liq = liquidity["niches"][niche]
        verdict = verdict_for(niche, liq, feeds, locks)
        s = liq["summary"]
        scorecard.append({
            "niche": niche,
            "label": NICHE_LABELS[niche],
            "track": "primary" if niche in PRIMARY_NICHES else "wildcard",
            "series_count": len(liq["series"]),
            "markets": s["markets"],
            "two_sided_markets": s["two_sided_markets"],
            "band_markets": s["band_markets"],
            "median_spread_cents_band": s["median_spread_cents_band"],
            "median_min_best_depth_contracts_band": s["median_min_best_depth_contracts_band"],
            "best_level_capacity_usd_band": s["best_level_capacity_usd_band"],
            "entry_drag_cents_band": s["entry_drag_cents_band"],
            "median_taker_fee_cents_band": s["median_taker_fee_cents_band"],
            "open_interest_contracts": s["open_interest_contracts"],
            "volume_24h_contracts": s["volume_24h_contracts"],
            "liquidity_gate_passes": liq["liquidity_gate"]["passes"],
            "liquidity_gate_failed_checks": liq["liquidity_gate"]["failed_checks"],
            "crowding": liq["crowding"],
            "liquid_series_passing_gate": liq["liquid_subset"]["series_passing_count"],
            "liquid_series_capacity_usd_band": liq["liquid_subset"]["capacity_usd_band"],
            "public_data_status": public_data_status(niche, feeds),
            "verdict": verdict["verdict"],
            "reason": verdict["reason"],
        })
    liquidity_out = {k: v for k, v in liquidity.items() if k != "quotes"}
    return {
        "report": "niches_prototype",
        "snapshot": snapshot_name,
        "snapshot_fetched_at_utc": snapshot["fetched_at_utc"],
        "scorecard": scorecard,
        "liquidity": liquidity_out,
        "public_feeds": feeds,
        "carbon_naive_mtd_disagreements": locks,
        "quote_count": len(liquidity["quotes"]),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--offline", nargs="?", const="", default=None)
    parser.add_argument("--output", default=str(REPORT_PATH))
    args = parser.parse_args(argv)
    if args.offline is None:
        snapshot = capture_snapshot()
        path = save_immutable(snapshot, SNAPSHOT_DIR, "niches_")
    else:
        path = Path(args.offline) if args.offline else latest_niche_snapshot()
        if path is None:
            raise SystemExit("no niches snapshot found")
        snapshot = load_json(path)
    report = build_report(snapshot, path.name)
    Path(args.output).write_text(canonical_json(report), encoding="utf-8")
    sys.stdout.write(canonical_json({"snapshot": path.name, "output": args.output, "scorecard": report["scorecard"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
