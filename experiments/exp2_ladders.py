import re
from decimal import Decimal
from typing import Any

from common import ONE_DOLLAR, FeeModel, is_sports_record, parse_price, parse_ts, series_categories, units_to_cents_str
from models import OrderBook

MONTHS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
BEFORE_DATE = re.compile(
    r"^\s*(?:before|by)\s+(?:(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+)?(?:(\d{1,2})(?:st|nd|rd|th)?,?\s+)?(\d{4})\b",
    re.IGNORECASE,
)
MONTH_WORD = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
RULE_DATE = re.compile(
    r"\b(?:" + MONTH_WORD + r"\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s+\d{4})?|\d{1,2}/\d{1,2}/\d{2,4}|(?:19|20)\d{2})\b"
    r"(?:\s+at\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)?\s*(?:et|utc)?)?",
    re.IGNORECASE,
)
RULE_FILLER = frozenset({"streaming", "subscription", "plan"})
UP_TYPES = ("greater", "greater_or_equal")
DOWN_TYPES = ("less", "less_or_equal")
ACTIVE = "active"


def parse_before_deadline(text: str) -> int | None:
    match = BEFORE_DATE.match(text or "")
    if match is None:
        return None
    month_text, day_text, year_text = match.groups()
    year = int(year_text)
    if month_text is None:
        month = 1
        day = 1
    else:
        month = MONTHS[month_text.lower()[:3]]
        day = int(day_text) if day_text else 1
    if day < 1 or day > 31:
        return None
    return year * 10000 + month * 100 + day


class Quote:
    def __init__(self, ticker: str, label: str, bid: int | None, ask: int | None, source: str, fee: FeeModel) -> None:
        self.ticker = ticker
        self.label = label
        self.bid = bid
        self.ask = ask
        self.source = source
        self.fee = fee

    def two_sided(self) -> bool:
        return self.bid is not None and self.ask is not None and self.bid > 0 and self.ask < ONE_DOLLAR and self.ask >= self.bid

    def mid(self) -> Decimal | None:
        if self.bid is None or self.ask is None:
            return None
        return Decimal(self.bid + self.ask) / Decimal(2)


def quote_for(
    market: dict[str, Any],
    orderbooks: dict[str, Any],
    fee: FeeModel,
) -> Quote:
    ticker = str(market["ticker"])
    label = str(market.get("yes_sub_title") or market.get("title") or ticker)
    if ticker in orderbooks:
        book = OrderBook.from_api(ticker, orderbooks[ticker])
        best_bid = book.best_yes_bid()
        bid = None if best_bid is None else best_bid.price
        ask = book.best_yes_ask()
        return Quote(ticker, label, bid, ask, "orderbook", fee)
    return Quote(
        ticker,
        label,
        parse_price(market.get("yes_bid_dollars")),
        parse_price(market.get("yes_ask_dollars")),
        "market",
        fee,
    )


def evaluate_pair(ladder_id: str, kind: str, group: str, category: str, strict: Quote, loose: Quote, strict_key: str, loose_key: str) -> dict[str, Any] | None:
    if not strict.two_sided() or not loose.two_sided():
        return None
    strict_mid = strict.mid()
    loose_mid = loose.mid()
    executable = strict.bid > loose.ask
    mid_violation = strict_mid > loose_mid
    if not executable and not mid_violation:
        return None
    gross = strict.bid - loose.ask
    sell_fee = strict.fee.taker_units(strict.bid)
    buy_fee = loose.fee.taker_units(loose.ask)
    net = gross - sell_fee - buy_fee
    maker_net = gross - strict.fee.maker_units(strict.bid) - loose.fee.maker_units(loose.ask)
    return {
        "ladder": ladder_id,
        "kind": kind,
        "group": group,
        "category": category,
        "stricter_ticker": strict.ticker,
        "stricter_label": strict.label,
        "stricter_key": strict_key,
        "stricter_bid_cents": units_to_cents_str(strict.bid),
        "stricter_ask_cents": units_to_cents_str(strict.ask),
        "looser_ticker": loose.ticker,
        "looser_label": loose.label,
        "looser_key": loose_key,
        "looser_bid_cents": units_to_cents_str(loose.bid),
        "looser_ask_cents": units_to_cents_str(loose.ask),
        "executable_cross": executable,
        "mid_inversion": mid_violation,
        "gross_locked_cents": units_to_cents_str(gross),
        "taker_fees_cents": units_to_cents_str(sell_fee + buy_fee),
        "net_locked_taker_cents": units_to_cents_str(net),
        "net_locked_maker_cents": units_to_cents_str(maker_net),
        "quote_sources": sorted({strict.source, loose.source}),
        "_gross": gross,
        "_net": net,
        "_maker_net": maker_net,
        "_mid_gap": strict_mid - loose_mid,
    }


