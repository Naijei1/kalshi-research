import re
from decimal import Decimal
from typing import Any

from common import parse_ts
from dataset import build_dataset, priced_rows
from strategies import buy_no_pnl, buy_yes_pnl

from common import FeeModel
from discovery_common import cents, dollars_to_units, ratio

EARNINGS_PREFIX = "KXEARNINGSMENTION"
EXAMPLE_COMPANIES = ("BA", "BAC", "NFLX", "ZS", "HLT", "PSKY", "AAPL", "TSLA", "META", "JPM")
GENERIC_TERMS = (
    "tariff",
    "headwind",
    "tailwind",
    "artificial intelligence",
    "ai",
    "inflation",
    "inflationary",
    "recession",
    "china",
    "chinese",
    "iran",
    "middle east",
    "supply chain",
    "automation",
    "automated",
    "dividend",
    "buyback",
    "buy back",
    "holiday",
    "openai",
    "chatgpt",
    "nvidia",
    "anthropic",
    "claude",
    "government",
    "affordability",
    "deflation",
    "regulation",
    "regulatory",
    "layoff",
    "layoffs",
    "interest rate",
    "consumer",
    "guidance",
    "data center",
    "generative ai",
    "gen ai",
    "agentic",
    "robotics",
    "robot",
)
PRICE_BUCKETS = (
    ("1-20c", 0, 2000),
    ("20-40c", 2000, 4000),
    ("40-60c", 4000, 6000),
    ("60-80c", 6000, 8000),
    ("80-99c", 8000, 10001),
)


def company_from_title(title: str) -> str:
    match = re.match(r"What will (.+?) say during", title or "")
    return match.group(1).strip() if match else (title or "")


def normalize_keyword(keyword: str) -> str:
    text = (keyword or "").lower().replace("\u2019", "'")
    text = re.sub(r"\(\d+\+ times\)", " ", text)
    parts = [p.strip() for p in text.split("/") if p.strip()]
    parts = [re.sub(r"[^a-z0-9+ ]", "", p).strip() for p in parts]
    parts = sorted(set(p for p in parts if p))
    return " / ".join(parts)


def keyword_type(keyword: str) -> str:
    if re.search(r"\(\d+\+ times\)", keyword or ""):
        return "repeat_count_threshold"
    normalized = normalize_keyword(keyword)
    tokens = set()
    for part in normalized.split(" / "):
        tokens.add(part)
    if any(term in tokens for term in GENERIC_TERMS):
        return "generic_buzzword"
    return "company_specific"


