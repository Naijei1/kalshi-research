import csv
import io
import re
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from common import units_to_cents_str

TARGET_LOCAL_DATE = "2026-12-24"
PRECISE_TEMP = re.compile(r" T([01])(\d{3})([01])(\d{3})")
SIX_HOUR_MAX = re.compile(r" 1([01])(\d{3})(?= |$)")
DEAD_YES_PRICE = 100
NEAR_LOCK_NO_PRICE = 9900


def c_to_f(celsius: Decimal) -> Decimal:
    return celsius * Decimal(9) / Decimal(5) + Decimal(32)


def round_half_up(value: Decimal) -> int:
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def signed_tenths(sign: str, digits: str) -> Decimal:
    value = Decimal(int(digits)) / Decimal(10)
    return -value if sign == "1" else value


def local_datetime(ts: int, offset_hours: int) -> datetime:
    return datetime.fromtimestamp(ts, timezone.utc) + timedelta(hours=offset_hours)


def parse_metar_observations(rows: list[dict[str, Any]], icao: str, offset_hours: int) -> dict[str, Any]:
    precise: list[tuple[int, Decimal]] = []
    six_hour: list[tuple[int, Decimal, str]] = []
    for r in rows:
        if r.get("icaoId") != icao or r.get("obsTime") is None:
            continue
        ts = int(r["obsTime"])
        local = local_datetime(ts, offset_hours)
        raw = str(r.get("rawOb") or "")
        m = PRECISE_TEMP.search(raw)
        if m and local.date().isoformat() == TARGET_LOCAL_DATE:
            precise.append((ts, signed_tenths(m.group(1), m.group(2))))
        s = SIX_HOUR_MAX.search(raw + " ")
        if s:
            window_start_local = local - timedelta(hours=6)
            if local.date().isoformat() == TARGET_LOCAL_DATE and window_start_local.date().isoformat() == TARGET_LOCAL_DATE:
                six_hour.append((ts, signed_tenths(s.group(1), s.group(2)), raw))
    candidates: list[tuple[Decimal, str, int]] = []
    for ts, c in precise:
        candidates.append((c, "metar_t_group", ts))
    for ts, c, _ in six_hour:
        candidates.append((c, "metar_6h_max_group", ts))
    if not candidates:
        return {"observations": len(precise), "max_c": None}
    best = max(candidates, key=lambda x: (x[0], -x[2]))
    return {
        "observations": len(precise),
        "six_hour_groups_used": len(six_hour),
        "max_c": best[0],
        "max_source": best[1],
        "max_time_local": local_datetime(best[2], offset_hours).strftime("%H:%M"),
        "latest_observation_local": None
        if not precise
        else local_datetime(max(ts for ts, _ in precise), offset_hours).strftime("%H:%M"),
    }


