import re
from decimal import Decimal
from typing import Any

from discovery_common import cents, dec, dollars_to_units, fetch_json, median_decimal, non_sports_events

CROWDED_PREFIXES = (
    "KXBTC",
    "KXETH",
    "KXFED",
    "KXCPI",
    "KXHIGH",
    "KXPRES",
    "KXSENATE",
    "KXHOUSE",
    "KXINX",
    "KXNASDAQ",
)
MIN_ACTIVITY = Decimal(1000)
MIN_MEDIAN_SPREAD_UNITS = Decimal(400)
TOP_N = 15
MAX_RULES_CALLS = 15
MAX_PER_FAMILY = 1
PRIORITY_FAMILIES = (
    "carbon_arc_foot_traffic",
    "carbon_arc_point_of_sale",
    "carbon_arc_card_spend",
    "carbon_arc_app_downloads",
    "menu_price_index",
    "ski_resort_operations",
    "maritime_transits",
    "rotten_tomatoes",
    "netflix_charts",
    "billboard_charts",
    "youtube_charts",
    "disease_counts",
    "tsa_throughput",
    "aaa_gas_prices",
    "data_center_counts",
    "collectibles_prices",
    "local_home_values",
    "spotify_charts",
    "usda_food_prices",
    "drought_monitor",
    "carbon_arc_ad_spend",
    "ai_leaderboards",
    "power_grid_prices",
    "box_office",
)

NICHE_FAMILIES = (
    ("carbon_arc_foot_traffic", (r"foot traffic",)),
    ("carbon_arc_point_of_sale", (r"point of sale",)),
    ("carbon_arc_card_spend", (r"credit card spend", r"card spend")),
    ("carbon_arc_app_downloads", (r"app downloads",)),
    ("carbon_arc_ad_spend", (r"ad spend",)),
    ("menu_price_index", (r"spice data",)),
    ("ski_resort_operations", (r"ski resort", r"mountain closing", r"resort closing", r"\bski\b")),
    ("maritime_transits", (r"portwatch", r"\bhormuz\b", r"\bsuez\b", r"panama canal")),
    ("rotten_tomatoes", (r"rotten tomatoes",)),
    ("netflix_charts", (r"netflix .*(ranking|rank|top)", r"top 10 netflix", r"netflix top")),
    ("billboard_charts", (r"billboard",)),
    ("spotify_charts", (r"spotify", r"luminate")),
    ("youtube_charts", (r"youtube", r"subscirbers", r"subscribers")),
    ("disease_counts", (r"measles", r"gonorrhea", r"h5n1", r"ebola", r"\bcdc\b", r"influenza", r"disease")),
    ("tsa_throughput", (r"transportation security", r"\btsa\b")),
    ("aaa_gas_prices", (r"\baaa\b",)),
    ("local_home_values", (r"zillow",)),
    ("data_center_counts", (r"data center map", r"data center count")),
    ("collectibles_prices", (r"collectr", r"pokemon")),
    ("box_office", (r"box office mojo",)),
    ("ai_leaderboards", (r"livebench", r"artificial analysis", r"epoch ai", r"openrouter")),
    ("usda_food_prices", (r"\busda\b", r"chicken wing", r"fertilizer")),
    ("power_grid_prices", (r"\bpjm\b", r"\bercot\b")),
    ("drought_monitor", (r"drought",)),
)
TITLE_ONLY_FAMILIES = ("billboard_charts", "netflix_charts", "spotify_charts")
MAX_MEDIAN_SPREAD_UNITS = Decimal(4000)
MIN_TWO_SIDED = 3

def is_crowded(series_ticker: str) -> bool:
    upper = series_ticker.upper()
    return any(upper.startswith(prefix) for prefix in CROWDED_PREFIXES)


def source_text(sources: list[dict[str, Any]] | None) -> str:
    parts = []
    for source in sources or []:
        name = str(source.get("name") or "").strip()
        url = str(source.get("url") or "").strip()
        if name and url:
            parts.append(f"{name} ({url})")
        elif name or url:
            parts.append(name or url)
    return "; ".join(parts)


