import argparse
import html
import json
import re
import sys
import urllib.parse
from decimal import Decimal
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from niche_common import cents, dec, load_json, median_decimal, q2
from niche_liquidity import market_rows

MONTHS = {
    "JANUARY": 1,
    "FEBRUARY": 2,
    "MARCH": 3,
    "APRIL": 4,
    "MAY": 5,
    "JUNE": 6,
    "JULY": 7,
    "AUGUST": 8,
    "SEPTEMBER": 9,
    "OCTOBER": 10,
    "NOVEMBER": 11,
    "DECEMBER": 12,
    "JAN": 1,
    "FEB": 2,
    "MAR": 3,
    "APR": 4,
    "MAY": 5,
    "JUN": 6,
    "JUL": 7,
    "AUG": 8,
    "SEP": 9,
    "OCT": 10,
    "NOV": 11,
    "DEC": 12,
}
CARBON_FEED = "carbon_arc_public_prisms"
SPICE_PREFIX = "spice_"
RT_PREFIX = "rotten_tomatoes_"
LOCK_MARGIN = Decimal("0.5")


def feed_json(snapshot: dict[str, Any], name: str) -> Any:
    feed = (snapshot.get("feeds") or {}).get(name)
    if not feed or feed.get("status") != 200:
        return None
    try:
        return json.loads(feed["body"])
    except (ValueError, KeyError):
        return None


def feed_text(snapshot: dict[str, Any], name: str) -> str | None:
    feed = (snapshot.get("feeds") or {}).get(name)
    if not feed or feed.get("status") != 200:
        return None
    return feed.get("body") or ""


def feed_status(snapshot: dict[str, Any], name: str) -> dict[str, Any]:
    feed = (snapshot.get("feeds") or {}).get(name) or {}
    return {
        "url": feed.get("url"),
        "http_status": feed.get("status"),
        "bytes": len(feed.get("body") or ""),
        "final_url": feed.get("final_url"),
    }


def carbon_source(series_raw: dict[str, Any]) -> tuple[str | None, str | None]:
    for source in series_raw.get("settlement_sources") or []:
        url = str(source.get("url") or "")
        if "carbonarc" in url:
            parsed = urllib.parse.urlparse(url)
            query = urllib.parse.parse_qs(parsed.query)
            prism = (query.get("prism") or [None])[0]
            entity = (query.get("entity") or [None])[0]
            return prism, entity
    return None, None


def carbon_lookup(data: dict[str, Any]) -> dict[str, Any]:
    prisms = {p["prism_id"]: p for p in data.get("prisms") or []}
    arrays = {a["array_id"]: a for a in data.get("arrays") or []}
    return {"prisms": prisms, "arrays": arrays}


def carbon_signal(lookup: dict[str, Any], prism: str | None, entity: str | None) -> dict[str, Any] | None:
    if prism is None:
        return None
    if prism in lookup["prisms"]:
        p = lookup["prisms"][prism]
        matches = [e for e in p["entities"] if e.get("entity_name") == entity]
        if not matches:
            return None
        e = matches[0]
        mtd = e.get("mtd_yoy") or []
        complete = [h for h in e.get("hist_yoy") or [] if h.get("status") == "complete" and h.get("value") is not None]
        counter = p.get("day_counter") or {}
        return {
            "kind": "prism_entity",
            "prism_title": p.get("title"),
            "entity": entity,
            "mtd_latest_date": mtd[-1]["date"] if mtd else None,
            "mtd_latest_value": None if not mtd else str(mtd[-1]["value"]),
            "mtd_points": len(mtd),
            "last_complete_month": complete[-1]["month"] if complete else None,
            "last_complete_value": None if not complete else str(complete[-1]["value"]),
            "days_counted": counter.get("days_counted"),
            "days_in_month": counter.get("days_in_month"),
            "data_through": p.get("data_through"),
            "lag_days": p.get("lag_days"),
        }
    if prism in lookup["arrays"]:
        a = lookup["arrays"][prism]
        complete = [h for h in a.get("level") or [] if h.get("status") == "complete" and h.get("value") is not None]
        counter = a.get("day_counter") or {}
        return {
            "kind": "array_monthly_only",
            "prism_title": a.get("title"),
            "entity": entity,
            "mtd_latest_date": None,
            "mtd_latest_value": None,
            "mtd_points": 0,
            "last_complete_month": complete[-1]["month"] if complete else None,
            "last_complete_value": None if not complete else str(complete[-1]["value"]),
            "days_counted": counter.get("days_counted"),
            "days_in_month": counter.get("days_in_month"),
            "data_through": a.get("data_through"),
            "lag_days": counter.get("lag_days"),
        }
    return None