def scan_ordered_ladder(
    ladder_id: str,
    kind: str,
    group: str,
    category: str,
    ordered: list[tuple[Any, Quote, str]],
    stats: dict[str, int],
) -> list[dict[str, Any]]:
    violations = []
    for i in range(len(ordered)):
        for j in range(i + 1, len(ordered)):
            loose_quote = ordered[i][1]
            strict_quote = ordered[j][1]
            if not loose_quote.two_sided() or not strict_quote.two_sided():
                continue
            stats["pairs_checked"] += 1
            row = evaluate_pair(
                ladder_id,
                kind,
                group,
                category,
                strict_quote,
                loose_quote,
                ordered[j][2],
                ordered[i][2],
            )
            if row is not None:
                violations.append(row)
    return violations


def threshold_ladders(event: dict[str, Any], orderbooks: dict[str, Any], fees: dict[str, FeeModel]) -> list[tuple[str, list[tuple[Decimal, Quote, str]]]]:
    fee = fees.get(str(event.get("series_ticker") or ""), FeeModel.default())
    active = [m for m in event.get("markets") or [] if m.get("status") == ACTIVE]
    by_close: dict[str, list[dict[str, Any]]] = {}
    for m in active:
        by_close.setdefault(str(m.get("close_time") or ""), []).append(m)
    ladders = []
    for close_time in sorted(by_close):
        markets = by_close[close_time]
        ups: dict[Decimal, dict[str, Any]] = {}
        for m in markets:
            if m.get("strike_type") in UP_TYPES and m.get("floor_strike") is not None:
                ups.setdefault(Decimal(str(m["floor_strike"])), m)
        if len(ups) >= 2:
            ordered = [(k, quote_for(ups[k], orderbooks, fee), f"floor {k}") for k in sorted(ups)]
            ladders.append(("threshold_above", ordered))
        downs: dict[Decimal, dict[str, Any]] = {}
        for m in markets:
            if m.get("strike_type") in DOWN_TYPES and m.get("cap_strike") is not None:
                downs.setdefault(Decimal(str(m["cap_strike"])), m)
        if len(downs) >= 2:
            ordered = [(k, quote_for(downs[k], orderbooks, fee), f"cap {k}") for k in sorted(downs, reverse=True)]
            ladders.append(("threshold_below", ordered))
    return ladders


def within_event_time_ladder(event: dict[str, Any], orderbooks: dict[str, Any], fees: dict[str, FeeModel]) -> list[tuple[int, Quote, str]]:
    fee = fees.get(str(event.get("series_ticker") or ""), FeeModel.default())
    by_deadline: dict[int, dict[str, Any]] = {}
    for m in event.get("markets") or []:
        if m.get("status") != ACTIVE:
            continue
        deadline = parse_before_deadline(str(m.get("yes_sub_title") or ""))
        if deadline is None:
            continue
        by_deadline.setdefault(deadline, m)
    if len(by_deadline) < 2:
        return []
    return [(k, quote_for(by_deadline[k], orderbooks, fee), f"deadline {k}") for k in sorted(by_deadline, reverse=True)]


def normalized_rules(text: str) -> str:
    lowered = RULE_DATE.sub(" <date> ", text.lower())
    words = re.sub(r"[^a-z<>]+", " ", lowered).split()
    return " ".join(w for w in words if w not in RULE_FILLER)


def cross_event_time_ladders(events: list[dict[str, Any]], orderbooks: dict[str, Any], fees: dict[str, FeeModel]) -> dict[str, list[tuple[int, Quote, str]]]:
    groups: dict[str, dict[int, dict[str, Any]]] = {}
    for event in events:
        markets = [m for m in event.get("markets") or [] if m.get("status") == ACTIVE]
        if len(markets) != 1:
            continue
        market = markets[0]
        deadline = parse_before_deadline(str(event.get("sub_title") or ""))
        if deadline is None:
            deadline = parse_before_deadline(str(market.get("yes_sub_title") or ""))
        if deadline is None:
            continue
        suffix = str(market["ticker"])[len(str(event.get("event_ticker") or "")):]
        rules = normalized_rules(str(market.get("rules_primary") or event.get("title") or ""))
        key = f"{event.get('series_ticker')}|{suffix}|{market.get('strike_type') or ''}|{market.get('floor_strike')}|{market.get('cap_strike')}|{rules}"
        groups.setdefault(key, {}).setdefault(deadline, market)
    out = {}
    for key in sorted(groups):
        members = groups[key]
        if len(members) < 2:
            continue
        series = key.split("|", 1)[0]
        fee = fees.get(series, FeeModel.default())
        out[key] = [(k, quote_for(members[k], orderbooks, fee), f"deadline {k}") for k in sorted(members, reverse=True)]
    return out


