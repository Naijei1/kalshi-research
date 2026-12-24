from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

PRICE_SCALE = 10000
ONE_DOLLAR = 10000


def parse_price(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        scaled = Decimal(str(value)) * PRICE_SCALE
    except InvalidOperation:
        return None
    if scaled != scaled.to_integral_value():
        raise ValueError(f"price has sub-unit precision: {value}")
    return int(scaled)


def parse_quantity(value: Any) -> Decimal:
    if value is None or value == "":
        return Decimal(0)
    return Decimal(str(value))


@dataclass(frozen=True)
class SeriesInfo:
    ticker: str
    category: str
    categories: tuple[str, ...]
    fee_type: str
    fee_multiplier: Decimal

    @staticmethod
    def from_api(raw: dict[str, Any]) -> "SeriesInfo":
        return SeriesInfo(
            ticker=str(raw.get("ticker", "")),
            category=str(raw.get("category") or ""),
            categories=tuple(sorted(str(c) for c in (raw.get("categories") or []))),
            fee_type=str(raw.get("fee_type") or "quadratic"),
            fee_multiplier=Decimal(str(raw.get("fee_multiplier", 1))),
        )


@dataclass(frozen=True)
class Market:
    ticker: str
    event_ticker: str
    title: str
    yes_sub_title: str
    status: str
    strike_type: str
    floor_strike: Decimal | None
    cap_strike: Decimal | None
    yes_bid: int | None
    yes_ask: int | None
    volume_24h: Decimal
    open_interest: Decimal
    price_level_structure: str

    @staticmethod
    def from_api(raw: dict[str, Any]) -> "Market":
        floor = raw.get("floor_strike")
        cap = raw.get("cap_strike")
        return Market(
            ticker=str(raw["ticker"]),
            event_ticker=str(raw.get("event_ticker", "")),
            title=str(raw.get("title", "")),
            yes_sub_title=str(raw.get("yes_sub_title") or ""),
            status=str(raw.get("status", "")),
            strike_type=str(raw.get("strike_type") or ""),
            floor_strike=None if floor is None else Decimal(str(floor)),
            cap_strike=None if cap is None else Decimal(str(cap)),
            yes_bid=parse_price(raw.get("yes_bid_dollars")),
            yes_ask=parse_price(raw.get("yes_ask_dollars")),
            volume_24h=parse_quantity(raw.get("volume_24h_fp")),
            open_interest=parse_quantity(raw.get("open_interest_fp")),
            price_level_structure=str(raw.get("price_level_structure") or ""),
        )


@dataclass(frozen=True)
class Event:
    event_ticker: str
    series_ticker: str
    category: str
    title: str
    mutually_exclusive: bool
    collateral_return_type: str
    markets: tuple[Market, ...]

    @staticmethod
    def from_api(raw: dict[str, Any]) -> "Event":
        markets = tuple(
            sorted(
                (Market.from_api(m) for m in raw.get("markets") or []),
                key=lambda m: m.ticker,
            )
        )
        return Event(
            event_ticker=str(raw["event_ticker"]),
            series_ticker=str(raw.get("series_ticker", "")),
            category=str(raw.get("category") or ""),
            title=str(raw.get("title", "")),
            mutually_exclusive=bool(raw.get("mutually_exclusive", False)),
            collateral_return_type=str(raw.get("collateral_return_type") or ""),
            markets=markets,
        )


@dataclass(frozen=True)
class Level:
    price: int
    size: Decimal


@dataclass(frozen=True)
class OrderBook:
    ticker: str
    yes_bids: tuple[Level, ...]
    no_bids: tuple[Level, ...]

    @staticmethod
    def from_api(ticker: str, raw: dict[str, Any]) -> "OrderBook":
        book = raw.get("orderbook_fp") or raw.get("orderbook") or {}
        yes_raw = book.get("yes_dollars") or []
        no_raw = book.get("no_dollars") or []
        yes = tuple(
            sorted(
                (Level(parse_price(p), parse_quantity(s)) for p, s in yes_raw),
                key=lambda lv: lv.price,
            )
        )
        no = tuple(
            sorted(
                (Level(parse_price(p), parse_quantity(s)) for p, s in no_raw),
                key=lambda lv: lv.price,
            )
        )
        return OrderBook(ticker=ticker, yes_bids=yes, no_bids=no)

    def best_yes_bid(self) -> Level | None:
        return self.yes_bids[-1] if self.yes_bids else None

    def best_no_bid(self) -> Level | None:
        return self.no_bids[-1] if self.no_bids else None

    def best_yes_ask(self) -> int | None:
        best_no = self.best_no_bid()
        return None if best_no is None else ONE_DOLLAR - best_no.price

    def best_yes_ask_size(self) -> Decimal | None:
        best_no = self.best_no_bid()
        return None if best_no is None else best_no.size


@dataclass(frozen=True)
class FeeSchedule:
    fee_type: str
    multiplier: Decimal