def family_for(series_ticker: str, title: str, sources: str, rules: str) -> str | None:
    title_text = title.lower()
    source_text_lower = sources.lower()
    combined = title_text + " " + source_text_lower
    for family, patterns in NICHE_FAMILIES:
        target = title_text if family in TITLE_ONLY_FAMILIES else combined
        if any(re.search(pattern, target) for pattern in patterns):
            if family == "ski_resort_operations" and "closing" not in title_text:
                continue
            return family
    return None


def two_sided_spread(market: dict[str, Any]) -> int | None:
    bid = dollars_to_units(market.get("yes_bid_dollars"))
    ask = dollars_to_units(market.get("yes_ask_dollars"))
    if bid is None or ask is None:
        return None
    if bid <= 0 or ask >= 10000 or ask <= bid:
        return None
    return ask - bid


def aggregate_series(snapshot: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    series_info = {str(s.get("ticker", "")): s for s in snapshot.get("series") or []}
    events = non_sports_events(snapshot)
    grouped: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = {}
    active_markets = 0
    for event in events:
        for market in event.get("markets") or []:
            if market.get("status") != "active":
                continue
            active_markets += 1
            grouped.setdefault(str(event.get("series_ticker") or ""), []).append((event, market))
    rows = []
    for series_ticker in sorted(grouped):
        pairs = grouped[series_ticker]
        spreads = [Decimal(s) for _, m in pairs if (s := two_sided_spread(m)) is not None]
        info = series_info.get(series_ticker, {})
        first_event, first_market = sorted(pairs, key=lambda p: str(p[1].get("ticker")))[0]
        event_sources = source_text(first_event.get("settlement_sources"))
        series_sources = source_text(info.get("settlement_sources"))
        rows.append(
            {
                "series_ticker": series_ticker,
                "category": str(first_event.get("category") or info.get("category") or "Unknown"),
                "series_title": str(info.get("title") or first_event.get("title") or ""),
                "frequency": str(info.get("frequency") or ""),
                "active_markets": len(pairs),
                "two_sided_markets": len(spreads),
                "median_spread_units": median_decimal(spreads),
                "open_interest": sum((dec(m.get("open_interest_fp")) for _, m in pairs), Decimal(0)),
                "volume_24h": sum((dec(m.get("volume_24h_fp")) for _, m in pairs), Decimal(0)),
                "volume_total": sum((dec(m.get("volume_fp")) for _, m in pairs), Decimal(0)),
                "event_sources": event_sources,
                "series_sources": series_sources,
                "example_ticker": str(first_market.get("ticker")),
                "example_title": str(first_market.get("title") or ""),
                "example_rules_primary": str(first_market.get("rules_primary") or ""),
                "example_rules_secondary": str(first_market.get("rules_secondary") or ""),
            }
        )
    counts = {
        "non_sports_events": len(events),
        "active_non_sports_markets": active_markets,
        "active_non_sports_series": len(rows),
    }
    return rows, counts


def eligible(row: dict[str, Any]) -> bool:
    if is_crowded(row["series_ticker"]):
        return False
    if row["median_spread_units"] is None or row["median_spread_units"] < MIN_MEDIAN_SPREAD_UNITS:
        return False
    if row["median_spread_units"] > MAX_MEDIAN_SPREAD_UNITS or row["two_sided_markets"] < MIN_TWO_SIDED:
        return False
    return row["open_interest"] >= MIN_ACTIVITY or row["volume_24h"] >= MIN_ACTIVITY


def niche_candidates(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for row in rows:
        if not eligible(row):
            continue
        family = family_for(
            row["series_ticker"],
            row["series_title"],
            row["event_sources"] + " " + row["series_sources"],
            row["example_rules_primary"],
        )
        if family is None:
            continue
        item = dict(row)
        item["family"] = family
        out.append(item)
    return out


def rank_key(row: dict[str, Any]) -> tuple[Any, ...]:
    activity = row["open_interest"] + row["volume_24h"]
    return (-row["median_spread_units"], -activity, row["series_ticker"])


def select_top(candidates: list[dict[str, Any]], top_n: int = TOP_N) -> list[dict[str, Any]]:
    ordered = sorted(candidates, key=rank_key)
    chosen: list[dict[str, Any]] = []
    used: set[str] = set()
    for family in PRIORITY_FAMILIES:
        members = [r for r in ordered if r["family"] == family]
        if not members:
            continue
        chosen.append(members[0])
        used.add(family)
        if len(chosen) == top_n:
            break
    return sorted(chosen, key=rank_key)


WHY_IGNORED = {
    "drought_monitor": "Settles on the weekly U.S. Drought Monitor category for one state; niche physical data.",
    "carbon_arc_foot_traffic": "Settles on a paid Carbon Arc location-data prism; capacity is a few tens of thousands of contracts and the index is revised on a vendor schedule funds do not model.",
    "carbon_arc_point_of_sale": "Settles on Carbon Arc point-of-sale growth for one brand; tiny book, vendor-specific methodology, not a standard macro series.",
    "carbon_arc_card_spend": "Settles on Carbon Arc card-spend estimates for one retailer; proprietary panel, thin liquidity.",
    "carbon_arc_app_downloads": "Settles on Carbon Arc app-download estimates; niche vendor metric with small open interest.",
    "carbon_arc_ad_spend": "Settles on Carbon Arc ad-spend estimates; obscure vendor series.",
    "menu_price_index": "Settles on Spice Data scraped menu prices; small monthly book and a source most funds never ingest.",
    "ski_resort_operations": "Settles on a single resort's season-closing announcement; tiny, seasonal, and operational rather than financial.",
    "maritime_transits": "Settles on IMF PortWatch transit calls; niche physical-flow data with a modest book.",
    "rotten_tomatoes": "Settles on a Rotten Tomatoes score at a fixed clock time; review-count dynamics, retail audience.",
    "netflix_charts": "Settles on Netflix weekly charts; entertainment audience, small size.",
    "billboard_charts": "Settles on Billboard chart positions; entertainment audience.",
    "spotify_charts": "Settles on Spotify or Luminate streaming charts; entertainment audience.",
    "youtube_charts": "Settles on YouTube Charts daily views, location-dependent display.",
    "disease_counts": "Settles on public-health case counts; niche epidemiology, modest size.",
    "tsa_throughput": "Settles on TSA checkpoint counts; public daily data but small books.",
    "aaa_gas_prices": "Settles on AAA regional gas prices; small books.",
    "local_home_values": "Settles on a Zillow local index; many small city books.",
    "data_center_counts": "Settles on Data Center Map counts; niche infrastructure tally.",
    "collectibles_prices": "Settles on Collectr card prices; hobby market.",
    "box_office": "Settles on Box Office Mojo counts.",
    "ai_leaderboards": "Settles on AI leaderboard scores.",
    "usda_food_prices": "Settles on USDA wholesale food or fertilizer prices; niche agricultural series.",
    "power_grid_prices": "Settles on a regional power hub price.",
}


def fetch_rules(series_ticker: str) -> dict[str, Any]:
    payload = fetch_json(
        "/events",
        {"series_ticker": series_ticker, "status": "open", "with_nested_markets": "true", "limit": 5},
    )
    if payload is None:
        return {"series_ticker": series_ticker, "fetched": False}
    events = sorted(payload.get("events") or [], key=lambda e: str(e.get("event_ticker")))
    markets = []
    for event in events:
        for market in event.get("markets") or []:
            markets.append((event, market))
    active = [pair for pair in markets if pair[1].get("status") in ("active", "open")]
    pool = active or markets
    if not pool:
        return {"series_ticker": series_ticker, "fetched": True, "markets_returned": 0}
    event, market = sorted(pool, key=lambda p: str(p[1].get("ticker")))[0]
    return {
        "series_ticker": series_ticker,
        "fetched": True,
        "markets_returned": len(markets),
        "event_ticker": event.get("event_ticker"),
        "settlement_sources": source_text(event.get("settlement_sources")),
        "market_ticker": market.get("ticker"),
        "market_title": market.get("title"),
        "rules_primary": market.get("rules_primary"),
        "rules_secondary": market.get("rules_secondary"),
    }


def public_row(row: dict[str, Any], fetched: dict[str, Any] | None) -> dict[str, Any]:
    rules_primary = row["example_rules_primary"]
    rules_secondary = row["example_rules_secondary"]
    settlement = row["event_sources"] or row["series_sources"]
    example_ticker = row["example_ticker"]
    example_title = row["example_title"]
    rules_origin = "snapshot_20261224T220451Z"
    if fetched and fetched.get("rules_primary"):
        rules_primary = str(fetched["rules_primary"])
        rules_secondary = str(fetched.get("rules_secondary") or "")
        settlement = str(fetched.get("settlement_sources") or settlement)
        example_ticker = str(fetched.get("market_ticker") or example_ticker)
        example_title = str(fetched.get("market_title") or example_title)
        rules_origin = "live_api"
    return {
        "series_ticker": row["series_ticker"],
        "family": row["family"],
        "category": row["category"],
        "series_title": row["series_title"],
        "example_ticker": example_ticker,
        "example_market": example_title,
        "active_markets": row["active_markets"],
        "two_sided_markets": row["two_sided_markets"],
        "median_spread_cents": cents(row["median_spread_units"]),
        "open_interest_contracts": str(row["open_interest"].quantize(Decimal("0.01"))),
        "volume_24h_contracts": str(row["volume_24h"].quantize(Decimal("0.01"))),
        "volume_total_contracts": str(row["volume_total"].quantize(Decimal("0.01"))),
        "settlement_source": settlement,
        "series_level_sources": row["series_sources"],
        "rules_primary": rules_primary,
        "rules_secondary": rules_secondary[:900],
        "rules_origin": rules_origin,
        "why_big_shops_ignore": WHY_IGNORED.get(row["family"], "Small, niche settlement source."),
    }


def run(snapshot: dict[str, Any], fetch: bool = True) -> dict[str, Any]:
    rows, counts = aggregate_series(snapshot)
    crowded = [r for r in rows if is_crowded(r["series_ticker"])]
    candidates = niche_candidates(rows)
    top = select_top(candidates)
    fetched: dict[str, dict[str, Any]] = {}
    calls = 0
    if fetch:
        for row in top[:MAX_RULES_CALLS]:
            fetched[row["series_ticker"]] = fetch_rules(row["series_ticker"])
            calls += 1
    family_counts: dict[str, int] = {}
    for row in candidates:
        family_counts[row["family"]] = family_counts.get(row["family"], 0) + 1
    return {
        "experiment": "niche_audit",
        "filters": {
            "excluded_crowded_prefixes": list(CROWDED_PREFIXES),
            "min_open_interest_or_volume_24h_contracts": str(MIN_ACTIVITY),
            "min_median_spread_cents": cents(MIN_MEDIAN_SPREAD_UNITS),
            "max_median_spread_cents": cents(MAX_MEDIAN_SPREAD_UNITS),
            "max_median_spread_reason": "median spreads above 40c are books with almost no two-sided quotes, not tradable width",
            "min_two_sided_markets": MIN_TWO_SIDED,
            "max_series_per_family": MAX_PER_FAMILY,
            "ranking": "one series per niche settlement family, families visited in a fixed priority order, and within a family the series with the widest median two-sided spread, then largest open interest plus 24h volume, then series ticker",
            "family_priority": list(PRIORITY_FAMILIES),
        },
        "counts": dict(
            counts,
            crowded_series_excluded=len(crowded),
            eligible_series=sum(1 for r in rows if eligible(r)),
            niche_candidate_series=len(candidates),
            rules_api_calls=calls,
            rules_api_successes=sum(1 for f in fetched.values() if f.get("rules_primary")),
        ),
        "niche_candidates_by_family": {k: family_counts[k] for k in sorted(family_counts)},
        "top_obscure_series": [public_row(row, fetched.get(row["series_ticker"])) for row in top],
        "all_niche_candidates": [
            {
                "series_ticker": r["series_ticker"],
                "family": r["family"],
                "category": r["category"],
                "series_title": r["series_title"],
                "median_spread_cents": cents(r["median_spread_units"]),
                "open_interest_contracts": str(r["open_interest"].quantize(Decimal("0.01"))),
                "volume_24h_contracts": str(r["volume_24h"].quantize(Decimal("0.01"))),
                "settlement_source": r["event_sources"] or r["series_sources"],
            }
            for r in sorted(candidates, key=rank_key)
        ],
    }