def public_row(row: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in row.items() if not k.startswith("_")}


def run(snapshot: dict[str, Any]) -> dict[str, Any]:
    series = snapshot.get("series") or []
    series_cats = series_categories(series)
    fees = {}
    for raw in series:
        fees[str(raw.get("ticker", ""))] = FeeModel(
            fee_type=str(raw.get("fee_type") or "quadratic"),
            multiplier=Decimal(str(raw.get("fee_multiplier", 1))),
        )
    orderbooks = snapshot.get("orderbooks") or {}
    events = []
    sports = 0
    for raw in snapshot.get("events") or []:
        if is_sports_record(str(raw.get("category") or ""), str(raw.get("series_ticker") or ""), str(raw.get("event_ticker") or ""), series_cats):
            sports += 1
            continue
        events.append(raw)
    events.sort(key=lambda e: str(e.get("event_ticker")))
    stats = {
        "threshold_ladders": 0,
        "time_ladders_within_event": 0,
        "time_ladders_cross_event": 0,
        "pairs_checked": 0,
    }
    violations: list[dict[str, Any]] = []
    for event in events:
        category = str(event.get("category") or "")
        for kind, ordered in threshold_ladders(event, orderbooks, fees):
            stats["threshold_ladders"] += 1
            violations.extend(
                scan_ordered_ladder(str(event["event_ticker"]), kind, str(event["event_ticker"]), category, ordered, stats)
            )
        timed = within_event_time_ladder(event, orderbooks, fees)
        if timed:
            stats["time_ladders_within_event"] += 1
            violations.extend(
                scan_ordered_ladder(str(event["event_ticker"]), "time_within_event", str(event["event_ticker"]), category, timed, stats)
            )
    for key, ordered in cross_event_time_ladders(events, orderbooks, fees).items():
        stats["time_ladders_cross_event"] += 1
        violations.extend(
            scan_ordered_ladder(key, "time_cross_event", key.split("|", 1)[0], "", ordered, stats)
        )
    executable = [v for v in violations if v["executable_cross"]]
    profitable = [v for v in executable if v["_net"] > 0]
    maker_profitable = [v for v in executable if v["_maker_net"] > 0]
    mid_only = [v for v in violations if v["mid_inversion"] and not v["executable_cross"]]
    by_kind: dict[str, dict[str, int]] = {}
    for v in violations:
        entry = by_kind.setdefault(v["kind"], {"violations": 0, "executable_crosses": 0, "net_profitable_taker": 0, "mid_inversions_only": 0})
        entry["violations"] += 1
        if v["executable_cross"]:
            entry["executable_crosses"] += 1
        if v["executable_cross"] and v["_net"] > 0:
            entry["net_profitable_taker"] += 1
        if v["mid_inversion"] and not v["executable_cross"]:
            entry["mid_inversions_only"] += 1
    top_exec = sorted(executable, key=lambda v: (-v["_net"], v["stricter_ticker"], v["looser_ticker"]))[:15]
    top_mid = sorted(mid_only, key=lambda v: (-v["_mid_gap"], v["stricter_ticker"], v["looser_ticker"]))[:15]
    return {
        "experiment": "exp2_ladders",
        "title": "Monotonicity and time-horizon ladder violation hunter",
        "snapshot_fetched_at_utc": snapshot.get("fetched_at_utc"),
        "non_sports_events": len(events),
        "sports_events_filtered": sports,
        "orderbooks_available": len(orderbooks),
        "stats": stats,
        "violations_total": len(violations),
        "executable_crosses": len(executable),
        "executable_crosses_profitable_after_taker_fees": len(profitable),
        "executable_crosses_profitable_after_maker_fees": len(maker_profitable),
        "mid_inversions_not_executable": len(mid_only),
        "best_net_locked_taker_cents": units_to_cents_str(max((v["_net"] for v in executable), default=None)),
        "best_gross_locked_cents": units_to_cents_str(max((v["_gross"] for v in executable), default=None)),
        "sum_positive_net_locked_taker_cents": units_to_cents_str(sum(v["_net"] for v in profitable)),
        "by_kind": {k: by_kind[k] for k in sorted(by_kind)},
        "top_executable": [public_row(v) for v in top_exec],
        "top_mid_inversions": [public_row(v) for v in top_mid],
    }