def ladder_points(rows: list[dict[str, Any]]) -> list[tuple[Decimal, Decimal]]:
    points = []
    for r in rows:
        if r["floor_strike"] is None or not r["two_sided"]:
            continue
        if r["strike_type"] not in ("greater", "greater_or_equal"):
            continue
        points.append((dec(r["floor_strike"]), r["mid"] / Decimal(100)))
    points.sort(key=lambda x: x[0])
    return points


def implied_median(points: list[tuple[Decimal, Decimal]]) -> Decimal | None:
    half = Decimal(50)
    for i in range(len(points) - 1):
        k1, p1 = points[i]
        k2, p2 = points[i + 1]
        if p1 >= half >= p2 and p1 != p2:
            return k1 + (k2 - k1) * (p1 - half) / (p1 - p2)
    return None


def survival_at(points: list[tuple[Decimal, Decimal]], strike: Decimal) -> Decimal | None:
    for k, p in points:
        if k == strike:
            return p
    return None


def carbon_analysis(snapshot: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
    data = feed_json(snapshot, CARBON_FEED)
    status = feed_status(snapshot, CARBON_FEED)
    if data is None:
        return {"feed": status, "accessible": False, "series": []}
    lookup = carbon_lookup(data)
    out = []
    carbon_series = sorted(s for s, n in snapshot["niche_by_series"].items() if n == "carbon_arc")
    for series in carbon_series:
        prism, entity = carbon_source((snapshot.get("series") or {}).get(series) or {})
        signal = carbon_signal(lookup, prism, entity)
        series_rows = [r for r in rows if r["series_ticker"] == series]
        events = sorted(set(r["event_ticker"] for r in series_rows))
        points = ladder_points([r for r in series_rows if r["event_ticker"] == events[0]]) if events else []
        implied = implied_median(points)
        record: dict[str, Any] = {
            "series_ticker": series,
            "prism_id": prism,
            "entity": entity,
            "mapped": signal is not None,
            "event_ticker": events[0] if events else None,
            "implied_median_strike": q2(implied),
        }
        if signal is not None:
            record.update(signal)
        mtd = None if signal is None or signal["mtd_latest_value"] is None else dec(signal["mtd_latest_value"])
        if mtd is not None and implied is not None:
            record["implied_minus_mtd"] = q2(implied - mtd)
        if mtd is not None and points:
            below = [k for k, p in points if k <= mtd - LOCK_MARGIN]
            above = [k for k, p in points if k >= mtd + LOCK_MARGIN]
            if below:
                k = max(below)
                row = next(r for r in series_rows if r["event_ticker"] == events[0] and r["floor_strike"] is not None and dec(r["floor_strike"]) == k and r["two_sided"])
                record["nearest_strike_below_mtd"] = {
                    "strike": str(k),
                    "ticker": row["ticker"],
                    "yes_ask_cents": cents(row["yes_ask"]),
                    "yes_ask_size": q2(row["yes_ask_size"]),
                    "yes_bid_cents": cents(row["yes_bid"]),
                }
            if above:
                k = min(above)
                row = next(r for r in series_rows if r["event_ticker"] == events[0] and r["floor_strike"] is not None and dec(r["floor_strike"]) == k and r["two_sided"])
                record["nearest_strike_above_mtd"] = {
                    "strike": str(k),
                    "ticker": row["ticker"],
                    "yes_bid_cents": cents(row["yes_bid"]),
                    "no_ask_cents": cents(row["no_ask"]),
                    "no_ask_size": q2(row["no_ask_size"]),
                }
        out.append(record)
    gaps_by_kind: dict[str, list[Decimal]] = {}
    for r in out:
        if "implied_minus_mtd" in r:
            gaps_by_kind.setdefault(r["kind"] + ":" + r["series_ticker"][:0] + family_of(snapshot, r["series_ticker"]), []).append(dec(r["implied_minus_mtd"]))
    family_summary = {}
    for key in sorted(gaps_by_kind):
        vals = gaps_by_kind[key]
        family_summary[key] = {
            "series": len(vals),
            "median_implied_minus_mtd": q2(median_decimal(vals)),
            "median_abs_implied_minus_mtd": q2(median_decimal([abs(v) for v in vals])),
            "share_implied_above_mtd": q2(Decimal(sum(1 for v in vals if v > 0)) / Decimal(len(vals))),
        }
    return {
        "feed": status,
        "accessible": True,
        "prisms_in_feed": len(lookup["prisms"]),
        "arrays_in_feed": len(lookup["arrays"]),
        "series_mapped": sum(1 for r in out if r["mapped"]),
        "series_total": len(out),
        "series_with_mtd": sum(1 for r in out if r.get("mtd_latest_value") is not None),
        "by_family": family_summary,
        "series": out,
        "settled_calibration": settled_calibration(snapshot, "carbon_arc"),
    }


def settled_calibration(snapshot: dict[str, Any], niche: str) -> dict[str, Any]:
    niche_map = snapshot["niche_by_series"]
    total = 0
    misses = []
    events = set()
    for series in sorted(snapshot.get("settled_markets_by_series") or {}):
        if niche_map.get(series) != niche:
            continue
        for m in snapshot["settled_markets_by_series"][series]:
            lp = m.get("last_price_dollars")
            if lp in (None, "") or m.get("result") not in ("yes", "no"):
                continue
            total += 1
            events.add(m["event_ticker"])
            price = dec(lp) * 100
            if (m["result"] == "yes" and price <= 25) or (m["result"] == "no" and price >= 75):
                misses.append({
                    "ticker": m["ticker"],
                    "last_price_cents": q2(price),
                    "result": m["result"],
                    "expiration_value": m.get("expiration_value"),
                    "volume": m.get("volume_fp"),
                })
    return {
        "settled_markets_with_last_price": total,
        "settled_events": len(events),
        "last_trade_misses_beyond_25c": len(misses),
        "miss_share": None if total == 0 else q2(Decimal(len(misses)) / Decimal(total)),
        "misses": sorted(misses, key=lambda x: x["ticker"]),
    }


def family_of(snapshot: dict[str, Any], series: str) -> str:
    return (snapshot.get("family_by_series") or {}).get(series, "unknown")


def parse_spice(body: str) -> list[dict[str, Any]]:
    pairs = re.findall(r'\\"month\\":\\"(\d{4}-\d{2})\\",\\"price_mean\\":([0-9.]+)', body)
    seen: dict[str, str] = {}
    for month, price in pairs:
        seen[month] = price
    return [{"month": m, "price_mean": seen[m]} for m in sorted(seen)]


def spice_analysis(snapshot: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
    feeds = snapshot.get("feeds") or {}
    settled = snapshot.get("settled_markets_by_series") or {}
    out = []
    for name in sorted(k for k in feeds if k.startswith(SPICE_PREFIX)):
        series = name[len(SPICE_PREFIX):]
        history = parse_spice(feeds[name].get("body") or "") if feeds[name].get("status") == 200 else []
        series_rows = [r for r in rows if r["series_ticker"] == series]
        events = sorted(set(r["event_ticker"] for r in series_rows))
        points = ladder_points([r for r in series_rows if r["event_ticker"] == events[-1]]) if events else []
        implied = implied_median(points)
        last = history[-1] if history else None
        changes = []
        for i in range(1, len(history)):
            changes.append(dec(history[i]["price_mean"]) - dec(history[i - 1]["price_mean"]))
        record: dict[str, Any] = {
            "series_ticker": series,
            "feed": feed_status(snapshot, name),
            "months_published": len(history),
            "history": history,
            "latest_month": None if last is None else last["month"],
            "latest_price": None if last is None else last["price_mean"],
            "median_abs_monthly_change": q2(median_decimal([abs(c) for c in changes])),
            "max_abs_monthly_change": q2(max((abs(c) for c in changes), default=None)) if changes else None,
            "open_event": events[-1] if events else None,
            "implied_median_strike": q2(implied),
        }
        if last is not None and implied is not None:
            record["implied_minus_latest"] = q2(implied - dec(last["price_mean"]))
        settled_events = {}
        for m in settled.get(series, []):
            settled_events.setdefault(m["event_ticker"], []).append(m)
        history_checks = []
        prices = {h["month"]: h["price_mean"] for h in history}
        for event in sorted(settled_events):
            ms = settled_events[event]
            exp = next((m.get("expiration_value") for m in ms if m.get("expiration_value") not in (None, "")), None)
            misses = []
            for m in ms:
                last_price = m.get("last_price_dollars")
                if last_price in (None, ""):
                    continue
                lp = dec(last_price) * 100
                if m.get("result") == "yes" and lp <= 25:
                    misses.append({"ticker": m["ticker"], "last_price_cents": q2(lp), "result": "yes", "strike": m.get("floor_strike")})
                if m.get("result") == "no" and lp >= 75:
                    misses.append({"ticker": m["ticker"], "last_price_cents": q2(lp), "result": "no", "strike": m.get("floor_strike")})
            history_checks.append({
                "event_ticker": event,
                "markets": len(ms),
                "expiration_value": exp,
                "spice_history_match": exp in prices.values() if exp is not None else None,
                "last_trade_misses_beyond_25c": sorted(misses, key=lambda x: x["ticker"]),
            })
        record["settled_events"] = history_checks
        out.append(record)
    return {"series": out, "accessible_series": sum(1 for r in out if r["months_published"] > 0)}


def parse_rt(body: str) -> dict[str, Any] | None:
    match = re.search(r'"criticsScore":\{"averageRating":"([0-9.]+)".*?"reviewCount":(\d+).*?"scorePercent":"(\d+)%', body)
    if match:
        return {"average_rating": match.group(1), "review_count": int(match.group(2)), "tomatometer": int(match.group(3))}
    empty = re.search(r'"criticsScore":\{"likedCount":(\d+),"notLikedCount":(\d+),"ratingCount":(\d+),"reviewCount":(\d+)', body)
    if empty:
        return {"average_rating": None, "review_count": int(empty.group(4)), "tomatometer": None}
    return None


def rt_analysis(snapshot: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
    feeds = snapshot.get("feeds") or {}
    targets = snapshot.get("feed_targets") or {}
    out = []
    for name in sorted(k for k in feeds if k.startswith(RT_PREFIX)):
        event = name[len(RT_PREFIX):]
        body = feed_text(snapshot, name)
        parsed = parse_rt(body) if body else None
        event_rows = sorted([r for r in rows if r["event_ticker"] == event], key=lambda r: dec(r["floor_strike"]) if r["floor_strike"] is not None else Decimal(0))
        record: dict[str, Any] = {
            "event_ticker": event,
            "title": targets.get(name, {}).get("title"),
            "feed": feed_status(snapshot, name),
            "parsed": parsed,
            "close_time": event_rows[0]["close_time"] if event_rows else None,
        }
        if parsed is not None and parsed["tomatometer"] is not None:
            score = Decimal(parsed["tomatometer"])
            ladder = []
            for r in event_rows:
                if r["floor_strike"] is None:
                    continue
                ladder.append({
                    "strike": r["floor_strike"],
                    "yes_bid_cents": cents(r["yes_bid"]),
                    "yes_ask_cents": cents(r["yes_ask"]),
                    "yes_ask_size": q2(r["yes_ask_size"]),
                    "no_ask_cents": cents(r["no_ask"]),
                    "no_ask_size": q2(r["no_ask_size"]),
                    "strike_minus_live_score": q2(dec(r["floor_strike"]) - score),
                })
            record["ladder"] = ladder
            below = [x for x in ladder if dec(x["strike"]) < score]
            above = [x for x in ladder if dec(x["strike"]) >= score]
            if below:
                record["highest_strike_below_live_score"] = below[-1]
            if above:
                record["lowest_strike_at_or_above_live_score"] = above[0]
        out.append(record)
    settled = (snapshot.get("settled_markets_by_series") or {}).get("KXRT", [])
    by_event: dict[str, list[dict[str, Any]]] = {}
    for m in settled:
        by_event.setdefault(m["event_ticker"], []).append(m)
    settled_summary = []
    for event in sorted(by_event):
        ms = by_event[event]
        exp = next((m.get("expiration_value") for m in ms if m.get("expiration_value") not in (None, "")), None)
        settled_summary.append({
            "event_ticker": event,
            "title": ms[0].get("title"),
            "markets": len(ms),
            "expiration_value": exp,
            "volume": q2(sum((dec(m.get("volume_fp")) for m in ms), Decimal(0))),
            "close_time": ms[0].get("close_time"),
        })
    return {"events": out, "settled_events": settled_summary}


def parse_tsa(body: str) -> list[dict[str, Any]]:
    rows = re.findall(r"<td[^>]*>\s*(\d{1,2}/\d{1,2}/\d{4})\s*</td>\s*<td[^>]*>\s*([\d,]+)\s*</td>", body)
    out = []
    for date, value in rows:
        m, d, y = date.split("/")
        out.append({"date": f"{y}-{int(m):02d}-{int(d):02d}", "screenings": int(value.replace(",", ""))})
    return out


def tsa_analysis(snapshot: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
    body = feed_text(snapshot, "tsa_passenger_volumes")
    published = parse_tsa(body) if body else []
    by_date = {p["date"]: p["screenings"] for p in published}
    checks = []
    for r in rows:
        if r["series_ticker"] != "KXTSAD" or r["floor_strike"] is None:
            continue
        match = re.search(r"on ([A-Z][a-z]+) (\d{1,2}), (\d{4})", r.get("rules_primary", ""))
        if match and match.group(1).upper() not in MONTHS:
            match = None
        target = None
        if match:
            target = f"{match.group(3)}-{MONTHS[match.group(1).upper()]:02d}-{int(match.group(2)):02d}"
        value = by_date.get(target) if target else None
        checks.append({
            "ticker": r["ticker"],
            "target_date": target,
            "strike": r["floor_strike"],
            "published_value": value,
            "determined_outcome": None if value is None else ("yes" if Decimal(value) >= dec(r["floor_strike"]) else "no"),
            "yes_bid_cents": cents(r["yes_bid"]),
            "yes_ask_cents": cents(r["yes_ask"]),
            "yes_ask_size": q2(r["yes_ask_size"]),
            "no_ask_cents": cents(r["no_ask"]),
            "no_ask_size": q2(r["no_ask_size"]),
        })
    return {
        "feed": feed_status(snapshot, "tsa_passenger_volumes"),
        "published_rows": len(published),
        "latest_published": published[0] if published else None,
        "recent_published": published[:10],
        "daily_markets": checks,
        "determined_daily_markets": sum(1 for c in checks if c["determined_outcome"] is not None),
    }


def parse_aaa_state(body: str) -> dict[str, Any] | None:
    text = html.unescape(re.sub(r"<[^>]+>", " ", body))
    text = re.sub(r"\s+", " ", text)
    current = re.search(r"Today's AAA ([A-Za-z ]+?) Avg\. \$([0-9.]+) Price as of (\d{1,2}/\d{1,2}/\d{2,4})", text)
    yesterday = re.search(r"Yesterday Avg\. \$([0-9.]+)", text)
    week = re.search(r"Week Ago Avg\. \$([0-9.]+)", text)
    if not current:
        return None
    return {
        "state": current.group(1).strip(),
        "current_regular": current.group(2),
        "price_as_of": current.group(3),
        "yesterday_regular": None if not yesterday else yesterday.group(1),
        "week_ago_regular": None if not week else week.group(1),
    }


def aaa_analysis(snapshot: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
    body = feed_text(snapshot, "aaa_texas")
    parsed = parse_aaa_state(body) if body else None
    ladder = []
    for r in sorted([r for r in rows if r["series_ticker"] == "KXAAAGASMTX"], key=lambda r: (r["event_ticker"], dec(r["floor_strike"]) if r["floor_strike"] is not None else Decimal(0))):
        ladder.append({
            "ticker": r["ticker"],
            "strike": r["floor_strike"],
            "yes_bid_cents": cents(r["yes_bid"]),
            "yes_ask_cents": cents(r["yes_ask"]),
            "yes_bid_size": q2(r["yes_bid_size"]),
            "yes_ask_size": q2(r["yes_ask_size"]),
            "close_time": r["close_time"],
        })
    return {"feed": feed_status(snapshot, "aaa_texas"), "parsed": parsed, "ladder": ladder}


def hormuz_analysis(snapshot: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
    data = feed_json(snapshot, "portwatch_hormuz")
    daily = []
    if data:
        for f in data.get("features") or []:
            a = f.get("attributes") or {}
            daily.append({"date": a.get("date"), "n_total": a.get("n_total")})
    daily.sort(key=lambda x: str(x["date"]), reverse=True)
    last7 = daily[:7]
    avg7 = None
    if len(last7) == 7:
        avg7 = Decimal(sum(int(x["n_total"] or 0) for x in last7)) / Decimal(7)
    ladder = []
    for r in sorted([r for r in rows if r["series_ticker"] == "KXHORMUZAVG"], key=lambda r: (r["event_ticker"], dec(r["floor_strike"]) if r["floor_strike"] is not None else Decimal(0))):
        ladder.append({
            "ticker": r["ticker"],
            "event_ticker": r["event_ticker"],
            "strike": r["floor_strike"],
            "yes_bid_cents": cents(r["yes_bid"]),
            "yes_ask_cents": cents(r["yes_ask"]),
            "yes_bid_size": q2(r["yes_bid_size"]),
            "close_time": r["close_time"],
            "rules_primary": r.get("rules_primary", ""),
        })
    return {
        "feed": feed_status(snapshot, "portwatch_hormuz"),
        "latest_date": daily[0]["date"] if daily else None,
        "recent_daily": daily[:14],
        "trailing_7day_average": q2(avg7),
        "ladder": ladder,
    }


def simple_feed_analysis(snapshot: dict[str, Any], names: list[str]) -> dict[str, Any]:
    out = {}
    for name in names:
        status = feed_status(snapshot, name)
        body = (snapshot.get("feeds") or {}).get(name, {}).get("body") or ""
        status["error_page"] = "cannot process your request" in body.lower()
        out[name] = status
    return out


def analyze_feeds(snapshot: dict[str, Any]) -> dict[str, Any]:
    rows = market_rows(snapshot)
    return {
        "carbon_arc": carbon_analysis(snapshot, rows),
        "spice_menu": spice_analysis(snapshot, rows),
        "rotten_tomatoes": rt_analysis(snapshot, rows),
        "tsa_screenings": tsa_analysis(snapshot, rows),
        "aaa_texas_gas": aaa_analysis(snapshot, rows),
        "hormuz_transits": hormuz_analysis(snapshot, rows),
        "ski_closings": simple_feed_analysis(snapshot, ["ski_hunter", "ski_stowe"]),
        "youtube_charts": simple_feed_analysis(snapshot, ["youtube_charts", "youtube_charts_api"]),
        "data_center_counts": simple_feed_analysis(snapshot, ["datacentermap_pa"]),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--offline", required=True)
    args = parser.parse_args(argv)
    snapshot = load_json(Path(args.offline))
    sys.stdout.write(json.dumps(analyze_feeds(snapshot), sort_keys=True, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