def settled_earnings_mentions(settled: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for m in settled["markets"]:
        if not str(m["series_ticker"]).startswith(EARNINGS_PREFIX) or m["result"] not in ("yes", "no"):
            continue
        keyword = str(m.get("yes_sub_title") or "")
        out.append(
            {
                "ticker": m["ticker"],
                "event_ticker": m["event_ticker"],
                "series_ticker": m["series_ticker"],
                "company": company_from_title(str(m.get("event_title") or m.get("title") or "")),
                "keyword": keyword,
                "normalized": normalize_keyword(keyword),
                "type": keyword_type(keyword),
                "yes": 1 if m["result"] == "yes" else 0,
                "close_ts": parse_ts(m.get("close_time")),
                "volume": Decimal(str(m.get("volume") or 0)),
            }
        )
    return out


def rate_summary(rows: list[dict[str, Any]], price_key: str | None = None) -> dict[str, Any]:
    n = len(rows)
    out = {
        "markets": n,
        "events": len({r["event_ticker"] for r in rows}),
        "yes_settled": sum(r["yes"] for r in rows),
        "realized_yes_rate": ratio(sum(r["yes"] for r in rows), n),
    }
    if price_key is not None:
        priced = [r for r in rows if r.get(price_key) is not None]
        out["priced_markets"] = len(priced)
        if priced:
            mean_p = sum(Decimal(r[price_key]) for r in priced) / Decimal(len(priced))
            realized = Decimal(sum(r["yes"] for r in priced)) / Decimal(len(priced))
            brier = sum(((Decimal(r[price_key]) / Decimal(10000) - Decimal(r["yes"])) ** 2 for r in priced), Decimal(0)) / Decimal(len(priced))
            out["mean_implied_yes_cents"] = cents(mean_p)
            out["priced_realized_yes_rate"] = str(realized.quantize(Decimal("0.0001")))
            out["realized_minus_implied_cents"] = cents(realized * Decimal(10000) - mean_p)
            out["brier_score"] = str(brier.quantize(Decimal("0.00001")))
    return out


def keyword_table(rows: list[dict[str, Any]], price_key: str | None, min_count: int = 3) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        groups.setdefault(r["normalized"], []).append(r)
    out = []
    for key in sorted(groups):
        members = groups[key]
        if len(members) < min_count:
            continue
        item = {"keyword": key, "type": members[0]["type"], "companies": len({m["company"] for m in members})}
        item.update(rate_summary(members, price_key))
        out.append(item)
    out.sort(key=lambda x: (-x["markets"], x["keyword"]))
    return out


def type_table(rows: list[dict[str, Any]], price_key: str | None) -> list[dict[str, Any]]:
    out = []
    for kind in ("generic_buzzword", "company_specific", "repeat_count_threshold"):
        members = [r for r in rows if r["type"] == kind]
        item = {"type": kind}
        item.update(rate_summary(members, price_key))
        out.append(item)
    return out


def bucket_table(rows: list[dict[str, Any]], price_key: str) -> list[dict[str, Any]]:
    out = []
    for name, low, high in PRICE_BUCKETS:
        members = [r for r in rows if r.get(price_key) is not None and low <= r[price_key] < high]
        item = {"bucket": name}
        item.update(rate_summary(members, price_key))
        short = []
        for r in members:
            gross, net = buy_no_pnl(r[price_key], r["yes"], r["fee"], maker=False)
            short.append(net)
        item["short_yes_buy_no_taker_net_ev_cents"] = cents(sum(short) / len(short)) if short else None
        out.append(item)
    return out


def attach_tape_prices(
    rows: list[dict[str, Any]],
    settled: dict[str, Any],
    tapes: dict[str, list[list[Any]]],
    fees: dict[str, FeeModel],
) -> list[dict[str, Any]]:
    dataset = priced_rows(build_dataset(settled, {"tapes": tapes}, fees))
    prices = {d["ticker"]: d for d in dataset if d["series_ticker"].startswith(EARNINGS_PREFIX)}
    out = []
    for r in rows:
        d = prices.get(r["ticker"])
        if d is None:
            continue
        item = dict(r)
        item["reference_price"] = d["reference_price"]
        item["fee"] = d["fee"]
        out.append(item)
    return out


def live_earnings_mentions(snapshot: dict[str, Any], fees: dict[str, FeeModel]) -> list[dict[str, Any]]:
    out = []
    for event in snapshot.get("events") or []:
        series = str(event.get("series_ticker") or "")
        if not series.startswith(EARNINGS_PREFIX):
            continue
        for m in event.get("markets") or []:
            if m.get("status") != "active":
                continue
            bid = dollars_to_units(m.get("yes_bid_dollars"))
            ask = dollars_to_units(m.get("yes_ask_dollars"))
            mid = None
            if bid is not None and ask is not None and bid > 0 and ask < 10000 and ask > bid:
                mid = (bid + ask) // 2
            keyword = str(m.get("yes_sub_title") or "")
            out.append(
                {
                    "ticker": m["ticker"],
                    "event_ticker": event["event_ticker"],
                    "series_ticker": series,
                    "company": company_from_title(str(event.get("title") or "")),
                    "keyword": keyword,
                    "normalized": normalize_keyword(keyword),
                    "type": keyword_type(keyword),
                    "yes_bid": bid,
                    "yes_ask": ask,
                    "mid": mid,
                    "spread": None if mid is None else ask - bid,
                    "rules_primary": str(m.get("rules_primary") or ""),
                    "settlement_sources": event.get("settlement_sources") or [],
                }
            )
    return out


def historical_base_rates(settled_rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[int]] = {}
    for r in settled_rows:
        groups.setdefault(r["normalized"], []).append(r["yes"])
    return {
        k: {"observations": len(v), "yes": sum(v), "rate": Decimal(sum(v)) / Decimal(len(v))}
        for k, v in groups.items()
    }


def live_vs_base_rate(live_rows: list[dict[str, Any]], base: dict[str, dict[str, Any]], min_obs: int = 3) -> dict[str, Any]:
    comparisons = []
    for r in live_rows:
        b = base.get(r["normalized"])
        if r["mid"] is None or b is None or b["observations"] < min_obs:
            continue
        base_units = b["rate"] * Decimal(10000)
        comparisons.append(
            {
                "ticker": r["ticker"],
                "company": r["company"],
                "keyword": r["keyword"],
                "type": r["type"],
                "live_mid_cents": cents(r["mid"]),
                "spread_cents": cents(r["spread"]),
                "historical_observations": b["observations"],
                "historical_yes_rate": str(b["rate"].quantize(Decimal("0.0001"))),
                "live_minus_base_rate_cents": cents(Decimal(r["mid"]) - base_units),
                "abs_gap_units": abs(Decimal(r["mid"]) - base_units),
            }
        )
    n = len(comparisons)
    gaps = [c["abs_gap_units"] for c in comparisons]
    by_type = []
    for kind in ("generic_buzzword", "company_specific", "repeat_count_threshold"):
        members = [c for c in comparisons if c["type"] == kind]
        by_type.append(
            {
                "type": kind,
                "markets": len(members),
                "mean_abs_gap_cents": cents(sum((c["abs_gap_units"] for c in members), Decimal(0)) / Decimal(len(members))) if members else None,
                "mean_live_minus_base_cents": cents(
                    sum((Decimal(c["live_minus_base_rate_cents"]) * 100 for c in members), Decimal(0)) / Decimal(len(members))
                ) if members else None,
                "gap_15c_or_more": sum(1 for c in members if c["abs_gap_units"] >= 1500),
            }
        )
    biggest = sorted(comparisons, key=lambda c: (-c["abs_gap_units"], c["ticker"]))[:15]
    for c in biggest:
        c.pop("abs_gap_units")
    for c in comparisons:
        c.pop("abs_gap_units", None)
    return {
        "rule": "live two-sided midpoint compared with the settled Yes rate of the same normalized keyword across companies; keywords need at least 3 settled observations",
        "comparable_live_markets": n,
        "mean_abs_gap_cents": cents(sum(gaps, Decimal(0)) / Decimal(n)) if n else None,
        "gap_15c_or_more": sum(1 for g in gaps if g >= 1500),
        "by_type": by_type,
        "largest_gaps": biggest,
    }


def inspect_examples(live_rows: list[dict[str, Any]], settled_rows: list[dict[str, Any]], limit: int = 20) -> list[dict[str, Any]]:
    settled_by_series: dict[str, list[dict[str, Any]]] = {}
    for r in settled_rows:
        settled_by_series.setdefault(r["series_ticker"], []).append(r)
    chosen: list[dict[str, Any]] = []
    per_company: dict[str, int] = {}
    ordered = sorted(live_rows, key=lambda r: (r["series_ticker"], r["ticker"]))
    for company in EXAMPLE_COMPANIES:
        series = EARNINGS_PREFIX + company
        members = [r for r in ordered if r["series_ticker"] == series]
        for r in members[:3]:
            chosen.append(r)
            per_company[series] = per_company.get(series, 0) + 1
    for r in ordered:
        if len(chosen) >= limit:
            break
        if r in chosen or per_company.get(r["series_ticker"], 0) >= 1:
            continue
        chosen.append(r)
        per_company[r["series_ticker"]] = per_company.get(r["series_ticker"], 0) + 1
    out = []
    for r in chosen[:limit]:
        prior = settled_by_series.get(r["series_ticker"], [])
        sources = "; ".join(
            f"{s.get('name', '')} ({s.get('url', '')})".strip() for s in r["settlement_sources"]
        )
        out.append(
            {
                "ticker": r["ticker"],
                "company": r["company"],
                "keyword": r["keyword"],
                "type": r["type"],
                "yes_bid_cents": cents(r["yes_bid"]),
                "yes_ask_cents": cents(r["yes_ask"]),
                "spread_cents": cents(r["spread"]),
                "prior_settled_markets_same_company": len(prior),
                "settlement_source": sources,
                "rules_primary": r["rules_primary"],
            }
        )
    return out


def run(
    settled: dict[str, Any],
    tapes: dict[str, list[list[Any]]],
    live: dict[str, Any],
    fees: dict[str, FeeModel],
) -> dict[str, Any]:
    settled_rows = settled_earnings_mentions(settled)
    taped_rows = attach_tape_prices(settled_rows, settled, tapes, fees)
    live_rows = live_earnings_mentions(live, fees)
    base = historical_base_rates(settled_rows)
    live_spreads = [Decimal(r["spread"]) for r in live_rows if r["spread"] is not None]
    live_spreads.sort()
    median_spread = None
    if live_spreads:
        mid = len(live_spreads) // 2
        median_spread = live_spreads[mid] if len(live_spreads) % 2 else (live_spreads[mid - 1] + live_spreads[mid]) / 2
    return {
        "experiment": "transcript_check",
        "settled_earnings_mention_markets": len(settled_rows),
        "settled_earnings_mention_events": len({r["event_ticker"] for r in settled_rows}),
        "settled_companies": len({r["series_ticker"] for r in settled_rows}),
        "taped_priced_markets": len(taped_rows),
        "live_active_earnings_mention_markets": len(live_rows),
        "live_two_sided_markets": len(live_spreads),
        "live_median_spread_cents": cents(median_spread),
        "settled_overall": rate_summary(settled_rows),
        "settled_by_keyword_type": type_table(settled_rows, None),
        "settled_keyword_table": keyword_table(settled_rows, None),
        "taped_overall": rate_summary(taped_rows, "reference_price"),
        "taped_by_keyword_type": type_table(taped_rows, "reference_price"),
        "taped_keyword_table": keyword_table(taped_rows, "reference_price", min_count=2),
        "taped_calibration_buckets": bucket_table(taped_rows, "reference_price"),
        "live_vs_historical_base_rate": live_vs_base_rate(live_rows, base),
        "inspected_markets": inspect_examples(live_rows, settled_rows),
        "keyword_type_rules": {
            "repeat_count_threshold": "keyword text includes an '(N+ times)' count requirement",
            "generic_buzzword": "normalized keyword matches a fixed list of cross-company macro, AI, or corporate buzzwords",
            "company_specific": "everything else, usually a product, brand, partner, or company-specific phrase",
        },
    }
