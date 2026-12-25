import hashlib
import json
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from math_ops import SPORTS_CATEGORY, maker_fee_micro, taker_fee_micro
from models import ONE_DOLLAR, OrderBook, SeriesInfo, parse_price

RULES_PATH = Path(__file__).resolve().parent / "preregistered_rules.json"
LEDGER_PATH = ROOT / "logs" / "shadow_ledger.jsonl"
EXP1 = "exp1_penny_no_v1"
EXP5 = "exp5_mentions_short_v1"
STRATEGY_ORDER = (EXP5, EXP1)
KIND_PENNY_NO = "penny_no"
KIND_MENTIONS_SHORT = "mentions_short"
GROUP_CATEGORY = "category"
GROUP_EARNINGS_SPLIT = "earnings_call_vs_other"
MICRO_PER_UNIT = 100
SIGNAL = "signal"
MAKER_CHECK = "maker_check"
MAKER_FILL = "maker_fill"
SETTLEMENT = "settlement"


def canonical_line(record: dict[str, Any]) -> str:
    return json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def rules_sha256(path: Path = RULES_PATH) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_rules(path: Path = RULES_PATH) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def parse_ts(value: str | None) -> float | None:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def iso_from_ts(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def qty_str(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return str(value.quantize(Decimal("0.01")))


@dataclass(frozen=True)
class SeriesIndex:
    by_ticker: dict[str, SeriesInfo]

    @staticmethod
    def from_api(series: Iterable[dict[str, Any]]) -> "SeriesIndex":
        return SeriesIndex(by_ticker={str(s.get("ticker", "")): SeriesInfo.from_api(s) for s in series})

    def resolve(self, event_ticker: str) -> str | None:
        parts = event_ticker.split("-")
        for k in range(len(parts), 0, -1):
            head = "-".join(parts[:k])
            if head in self.by_ticker:
                return head
            if "KX" + head in self.by_ticker:
                return "KX" + head
        return None


@dataclass(frozen=True)
class Candidate:
    ticker: str
    event_ticker: str
    series_ticker: str
    category: str
    series_categories: tuple[str, ...]
    status: str
    close_time: str
    listing_yes_bid: int | None
    listing_yes_ask: int | None
    fee_type: str
    fee_multiplier: Decimal
    market_type: str


def positive_price(value: int | None) -> int | None:
    if value is None or value <= 0:
        return None
    return value


def candidate_from_market(
    raw: dict[str, Any],
    index: SeriesIndex,
    event_meta: dict[str, tuple[str, str]] | None = None,
) -> Candidate:
    event_ticker = str(raw.get("event_ticker") or "")
    series_ticker = index.resolve(event_ticker)
    category = ""
    if event_meta is not None and event_ticker in event_meta:
        meta_series, meta_category = event_meta[event_ticker]
        if meta_series:
            series_ticker = meta_series
        category = meta_category
    series = index.by_ticker.get(series_ticker or "")
    if not category and series is not None:
        category = series.category
    return Candidate(
        ticker=str(raw["ticker"]),
        event_ticker=event_ticker,
        series_ticker=series_ticker or "",
        category=category or "Unknown",
        series_categories=() if series is None else tuple(sorted(set((series.category,) + series.categories))),
        status=str(raw.get("status") or ""),
        close_time=str(raw.get("close_time") or ""),
        listing_yes_bid=positive_price(parse_price(raw.get("yes_bid_dollars"))),
        listing_yes_ask=positive_price(parse_price(raw.get("yes_ask_dollars"))),
        fee_type="quadratic" if series is None else series.fee_type,
        fee_multiplier=Decimal(1) if series is None else series.fee_multiplier,
        market_type=str(raw.get("market_type") or "binary"),
    )


def is_excluded(candidate: Candidate, rules: dict[str, Any]) -> bool:
    universe = rules["universe"]
    names = [candidate.category] + list(candidate.series_categories)
    if universe["exclude_sports"] and any(n.strip().lower() == SPORTS_CATEGORY for n in names):
        return True
    if universe["exclude_multivariate"]:
        prefixes = tuple(p.upper() for p in universe["multivariate_prefixes"])
        ids = (candidate.ticker.upper(), candidate.event_ticker.upper(), candidate.series_ticker.upper())
        if any(i.startswith(prefixes) for i in ids):
            return True
        if candidate.market_type not in ("", "binary"):
            return True
    return False


def strategy_kind(strategy_id: str, rules: dict[str, Any]) -> str:
    spec = rules["strategies"][strategy_id]
    kind = spec.get("kind")
    if kind:
        return str(kind)
    if "yes_mid_min" in spec or "yes_mid_max" in spec:
        return KIND_MENTIONS_SHORT
    if "yes_ask_min" in spec or "yes_ask_max" in spec:
        return KIND_PENNY_NO
    if strategy_id.startswith("exp5"):
        return KIND_MENTIONS_SHORT
    return KIND_PENNY_NO


def strategy_order(rules: dict[str, Any]) -> tuple[str, ...]:
    strategies = rules["strategies"]
    explicit = rules.get("capture", {}).get("strategy_order")
    if explicit:
        ordered = [str(s) for s in explicit if str(s) in strategies]
        ordered += sorted(s for s in strategies if s not in ordered)
        return tuple(ordered)
    mentions = sorted(s for s in strategies if strategy_kind(s, rules) == KIND_MENTIONS_SHORT)
    rest = sorted(s for s in strategies if strategy_kind(s, rules) != KIND_MENTIONS_SHORT)
    return tuple(mentions + rest)


def close_hours_bounds(spec: dict[str, Any]) -> tuple[float, float | None]:
    low = spec["min_hours_to_close"] if "min_hours_to_close" in spec else spec.get("close_hours_min", 0)
    if "max_hours_to_close" in spec:
        high = spec["max_hours_to_close"]
    else:
        high = spec.get("close_hours_max")
    return float(low or 0), None if high is None else float(high)


def within_close_window(strategy_id: str, candidate: Candidate, now_ts: float, rules: dict[str, Any]) -> bool:
    low, high = close_hours_bounds(rules["strategies"][strategy_id])
    hours = hours_to_close(candidate.close_time, now_ts)
    if hours is None or hours < low:
        return False
    return high is None or hours <= high


def is_mentions(candidate: Candidate, rules: dict[str, Any]) -> bool:
    universe = rules["universe"]
    target = universe["mentions_category"]
    if candidate.category == target or target in candidate.series_categories:
        return True
    prefixes = tuple(p.upper() for p in universe["earnings_call_series_prefixes"])
    ids = (candidate.ticker.upper(), candidate.event_ticker.upper(), candidate.series_ticker.upper())
    if any(i.startswith(prefixes) for i in ids):
        return True
    markers = tuple(m.upper() for m in universe.get("mentions_ticker_markers", ["MENTION"]))
    return any(marker in i for i in ids for marker in markers)


def price_matches(strategy_id: str, candidate: Candidate, bid: int | None, ask: int | None, rules: dict[str, Any]) -> bool:
    spec = rules["strategies"][strategy_id]
    if strategy_kind(strategy_id, rules) == KIND_PENNY_NO:
        return ask is not None and spec["yes_ask_min"] <= ask <= spec["yes_ask_max"]
    if not is_mentions(candidate, rules):
        return False
    if spec.get("require_yes_bid", True) and bid is None:
        return False
    if spec.get("require_yes_ask", True) and ask is None:
        return False
    if bid is not None and ask is not None:
        return 2 * spec["yes_mid_min"] <= bid + ask <= 2 * spec["yes_mid_max"]
    quoted = ask if bid is None else bid
    if quoted is None:
        return False
    return spec["yes_mid_min"] <= quoted <= spec["yes_mid_max"]


def hours_to_close(close_time: str, now_ts: float) -> float | None:
    close_ts = parse_ts(close_time)
    if close_ts is None:
        return None
    return (close_ts - now_ts) / 3600.0


def listing_matches(strategy_id: str, candidate: Candidate, now_ts: float, rules: dict[str, Any]) -> bool:
    if candidate.status != rules["universe"]["market_status"]:
        return False
    if is_excluded(candidate, rules):
        return False
    if not within_close_window(strategy_id, candidate, now_ts, rules):
        return False
    return price_matches(strategy_id, candidate, candidate.listing_yes_bid, candidate.listing_yes_ask, rules)


@dataclass(frozen=True)
class BookQuote:
    best_yes_bid: int | None
    best_yes_bid_size: Decimal | None
    best_yes_ask: int | None
    best_yes_ask_size: Decimal | None


def book_quote(book: OrderBook) -> BookQuote:
    yes = book.best_yes_bid()
    no = book.best_no_bid()
    bid = None if yes is None else positive_price(yes.price)
    ask = None if no is None else positive_price(ONE_DOLLAR - no.price)
    return BookQuote(
        best_yes_bid=bid,
        best_yes_bid_size=None if bid is None else yes.size,
        best_yes_ask=ask,
        best_yes_ask_size=None if ask is None else no.size,
    )


def is_weather(candidate: Candidate, rules: dict[str, Any]) -> bool:
    target = rules["universe"]["weather_category"]
    return candidate.category == target or target in candidate.series_categories


def is_earnings_call(candidate: Candidate, rules: dict[str, Any]) -> bool:
    prefixes = tuple(rules["universe"]["earnings_call_series_prefixes"])
    return candidate.series_ticker.upper().startswith(prefixes) or candidate.event_ticker.upper().startswith(prefixes)


def passive_no_bid(best_yes_ask: int | None, rules: dict[str, Any]) -> int | None:
    if best_yes_ask is None:
        return None
    return min(9900, ONE_DOLLAR - best_yes_ask + 100)


def book_matches(strategy_id: str, candidate: Candidate, quote: BookQuote, now_ts: float, rules: dict[str, Any]) -> bool:
    if is_excluded(candidate, rules):
        return False
    if not within_close_window(strategy_id, candidate, now_ts, rules):
        return False
    return price_matches(strategy_id, candidate, quote.best_yes_bid, quote.best_yes_ask, rules)


def build_signal(
    strategy_id: str,
    candidate: Candidate,
    quote: BookQuote,
    timestamp: str,
    rules: dict[str, Any],
    rules_hash: str,
    source: str,
) -> dict[str, Any]:
    spec = rules["strategies"][strategy_id]
    execution = rules["execution"]
    bid = quote.best_yes_bid
    ask = quote.best_yes_ask
    no_ask = None if bid is None else ONE_DOLLAR - bid
    spread = None if bid is None or ask is None else ask - bid
    if strategy_kind(strategy_id, rules) == KIND_PENNY_NO:
        taker_ok = bid is not None and bid >= execution["taker"]["exp1_requires_best_yes_bid_at_least"]
    else:
        taker_ok = bid is not None
    passive = passive_no_bid(ask, rules)
    maker_ok = passive is not None and spread is not None and spread >= execution["maker"]["min_spread"]
    contracts = int(execution["contracts_per_signal"])
    taker_fee = (
        taker_fee_micro(candidate.fee_type, candidate.fee_multiplier, contracts, no_ask)
        if taker_ok and no_ask is not None
        else None
    )
    maker_fee = (
        maker_fee_micro(candidate.fee_type, candidate.fee_multiplier, contracts, passive)
        if maker_ok and passive is not None
        else None
    )
    hours = hours_to_close(candidate.close_time, parse_ts(timestamp) or 0.0)
    return {
        "record_type": SIGNAL,
        "status": "open",
        "timestamp": timestamp,
        "rules_sha256": rules_hash,
        "rules_version": rules["version"],
        "strategy_id": strategy_id,
        "execution_modes": list(spec["execution_modes"]),
        "ticker": candidate.ticker,
        "event_ticker": candidate.event_ticker,
        "series_ticker": candidate.series_ticker,
        "category": candidate.category,
        "close_time": candidate.close_time,
        "hours_to_close": None if hours is None else str(Decimal(str(round(hours, 4)))),
        "best_yes_bid": bid,
        "best_yes_ask": ask,
        "spread": spread,
        "yes_mid": None if bid is None or ask is None else str(Decimal(bid + ask) / Decimal(2)),
        "executable_no_ask": no_ask,
        "no_ask_depth": qty_str(quote.best_yes_bid_size),
        "yes_ask_depth": qty_str(quote.best_yes_ask_size),
        "passive_no_bid_price": passive,
        "taker_eligible": taker_ok,
        "maker_eligible": maker_ok,
        "taker_fee_micro": taker_fee,
        "maker_fee_micro": maker_fee,
        "fee_type": candidate.fee_type,
        "fee_multiplier": str(candidate.fee_multiplier),
        "is_weather": is_weather(candidate, rules),
        "is_earnings_call": is_earnings_call(candidate, rules),
        "source": source,
    }


def read_ledger(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    records = []
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            text = line.strip()
            if text:
                records.append(json.loads(text))
    return records


def append_ledger(path: Path, records: list[dict[str, Any]]) -> None:
    if not records:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for record in records:
            handle.write(canonical_line(record) + "\n")


def ledger_hashes(records: list[dict[str, Any]]) -> set[str]:
    return {str(r.get("rules_sha256")) for r in records}


def logged_keys(records: list[dict[str, Any]]) -> set[tuple[str, str]]:
    return {(r["strategy_id"], r["ticker"]) for r in records if r.get("record_type") == SIGNAL}


def selection_group(strategy_id: str, candidate: Candidate, rules: dict[str, Any] | None) -> str:
    if rules is None:
        return candidate.category
    mode = rules["strategies"].get(strategy_id, {}).get("selection_group", GROUP_CATEGORY)
    if mode == GROUP_EARNINGS_SPLIT:
        return "earnings_call" if is_earnings_call(candidate, rules) else "other_mentions"
    return candidate.category


def select_books(
    candidates_by_strategy: dict[str, list[Candidate]],
    logged: set[tuple[str, str]],
    cap: int,
    order: tuple[str, ...] | None = None,
    rules: dict[str, Any] | None = None,
) -> list[str]:
    strategy_ids = STRATEGY_ORDER if order is None else tuple(order)
    queues: dict[str, list[Candidate]] = {}
    for strategy_id in strategy_ids:
        fresh = [c for c in candidates_by_strategy.get(strategy_id, []) if (strategy_id, c.ticker) not in logged]
        by_group: dict[str, list[Candidate]] = {}
        for c in fresh:
            by_group.setdefault(selection_group(strategy_id, c, rules), []).append(c)
        for group in by_group.values():
            group.sort(key=lambda c: (c.close_time, c.ticker))
        ordered: list[Candidate] = []
        groups = sorted(by_group)
        depth = 0
        while True:
            added = False
            for group in groups:
                members = by_group[group]
                if depth < len(members):
                    ordered.append(members[depth])
                    added = True
            if not added:
                break
            depth += 1
        queues[strategy_id] = ordered
    chosen: list[str] = []
    seen: set[str] = set()
    positions = {s: 0 for s in strategy_ids}
    while len(chosen) < cap:
        progressed = False
        for strategy_id in strategy_ids:
            queue = queues[strategy_id]
            while positions[strategy_id] < len(queue):
                candidate = queue[positions[strategy_id]]
                positions[strategy_id] += 1
                progressed = True
                if candidate.ticker not in seen:
                    seen.add(candidate.ticker)
                    chosen.append(candidate.ticker)
                    break
            if len(chosen) >= cap:
                break
        if not progressed:
            break
    return chosen
