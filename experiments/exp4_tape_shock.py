from decimal import Decimal
from typing import Any

from common import ONE_DOLLAR, mean_decimal, ratio_str, units_to_cents_str
from strategies import summarize_trades

SHOCK_UNITS = 800
SHOCK_WINDOW_SECONDS = 600
TRADE_HORIZONS = (5, 10, 20)
TIME_HORIZONS = (("1h", 3600), ("24h", 86400))
COOLDOWN_SECONDS = 3600
FOCUS_CATEGORIES = (
    "Mentions",
    "Entertainment",
    "Climate and Weather",
    "Politics",
    "Financials",
    "Science and Technology",
)
THIN_MAX_VOLUME = Decimal(20000)


def detect_shocks(trades: list[list[Any]]) -> list[dict[str, Any]]:
    shocks = []
    last_shock_ts: int | None = None
    for i in range(1, len(trades)):
        ts = trades[i][0]
        j = i - 1
        while j >= 0 and ts - trades[j][0] <= SHOCK_WINDOW_SECONDS:
            j -= 1
        base_index = j + 1 if j + 1 < i else i - 1
        base_price = int(trades[base_index][1])
        price = int(trades[i][1])
        move = price - base_price
        if abs(move) < SHOCK_UNITS:
            continue
        if last_shock_ts is not None and ts - last_shock_ts < COOLDOWN_SECONDS:
            continue
        last_shock_ts = ts
        shocks.append({"index": i, "ts": ts, "price": price, "base_price": base_price, "move": move})
    return shocks


def price_after_trades(trades: list[list[Any]], index: int, steps: int) -> int | None:
    target = index + steps
    if target >= len(trades):
        return None
    return int(trades[target][1])


def price_after_seconds(trades: list[list[Any]], index: int, seconds: int, close_ts: int) -> int | None:
    target_ts = trades[index][0] + seconds
    if target_ts > close_ts:
        return None
    found = None
    for row in trades[index + 1:]:
        if row[0] <= target_ts:
            found = int(row[1])
        else:
            break
    return found


def exit_pnl(direction: int, entry: int, exit_price: int, fee: Any) -> tuple[int, int]:
    if direction == 1:
        gross = exit_price - entry
        fees = fee.taker_units(entry) + fee.taker_units(exit_price)
    else:
        entry_no = ONE_DOLLAR - entry
        exit_no = ONE_DOLLAR - exit_price
        gross = exit_no - entry_no
        fees = fee.taker_units(entry_no) + fee.taker_units(exit_no)
    return gross, gross - fees


def evaluate_horizon(shocks: list[dict[str, Any]], label: str) -> dict[str, Any]:
    reverted = 0
    continued = 0
    flat = 0
    reversions = []
    fade = []
    follow = []
    for s in shocks:
        after = s["after"].get(label)
        if after is None:
            continue
        signed = (after - s["price"]) * (1 if s["move"] > 0 else -1)
        reversions.append(-signed)
        if signed < 0:
            reverted += 1
        elif signed > 0:
            continued += 1
        else:
            flat += 1
        follow_dir = 1 if s["move"] > 0 else -1
        gross, net = exit_pnl(follow_dir, s["price"], after, s["fee"])
        follow.append({"ticker": s["ticker"], "close_ts": s["ts"], "gross": gross, "net": net})
        gross, net = exit_pnl(-follow_dir, s["price"], after, s["fee"])
        fade.append({"ticker": s["ticker"], "close_ts": s["ts"], "gross": gross, "net": net})
    n = reverted + continued + flat
    return {
        "horizon": label,
        "shocks_evaluated": n,
        "reverted": reverted,
        "continued": continued,
        "unchanged": flat,
        "reversion_rate_of_moves": None if reverted + continued == 0 else ratio_str(reverted, reverted + continued),
        "mean_reversion_cents": units_to_cents_str(mean_decimal(reversions)),
        "fade_taker": summarize_trades(fade),
        "follow_taker": summarize_trades(follow),
    }


def run(dataset: list[dict[str, Any]]) -> dict[str, Any]:
    shocks: list[dict[str, Any]] = []
    markets_scanned = 0
    markets_with_shocks = 0
    for row in dataset:
        if row["category"] not in FOCUS_CATEGORIES:
            continue
        if row["volume"] > THIN_MAX_VOLUME:
            continue
        trades = row["trades"]
        if len(trades) < 8:
            continue
        markets_scanned += 1
        found = detect_shocks(trades)
        if found:
            markets_with_shocks += 1
        for s in found:
            after: dict[str, int | None] = {}
            for steps in TRADE_HORIZONS:
                after[f"{steps}_trades"] = price_after_trades(trades, s["index"], steps)
            for label, seconds in TIME_HORIZONS:
                after[label] = price_after_seconds(trades, s["index"], seconds, row["close_ts"])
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
                }
            )
    labels = [f"{s}_trades" for s in TRADE_HORIZONS] + [label for label, _ in TIME_HORIZONS]
    horizons = [evaluate_horizon(shocks, label) for label in labels]
    up = [s for s in shocks if s["move"] > 0]
    down = [s for s in shocks if s["move"] < 0]
    by_direction = {}
    for name, group in (("up_shocks", up), ("down_shocks", down)):
        by_direction[name] = {
            "shocks": len(group),
            "horizons": [evaluate_horizon(group, label) for label in ("10_trades", "1h")],
        }
    by_category = {}
    for category in sorted({s["category"] for s in shocks}):
        group = [s for s in shocks if s["category"] == category]
        by_category[category] = {"shocks": len(group), "horizon_10_trades": evaluate_horizon(group, "10_trades")}
    examples = []
    for s in sorted(shocks, key=lambda s: (-abs(s["move"]), s["ticker"], s["ts"]))[:10]:
        examples.append(
            {
                "ticker": s["ticker"],
                "category": s["category"],
                "base_price_cents": units_to_cents_str(s["base_price"]),
                "shock_price_cents": units_to_cents_str(s["price"]),
                "move_cents": units_to_cents_str(s["move"]),
                "price_after_10_trades_cents": units_to_cents_str(s["after"].get("10_trades")),
                "price_after_1h_cents": units_to_cents_str(s["after"].get("1h")),
                "result": s["result"],
            }
        )
    return {
        "experiment": "exp4_tape_shock",
        "title": "Big-print tape fader vs follower",
        "focus_categories": list(FOCUS_CATEGORIES),
        "thin_max_volume": str(THIN_MAX_VOLUME),
        "shock_threshold_cents": units_to_cents_str(SHOCK_UNITS),
        "shock_window_seconds": SHOCK_WINDOW_SECONDS,
        "markets_scanned": markets_scanned,
        "markets_with_shocks": markets_with_shocks,
        "shocks_detected": len(shocks),
        "up_shocks": len(up),
        "down_shocks": len(down),
        "horizons": horizons,
        "by_direction": by_direction,
        "by_category": by_category,
        "largest_shock_examples": examples,
        "execution_note": "entry at the shock print price and exit at the horizon print price, taker fee on both legs; real fills would also pay the spread",
    }
