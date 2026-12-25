import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

SHADOW_DIR = Path(__file__).resolve().parent
if str(SHADOW_DIR) not in sys.path:
    sys.path.insert(0, str(SHADOW_DIR))

from core import (
    KIND_PENNY_NO,
    LEDGER_PATH,
    MAKER_CHECK,
    MAKER_FILL,
    MICRO_PER_UNIT,
    RULES_PATH,
    SETTLEMENT,
    SIGNAL,
    load_rules,
    parse_ts,
    read_ledger,
    rules_sha256,
    strategy_kind,
    strategy_order,
)
from math_ops import median
from models import ONE_DOLLAR, parse_price

SETTLED_RESULTS = ("yes", "no")


def buy_no_gross(entry_price: int, result: str) -> int:
    return (ONE_DOLLAR if result == "no" else 0) - entry_price


def net_micro(gross_units: int, fee_micro: int | None) -> int:
    return gross_units * MICRO_PER_UNIT - (fee_micro or 0)


def cents(micro: int | Decimal | None, places: int = 4) -> str | None:
    if micro is None:
        return None
    quantum = Decimal(1).scaleb(-places)
    return str((Decimal(micro) / Decimal(10000)).quantize(quantum))


def units_cents(units: int | Decimal | None, places: int = 2) -> str | None:
    if units is None:
        return None
    quantum = Decimal(1).scaleb(-places)
    return str((Decimal(units) / Decimal(100)).quantize(quantum))


def ratio(numerator: int, denominator: int) -> str | None:
    if denominator == 0:
        return None
    return str((Decimal(numerator) / Decimal(denominator)).quantize(Decimal("0.0001")))


def trade_no_price(trade: dict[str, Any]) -> int | None:
    price = parse_price(trade.get("no_price_dollars"))
    if price is None:
        yes = parse_price(trade.get("yes_price_dollars"))
        price = None if yes is None else ONE_DOLLAR - yes
    return price


def maker_fill_from_trades(
    signal: dict[str, Any],
    trades: list[dict[str, Any]],
    until_ts: float | None = None,
) -> dict[str, Any] | None:
    if not signal.get("maker_eligible") or signal.get("passive_no_bid_price") is None:
        return None
    passive = int(signal["passive_no_bid_price"])
    start = parse_ts(signal["timestamp"])
    close = parse_ts(signal["close_time"])
    end = close
    if until_ts is not None and (end is None or until_ts < end):
        end = until_ts
    hits = []
    for trade in trades:
        if trade.get("is_block_trade"):
            continue
        if str(trade.get("taker_side") or "") != "yes":
            continue
        ts = parse_ts(trade.get("created_time"))
        no_price = trade_no_price(trade)
        if ts is None or no_price is None or start is None:
            continue
        if ts <= start:
            continue
        if end is not None and ts >= end:
            continue
        if no_price <= passive:
            hits.append((ts, no_price, str(trade.get("trade_id") or "")))
    if not hits:
        return None
    hits.sort()
    ts, no_price, trade_id = hits[0]
    return {"fill_trade_ts": ts, "fill_no_price": no_price, "fill_trade_id": trade_id, "crossing_trades": len(hits)}


