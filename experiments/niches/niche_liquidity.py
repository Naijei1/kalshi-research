import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from niche_common import (
    BAND_HIGH,
    BAND_LOW,
    CROWDED_VOLUME_24H,
    MAX_MEDIAN_SPREAD_CENTS,
    MIN_BEST_DEPTH_CONTRACTS,
    MIN_CAPACITY_USD,
    NICHE_LABELS,
    NICHE_ORDER,
    book_metrics,
    cents,
    dec,
    is_excluded_ticker,
    load_json,
    median_decimal,
    micro_cents,
    q2,
)


def series_fee_multiplier(snapshot: dict[str, Any], series: str) -> Decimal:
    raw = (snapshot.get("series") or {}).get(series) or {}
    return dec(raw.get("fee_multiplier", 1)) or Decimal(1)


def market_rows(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    niche_map = snapshot["niche_by_series"]
    books = snapshot.get("orderbooks") or {}
    rows = []
    for series in sorted(snapshot["open_markets_by_series"]):
        niche = niche_map.get(series)
        if niche is None:
            continue
        multiplier = series_fee_multiplier(snapshot, series)
        for market in snapshot["open_markets_by_series"][series]:
            ticker = market["ticker"]
            if is_excluded_ticker(ticker) or is_excluded_ticker(market.get("event_ticker", "")):
                continue
            metrics = book_metrics(ticker, books.get(ticker), multiplier)
            metrics["series_ticker"] = series
            metrics["event_ticker"] = market.get("event_ticker", "")
            metrics["niche"] = niche
            metrics["open_interest"] = dec(market.get("open_interest_fp"))
            metrics["volume_24h"] = dec(market.get("volume_24h_fp"))
            metrics["volume_total"] = dec(market.get("volume_fp"))
            metrics["close_time"] = market.get("close_time", "")
            metrics["yes_sub_title"] = market.get("yes_sub_title", "")
            metrics["floor_strike"] = market.get("floor_strike")
            metrics["rules_primary"] = market.get("rules_primary", "")
            metrics["title"] = market.get("title", "")
            metrics["strike_type"] = market.get("strike_type", "")
            rows.append(metrics)
    rows.sort(key=lambda r: (r["niche"], r["series_ticker"], r["event_ticker"], r["ticker"]))
    return rows


def side_capacity(row: dict[str, Any]) -> Decimal:
    total = Decimal(0)
    if row["yes_ask_depth_usd"] is not None:
        total += row["yes_ask_depth_usd"]
    if row["no_ask_depth_usd"] is not None:
        total += row["no_ask_depth_usd"]
    return total


def summarize_group(rows: list[dict[str, Any]]) -> dict[str, Any]:
    two = [r for r in rows if r["two_sided"]]
    band = [r for r in two if r["in_band"]]
    spreads = [Decimal(r["spread"]) for r in two]
    band_spreads = [Decimal(r["spread"]) for r in band]
    best_depth = []
    for r in band:
        sizes = [s for s in (r["yes_ask_size"], r["no_ask_size"]) if s is not None]
        if sizes:
            best_depth.append(min(sizes))
    fees = []
    for r in band:
        for key in ("yes_taker_fee_micro", "no_taker_fee_micro"):
            if r[key] is not None:
                fees.append(Decimal(r[key]) / Decimal(10000))
    capacity_band = sum((side_capacity(r) for r in band), Decimal(0))
    capacity_all = sum((side_capacity(r) for r in rows), Decimal(0))
    half_spread = median_decimal(band_spreads)
    fee_med = median_decimal(fees)
    drag = None
    if half_spread is not None and fee_med is not None:
        drag = half_spread / Decimal(2) / Decimal(100) + fee_med
    return {
        "markets": len(rows),
        "books_present": sum(1 for r in rows if r["book_present"]),
        "two_sided_markets": len(two),
        "band_markets": len(band),
        "median_spread_cents_two_sided": cents(median_decimal(spreads)),
        "median_spread_cents_band": cents(median_decimal(band_spreads)),
        "median_min_best_depth_contracts_band": q2(median_decimal(best_depth)),
        "median_taker_fee_cents_band": None if fee_med is None else str(fee_med.quantize(Decimal("0.0001"))),
        "entry_drag_cents_band": None if drag is None else str(drag.quantize(Decimal("0.0001"))),
        "best_level_capacity_usd_band": q2(capacity_band),
        "best_level_capacity_usd_all": q2(capacity_all),
        "open_interest_contracts": q2(sum((r["open_interest"] for r in rows), Decimal(0))),
        "volume_24h_contracts": q2(sum((r["volume_24h"] for r in rows), Decimal(0))),
        "volume_total_contracts": q2(sum((r["volume_total"] for r in rows), Decimal(0))),
    }


def liquidity_gate(summary: dict[str, Any]) -> dict[str, Any]:
    capacity = dec(summary["best_level_capacity_usd_band"])
    depth = summary["median_min_best_depth_contracts_band"]
    spread = summary["median_spread_cents_band"]
    reasons = []
    if summary["band_markets"] == 0:
        reasons.append("no_two_sided_markets_in_10c_to_90c_band")
    if capacity < MIN_CAPACITY_USD:
        reasons.append("band_best_level_capacity_below_250_usd")
    if depth is None or dec(depth) < MIN_BEST_DEPTH_CONTRACTS:
        reasons.append("median_best_depth_below_10_contracts")
    if spread is None or dec(spread) > MAX_MEDIAN_SPREAD_CENTS:
        reasons.append("median_band_spread_above_10c")
    return {"passes": not reasons, "failed_checks": reasons}


def liquid_subset(series_summaries: dict[str, dict[str, Any]]) -> dict[str, Any]:
    passing = sorted(s for s, v in series_summaries.items() if liquidity_gate(v)["passes"])
    rows = [series_summaries[s] for s in passing]
    spreads = [dec(v["median_spread_cents_band"]) for v in rows if v["median_spread_cents_band"] is not None]
    return {
        "series_passing_gate": passing,
        "series_passing_count": len(passing),
        "series_total": len(series_summaries),
        "capacity_usd_band": q2(sum((dec(v["best_level_capacity_usd_band"]) for v in rows), Decimal(0))),
        "median_of_series_median_spread_cents_band": q2(median_decimal(spreads)),
        "volume_24h_contracts": q2(sum((dec(v["volume_24h_contracts"]) for v in rows), Decimal(0))),
    }


def crowding_label(summary: dict[str, Any]) -> str:
    volume = dec(summary["volume_24h_contracts"])
    spread = summary["median_spread_cents_band"]
    if volume >= CROWDED_VOLUME_24H:
        return "crowded"
    if volume >= Decimal(10000) and spread is not None and dec(spread) <= Decimal(3):
        return "actively_traded"
    if volume < Decimal(1000):
        return "quiet"
    return "moderate"


def quote_record(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "ticker": row["ticker"],
        "series_ticker": row["series_ticker"],
        "event_ticker": row["event_ticker"],
        "yes_sub_title": row["yes_sub_title"],
        "yes_bid_cents": cents(row["yes_bid"]),
        "yes_ask_cents": cents(row["yes_ask"]),
        "yes_bid_size": q2(row["yes_bid_size"]),
        "yes_ask_size": q2(row["yes_ask_size"]),
        "no_bid_cents": cents(row["no_bid"]),
        "no_ask_cents": cents(row["no_ask"]),
        "spread_cents": cents(row["spread"]),
        "yes_ask_depth_usd": q2(row["yes_ask_depth_usd"]),
        "no_ask_depth_usd": q2(row["no_ask_depth_usd"]),
        "yes_taker_fee_cents": micro_cents(row["yes_taker_fee_micro"]),
        "no_taker_fee_cents": micro_cents(row["no_taker_fee_micro"]),
        "open_interest": q2(row["open_interest"]),
        "volume_24h": q2(row["volume_24h"]),
        "close_time": row["close_time"],
        "floor_strike": row["floor_strike"],
        "two_sided": row["two_sided"],
        "in_band": row["in_band"],
    }


def analyze_liquidity(snapshot: dict[str, Any]) -> dict[str, Any]:
    rows = market_rows(snapshot)
    niches: dict[str, Any] = {}
    for niche in NICHE_ORDER:
        group = [r for r in rows if r["niche"] == niche]
        if not group:
            continue
        summary = summarize_group(group)
        series_summaries = {}
        for series in sorted(set(r["series_ticker"] for r in group)):
            series_summaries[series] = summarize_group([r for r in group if r["series_ticker"] == series])
        band_rows = [r for r in group if r["in_band"]]
        examples = sorted(band_rows, key=lambda r: (-side_capacity(r), r["ticker"]))[:6]
        niches[niche] = {
            "label": NICHE_LABELS[niche],
            "series": sorted(set(r["series_ticker"] for r in group)),
            "summary": summary,
            "liquidity_gate": liquidity_gate(summary),
            "crowding": crowding_label(summary),
            "by_series": series_summaries,
            "liquid_subset": liquid_subset(series_summaries),
            "deepest_band_quotes": [quote_record(r) for r in examples],
        }
    return {
        "band_definition_cents": [BAND_LOW // 100, BAND_HIGH // 100],
        "gate_thresholds": {
            "min_band_best_level_capacity_usd": str(MIN_CAPACITY_USD),
            "min_median_best_depth_contracts": str(MIN_BEST_DEPTH_CONTRACTS),
            "max_median_band_spread_cents": str(MAX_MEDIAN_SPREAD_CENTS),
            "crowded_volume_24h_contracts": str(CROWDED_VOLUME_24H),
        },
        "niches": niches,
        "quotes": [quote_record(r) for r in rows],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--offline", required=True)
    args = parser.parse_args(argv)
    snapshot = load_json(Path(args.offline))
    result = analyze_liquidity(snapshot)
    sys.stdout.write(json.dumps({k: v for k, v in result.items() if k != "quotes"}, sort_keys=True, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