def parse_iem_observations(text: str, station: str, offset_hours: int) -> dict[str, Any]:
    values: list[tuple[datetime, Decimal]] = []
    for r in csv.DictReader(io.StringIO(text)):
        if r.get("station") != station or r.get("tmpf") in (None, "", "M"):
            continue
        ts = datetime.strptime(r["valid"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
        local = ts + timedelta(hours=offset_hours)
        if local.date().isoformat() != TARGET_LOCAL_DATE:
            continue
        values.append((local, Decimal(r["tmpf"])))
    if not values:
        return {"observations": 0, "max_f": None}
    best = max(values, key=lambda x: (x[1], -x[0].timestamp()))
    return {
        "observations": len(values),
        "max_f": best[1],
        "max_time_local": best[0].strftime("%H:%M"),
        "last_observation_local": max(v[0] for v in values).strftime("%H:%M"),
    }


def bracket_bounds(market: dict[str, Any]) -> tuple[int | None, int | None]:
    kind = market.get("strike_type")
    floor = market.get("floor_strike")
    cap = market.get("cap_strike")
    if kind in ("less", "less_or_equal"):
        if cap is None:
            return None, None
        upper = int(Decimal(cap)) - 1 if kind == "less" else int(Decimal(cap))
        return None, upper
    if kind in ("greater", "greater_or_equal"):
        if floor is None:
            return None, None
        lower = int(Decimal(floor)) + 1 if kind == "greater" else int(Decimal(floor))
        return lower, None
    if kind == "between":
        if floor is None or cap is None:
            return None, None
        return int(Decimal(floor)), int(Decimal(cap))
    return None, None


def classify_bracket(lower: int | None, upper: int | None, observed_low: int, observed_high: int) -> str:
    if upper is not None and upper < observed_low:
        return "dead_observed_high_above_bracket"
    if lower is not None and upper is None and observed_low >= lower:
        return "locked_yes_observed_high_reached_bracket"
    if upper is not None and upper < observed_high:
        return "dead_if_rounding_high_side"
    if lower is not None and upper is None and observed_high >= lower:
        return "locked_yes_if_rounding_high_side"
    if upper is not None and upper == observed_high:
        return "near_top_of_bracket"
    if lower is not None and lower == observed_high + 1:
        return "one_degree_above_observed"
    return "open"


def evaluate_station(
    series: str,
    icao: str,
    station: str,
    offset_hours: int,
    external: dict[str, Any],
) -> dict[str, Any]:
    metar = parse_metar_observations((external.get("metar") or {}).get("rows") or [], icao, offset_hours)
    iem = parse_iem_observations((external.get("iem_asos") or {}).get("csv") or "", station, offset_hours)
    estimates_f: list[Decimal] = []
    if metar.get("max_c") is not None:
        estimates_f.append(c_to_f(metar["max_c"]))
    if iem.get("max_f") is not None:
        estimates_f.append(Decimal(iem["max_f"]))
    markets = (external.get("weather_markets") or {}).get(series) or []
    result: dict[str, Any] = {
        "series": series,
        "station": icao,
        "local_standard_utc_offset": offset_hours,
        "metar": {
            "observations_on_local_day": metar.get("observations"),
            "six_hour_max_groups_used": metar.get("six_hour_groups_used"),
            "max_c": None if metar.get("max_c") is None else str(metar["max_c"]),
            "max_f_exact": None if metar.get("max_c") is None else str(c_to_f(metar["max_c"]).quantize(Decimal("0.01"))),
            "max_source": metar.get("max_source"),
            "max_time_local_standard": metar.get("max_time_local"),
            "latest_observation_local_standard": metar.get("latest_observation_local"),
        },
        "iem_asos": {
            "observations_on_local_day": iem.get("observations"),
            "max_f": None if iem.get("max_f") is None else str(iem["max_f"]),
            "max_time_local_standard": iem.get("max_time_local"),
            "last_observation_local_standard": iem.get("last_observation_local"),
        },
    }
    if not estimates_f:
        result["brackets"] = []
        result["observed_high_f_rounded"] = None
        return result
    low_est = min(estimates_f)
    high_est = max(estimates_f)
    observed_low = round_half_up(low_est)
    observed_high = round_half_up(high_est)
    result["observed_high_f_low_estimate"] = observed_low
    result["observed_high_f_high_estimate"] = observed_high
    result["observed_high_f_rounded"] = round_half_up(max(estimates_f))
    brackets = []
    for m in markets:
        lower, upper = bracket_bounds(m)
        status = classify_bracket(lower, upper, observed_low, observed_high)
        yes_bid = m.get("yes_bid")
        yes_ask = m.get("yes_ask")
        stale = False
        stale_side = None
        if status in ("dead_observed_high_above_bracket", "dead_if_rounding_high_side"):
            if yes_ask is not None and yes_ask > DEAD_YES_PRICE:
                stale = True
                stale_side = "yes_still_offered_above_1c"
            if yes_bid is not None and yes_bid > DEAD_YES_PRICE:
                stale = True
                stale_side = "yes_bid_above_1c"
        if status in ("locked_yes_observed_high_reached_bracket", "locked_yes_if_rounding_high_side"):
            if yes_bid is None or yes_bid < NEAR_LOCK_NO_PRICE:
                stale = True
                stale_side = "yes_bid_below_99c"
        brackets.append(
            {
                "ticker": m["ticker"],
                "bracket": m.get("yes_sub_title"),
                "lower_f": lower,
                "upper_f": upper,
                "yes_bid_cents": units_to_cents_str(yes_bid),
                "yes_ask_cents": units_to_cents_str(yes_ask),
                "yes_bid_size": m.get("yes_bid_size"),
                "yes_ask_size": m.get("yes_ask_size"),
                "status_vs_observed": status,
                "book_lags_observation": stale,
                "lag_detail": stale_side,
            }
        )
    result["brackets"] = brackets
    result["brackets_checked"] = len(brackets)
    result["brackets_lagging"] = sum(1 for b in brackets if b["book_lags_observation"])
    favorites = [b for b in brackets if b["yes_bid_cents"] is not None and Decimal(b["yes_bid_cents"]) >= Decimal("50")]
    result["market_favorite"] = None if not favorites else favorites[0]["ticker"]
    result["market_favorite_bracket"] = None if not favorites else favorites[0]["bracket"]
    return result


OWN_INFO_PLAYS = (
    {
        "play": "Station cross-check for daily highs",
        "category": "Climate and Weather",
        "budget": "about $30-$100 for a consumer thermometer/logger placed near, not inside, the official station exposure is optional; the free feeds already do most of the work",
        "method": "combine 5-minute ASOS, METAR T-groups and 6-hour max groups, convert C to F with half-up rounding, and compare the running max with every KXHIGH bracket before the CLI report posts",
        "edge_source": "faster reading of public observations than slower retail traders, plus knowing the rounding and CLI conventions",
        "risk": "settlement uses The Weather Company value for the CLI station, which can differ by 1F from raw METAR rounding; books on Dec 24 evening were already at 99c/1c",
    },
    {
        "play": "Entertainment chart and streaming trackers",
        "category": "Entertainment",
        "budget": "$0 using public pages; optional paid chart data is unnecessary for a first test",
        "method": "track public Spotify/YouTube daily counters, Rotten Tomatoes review counts, and Netflix top-10 daily lists, then compare projected ranks with Kalshi rank and score brackets before weekly charts publish",
        "edge_source": "daily public counters lead the weekly published chart that settles the market",
        "risk": "chart methodology (weighting, eligibility) can differ from raw streams; check each market's settlement source first",
    },
    {
        "play": "Local retail price sampling",
        "category": "Economics",
        "budget": "$0 for public station-price apps; small fuel purchases only if physically sampling",
        "method": "aggregate public crowd-sourced gas station prices daily and compare the trend with AAA-settled gas price markets such as KXAAAGASMAXNY",
        "edge_source": "crowd-sourced station prices update daily while some traders only watch weekly headlines",
        "risk": "AAA methodology and timing differ from crowd-sourced samples; sample bias across stations",
    },
)


def run(external: dict[str, Any]) -> dict[str, Any]:
    stations = []
    for series, icao, station, offset in external.get("weather_series") or []:
        stations.append(evaluate_station(series, icao, station, int(offset), external))
    total_brackets = sum(s.get("brackets_checked", 0) for s in stations)
    lagging = sum(s.get("brackets_lagging", 0) for s in stations)
    lag_rows = [b for s in stations for b in s.get("brackets", []) if b["book_lags_observation"]]
    return {
        "experiment": "exp7_physical_feed_lag",
        "title": "Live physical-world feed lag: METAR/ASOS vs intraday Kalshi highs",
        "target_local_date": TARGET_LOCAL_DATE,
        "external_snapshot_fetched_at_utc": external.get("fetched_at_utc"),
        "metar_ok": (external.get("metar") or {}).get("ok"),
        "iem_ok": (external.get("iem_asos") or {}).get("ok"),
        "stations": stations,
        "brackets_checked": total_brackets,
        "brackets_lagging": lagging,
        "lagging_brackets": lag_rows,
        "settlement_note": (
            "Kalshi daily high markets settle on The Weather Company value for the station CLI report; "
            "METAR/ASOS readings are converted from Celsius and rounded, so a 1F difference versus settlement is possible"
        ),
        "create_your_own_information_plays": list(OWN_INFO_PLAYS),
    }