def fold_ledger(records: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    states: dict[tuple[str, str], dict[str, Any]] = {}
    for record in records:
        key = (record.get("strategy_id"), record.get("ticker"))
        kind = record.get("record_type")
        if kind == SIGNAL:
            if key not in states:
                states[key] = {
                    "signal": record,
                    "status": "open",
                    "maker_filled": False,
                    "maker_fill": None,
                    "maker_checks": 0,
                    "last_maker_check": None,
                    "settlement": None,
                }
            continue
        state = states.get(key)
        if state is None:
            continue
        if kind == MAKER_CHECK:
            state["maker_checks"] += 1
            state["last_maker_check"] = record.get("timestamp")
        elif kind == MAKER_FILL:
            if not state["maker_filled"]:
                state["maker_filled"] = True
                state["maker_fill"] = record
        elif kind == SETTLEMENT:
            if state["settlement"] is None:
                state["settlement"] = record
                state["status"] = "settled"
    return states


def settlement_record(
    state: dict[str, Any],
    market: dict[str, Any],
    timestamp: str,
    rules_hash: str,
) -> dict[str, Any] | None:
    signal = state["signal"]
    status = str(market.get("status") or "")
    result = str(market.get("result") or "")
    rules = state.get("rules")
    settled_statuses = ("determined", "settled", "finalized") if rules is None else tuple(rules["settlement"]["settled_statuses"])
    if status not in settled_statuses or result == "":
        return None
    scored = result in SETTLED_RESULTS
    record: dict[str, Any] = {
        "record_type": SETTLEMENT,
        "status": "settled",
        "timestamp": timestamp,
        "rules_sha256": rules_hash,
        "strategy_id": signal["strategy_id"],
        "ticker": signal["ticker"],
        "category": signal["category"],
        "close_time": str(market.get("close_time") or signal["close_time"]),
        "market_status": status,
        "result": result,
        "settlement_ts": market.get("settlement_ts"),
        "scored": scored,
        "maker_filled": bool(state["maker_filled"]),
        "taker_eligible": bool(signal.get("taker_eligible")),
        "maker_eligible": bool(signal.get("maker_eligible")),
    }
    taker_gross = None
    taker_net = None
    if scored and signal.get("taker_eligible") and signal.get("executable_no_ask") is not None:
        taker_gross = buy_no_gross(int(signal["executable_no_ask"]), result)
        taker_net = net_micro(taker_gross, signal.get("taker_fee_micro"))
    maker_gross = None
    maker_net = None
    if scored and signal.get("maker_eligible"):
        if state["maker_filled"] and signal.get("passive_no_bid_price") is not None:
            maker_gross = buy_no_gross(int(signal["passive_no_bid_price"]), result)
            maker_net = net_micro(maker_gross, signal.get("maker_fee_micro"))
        else:
            maker_gross = 0
            maker_net = 0
    record.update(
        {
            "taker_gross_units": taker_gross,
            "taker_net_micro": taker_net,
            "maker_gross_units": maker_gross,
            "maker_net_micro": maker_net,
        }
    )
    return record


def pnl_summary(values_micro: list[int], wins: int) -> dict[str, Any]:
    n = len(values_micro)
    total = sum(values_micro)
    return {
        "trades": n,
        "wins": wins,
        "win_rate": ratio(wins, n),
        "net_total_cents": cents(total),
        "net_ev_cents": None if n == 0 else cents(Decimal(total) / Decimal(n)),
        "worst_net_cents": None if n == 0 else cents(min(values_micro)),
    }


def mode_stats(states: list[dict[str, Any]], mode: str) -> dict[str, Any]:
    eligible = [s for s in states if s["signal"].get(f"{mode}_eligible")]
    settled = [s for s in eligible if s["status"] == "settled"]
    scored = [s for s in settled if s["settlement"].get("scored")]
    if mode == "maker":
        filled_all = [s for s in eligible if s["maker_filled"]]
        filled_scored = [s for s in scored if s["maker_filled"]]
        values = [int(s["settlement"]["maker_net_micro"]) for s in filled_scored if s["settlement"].get("maker_net_micro") is not None]
        wins = sum(1 for s in filled_scored if s["settlement"].get("result") == "no")
        out = pnl_summary(values, wins)
        out.update(
            {
                "eligible": len(eligible),
                "filled": len(filled_all),
                "fill_rate": ratio(len(filled_all), len(eligible)),
                "settled": len(settled),
                "settled_filled": len(filled_scored),
                "settled_unfilled": len(scored) - len(filled_scored),
            }
        )
        return out
    values = [int(s["settlement"]["taker_net_micro"]) for s in scored if s["settlement"].get("taker_net_micro") is not None]
    wins = sum(1 for s in scored if s["settlement"].get("result") == "no" and s["settlement"].get("taker_net_micro") is not None)
    out = pnl_summary(values, wins)
    out.update({"eligible": len(eligible), "settled": len(settled)})
    return out


def quote_stats(states: list[dict[str, Any]]) -> dict[str, Any]:
    signals = [s["signal"] for s in states]
    with_no_ask = [s for s in signals if s.get("executable_no_ask") is not None]
    empty_bid = [s for s in signals if s.get("best_yes_bid") is None]
    no_asks = [int(s["executable_no_ask"]) for s in with_no_ask]
    depths = [Decimal(s["no_ask_depth"]) for s in with_no_ask if s.get("no_ask_depth") is not None]
    spreads = [int(s["spread"]) for s in signals if s.get("spread") is not None]
    return {
        "signals": len(signals),
        "with_live_executable_no_ask": len(with_no_ask),
        "empty_yes_bid": len(empty_bid),
        "taker_eligible": sum(1 for s in signals if s.get("taker_eligible")),
        "maker_eligible": sum(1 for s in signals if s.get("maker_eligible")),
        "median_executable_no_ask_cents": units_cents(median(no_asks)),
        "median_no_ask_depth_contracts": None if not depths else str(median(depths).quantize(Decimal("0.01"))),
        "median_spread_cents": units_cents(median(spreads)),
    }


def group_report(states: list[dict[str, Any]]) -> dict[str, Any]:
    report = quote_stats(states)
    report["open"] = sum(1 for s in states if s["status"] == "open")
    report["settled"] = sum(1 for s in states if s["status"] == "settled")
    report["void"] = sum(1 for s in states if s["settlement"] is not None and not s["settlement"].get("scored"))
    report["taker"] = mode_stats(states, "taker")
    report["maker"] = mode_stats(states, "maker")
    return report


def report_strategies(records: list[dict[str, Any]], rules: dict[str, Any] | None) -> list[tuple[str, str | None]]:
    if rules is not None:
        return [(s, strategy_kind(s, rules)) for s in strategy_order(rules)]
    seen = sorted({str(r["strategy_id"]) for r in records if r.get("strategy_id")})
    out: list[tuple[str, str | None]] = []
    for s in seen:
        if s.startswith("exp5"):
            out.append((s, None))
    for s in seen:
        if not s.startswith("exp5"):
            out.append((s, None))
    return out


def build_report(
    records: list[dict[str, Any]],
    rules_hash: str,
    rules: dict[str, Any] | None = None,
) -> dict[str, Any]:
    states = fold_ledger(records)
    hashes = sorted({str(r.get("rules_sha256")) for r in records})
    report: dict[str, Any] = {
        "ledger_records": len(records),
        "signals": sum(1 for r in records if r.get("record_type") == SIGNAL),
        "current_rules_sha256": rules_hash,
        "ledger_rules_sha256": hashes,
        "rules_hash_matches_ledger": all(h == rules_hash for h in hashes),
        "strategies": {},
    }
    for strategy_id, kind in report_strategies(records, rules):
        members = [s for key, s in sorted(states.items()) if key[0] == strategy_id]
        item = group_report(members)
        penny = kind == KIND_PENNY_NO if kind is not None else not strategy_id.startswith("exp5")
        if penny:
            item["weather"] = group_report([s for s in members if s["signal"].get("is_weather")])
            item["non_weather"] = group_report([s for s in members if not s["signal"].get("is_weather")])
        else:
            item["earnings_call"] = group_report([s for s in members if s["signal"].get("is_earnings_call")])
            item["other_mentions"] = group_report([s for s in members if not s["signal"].get("is_earnings_call")])
        by_category: dict[str, int] = {}
        for s in members:
            category = s["signal"].get("category") or "Unknown"
            by_category[category] = by_category.get(category, 0) + 1
        item["signals_by_category"] = {k: by_category[k] for k in sorted(by_category)}
        report["strategies"][strategy_id] = item
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ledger", default=str(LEDGER_PATH))
    parser.add_argument("--rules", default=str(RULES_PATH))
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    rules = load_rules(Path(args.rules))
    records = read_ledger(Path(args.ledger))
    report = build_report(records, rules_sha256(Path(args.rules)), rules)
    if args.json:
        print(json.dumps(report, sort_keys=True, indent=2))
    else:
        print(json.dumps(report, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
