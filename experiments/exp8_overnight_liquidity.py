from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from common import units_to_cents_str
from exp4_tape_shock import (
    FOCUS_CATEGORIES,
    SHOCK_UNITS,
    THIN_MAX_VOLUME,
    detect_shocks,
    evaluate_horizon,
    price_after_trades,
)

EASTERN = ZoneInfo("America/New_York")
HORIZONS = (5, 10, 20)
SESSION_ORDER = ("regular_hours_weekday", "overnight_weekday", "shoulder_weekday", "weekend")


def session_bucket(ts: int) -> str:
    local = datetime.fromtimestamp(ts, EASTERN)
    minutes = local.hour * 60 + local.minute
    if local.weekday() >= 5:
        return "weekend"
    if 9 * 60 + 30 <= minutes < 16 * 60:
        return "regular_hours_weekday"
    if minutes >= 20 * 60 or minutes < 7 * 60:
        return "overnight_weekday"
    return "shoulder_weekday"


def day_type(ts: int) -> str:
    local = datetime.fromtimestamp(ts, EASTERN)
    return "weekend" if local.weekday() >= 5 else "weekday"


def collect_shocks(dataset: list[dict[str, Any]], thin_only: bool) -> tuple[list[dict[str, Any]], int]:
    shocks: list[dict[str, Any]] = []
    scanned = 0
    for row in dataset:
        if row["category"] not in FOCUS_CATEGORIES:
            continue
        if thin_only and row["volume"] > THIN_MAX_VOLUME:
            continue
        trades = row["trades"]
        if len(trades) < 8:
            continue
        scanned += 1
        for s in detect_shocks(trades):
            after = {f"{steps}_trades": price_after_trades(trades, s["index"], steps) for steps in HORIZONS}
            shocks.append(
                {
                    "ticker": row["ticker"],
                    "category": row["category"],
                    "ts": s["ts"],
                    "price": s["price"],
                    "base_price": s["base_price"],
                    "move": s["move"],
                    "after": after,
                    "fee": row["fee"],
                    "result": row["result"],
                    "session": session_bucket(s["ts"]),
                    "day_type": day_type(s["ts"]),
                }
            )
    return shocks, scanned


def group_report(shocks: list[dict[str, Any]], key: str, order: tuple[str, ...]) -> list[dict[str, Any]]:
    out = []
    for name in order:
        group = [s for s in shocks if s[key] == name]
        out.append(
            {
                key: name,
                "shocks": len(group),
                "up_shocks": sum(1 for s in group if s["move"] > 0),
                "down_shocks": sum(1 for s in group if s["move"] < 0),
                "horizons": [evaluate_horizon(group, f"{steps}_trades") for steps in HORIZONS],
            }
        )
    return out


def fade_net(report: dict[str, Any], horizon: str) -> str | None:
    for h in report["horizons"]:
        if h["horizon"] == horizon:
            return h["fade_taker"]["net_ev_cents"]
    return None


def examples(shocks: list[dict[str, Any]], limit: int = 8) -> list[dict[str, Any]]:
    out = []
    for s in sorted(shocks, key=lambda s: (-abs(s["move"]), s["ticker"], s["ts"]))[:limit]:
        out.append(
            {
                "ticker": s["ticker"],
                "category": s["category"],
                "session": s["session"],
                "time_et": datetime.fromtimestamp(s["ts"], EASTERN).strftime("%Y-%m-%d %H:%M ET"),
                "move_cents": units_to_cents_str(s["move"]),
                "shock_price_cents": units_to_cents_str(s["price"]),
                "price_after_10_trades_cents": units_to_cents_str(s["after"].get("10_trades")),
            }
        )
    return out


def run(dataset: list[dict[str, Any]]) -> dict[str, Any]:
    thin_shocks, thin_scanned = collect_shocks(dataset, thin_only=True)
    all_shocks, all_scanned = collect_shocks(dataset, thin_only=False)
    thin_sessions = group_report(thin_shocks, "session", SESSION_ORDER)
    all_sessions = group_report(all_shocks, "session", SESSION_ORDER)
    by_category = []
    for category in sorted({s["category"] for s in all_shocks}):
        group = [s for s in all_shocks if s["category"] == category]
        by_category.append(
            {
                "category": category,
                "shocks": len(group),
                "sessions": group_report(group, "session", SESSION_ORDER),
            }
        )
    return {
        "experiment": "exp8_overnight_liquidity",
        "title": "Overnight and weekend liquidity tax on tape-shock fading",
        "shock_threshold_cents": units_to_cents_str(SHOCK_UNITS),
        "focus_categories": list(FOCUS_CATEGORIES),
        "session_definitions_et": {
            "regular_hours_weekday": "Mon-Fri 09:30-16:00 America/New_York",
            "overnight_weekday": "Mon-Fri 20:00-07:00 America/New_York",
            "shoulder_weekday": "Mon-Fri 07:00-09:30 and 16:00-20:00 America/New_York",
            "weekend": "Saturday and Sunday America/New_York",
        },
        "thin_markets": {
            "definition": f"Round 1 filter: total volume <= {THIN_MAX_VOLUME}",
            "markets_scanned": thin_scanned,
            "shocks_detected": len(thin_shocks),
            "by_session": thin_sessions,
            "by_day_type": group_report(thin_shocks, "day_type", ("weekday", "weekend")),
        },
        "all_focus_markets": {
            "markets_scanned": all_scanned,
            "shocks_detected": len(all_shocks),
            "by_session": all_sessions,
            "by_day_type": group_report(all_shocks, "day_type", ("weekday", "weekend")),
            "by_category": by_category,
        },
        "largest_shock_examples": examples(all_shocks),
        "execution_note": "entry at the shock print and exit at the horizon print, taker fee on both legs; real fills would also pay the spread, which is wider in thin hours",
    }
