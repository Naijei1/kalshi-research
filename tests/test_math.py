import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from math_ops import (
    is_quoted,
    is_range_partition,
    is_sports,
    maker_fee_micro,
    median,
    midpoint,
    spread,
    taker_fee_micro,
)
from models import Event, Market, OrderBook, SeriesInfo
from scanner import bracket_check, MarketView


def make_market(ticker, strike_type="", floor=None, cap=None, status="active"):
    return Market(
        ticker=ticker,
        event_ticker="EVT",
        title=ticker,
        yes_sub_title=ticker,
        status=status,
        strike_type=strike_type,
        floor_strike=None if floor is None else Decimal(str(floor)),
        cap_strike=None if cap is None else Decimal(str(cap)),
        yes_bid=None,
        yes_ask=None,
        volume_24h=Decimal(0),
        open_interest=Decimal(0),
        price_level_structure="linear_cent",
    )


def make_event(ticker, series, category, markets=(), mutually_exclusive=False):
    return Event(
        event_ticker=ticker,
        series_ticker=series,
        category=category,
        title=ticker,
        mutually_exclusive=mutually_exclusive,
        collateral_return_type="MECNET" if mutually_exclusive else "",
        markets=tuple(markets),
    )


class FeeTests(unittest.TestCase):
    def test_taker_100_contracts_at_50_cents(self):
        self.assertEqual(taker_fee_micro("quadratic", Decimal(1), 100, 5000), 1750000)

    def test_taker_100_contracts_at_10_cents(self):
        self.assertEqual(taker_fee_micro("quadratic", Decimal(1), 100, 1000), 630000)

    def test_taker_one_contract_rounds_up_to_centicent(self):
        self.assertEqual(taker_fee_micro("quadratic", Decimal(1), 1, 5000), 17500)
        self.assertEqual(taker_fee_micro("quadratic", Decimal(1), 1, 100), 700)
        self.assertEqual(taker_fee_micro("quadratic", Decimal(1), 1, 3000), 14700)

    def test_fee_symmetry_and_extremes(self):
        self.assertEqual(
            taker_fee_micro("quadratic", Decimal(1), 7, 3000),
            taker_fee_micro("quadratic", Decimal(1), 7, 7000),
        )
        self.assertEqual(taker_fee_micro("quadratic", Decimal(1), 10, 0), 0)
        self.assertEqual(taker_fee_micro("quadratic", Decimal(1), 10, 10000), 0)

    def test_multiplier(self):
        self.assertEqual(taker_fee_micro("quadratic", Decimal(0), 100, 5000), 0)
        self.assertEqual(taker_fee_micro("quadratic", Decimal("0.5"), 100, 5000), 875000)

    def test_deci_cent_price(self):
        self.assertEqual(taker_fee_micro("quadratic", Decimal(1), 100, 15), 10500)

    def test_maker_fees(self):
        self.assertEqual(maker_fee_micro("quadratic", Decimal(1), 100, 5000), 0)
        self.assertEqual(maker_fee_micro("quadratic_with_maker_fees", Decimal(1), 100, 5000), 437500)
        self.assertEqual(maker_fee_micro("quadratic_with_combo_maker_fees", Decimal(1), 100, 5000), 875000)

    def test_invalid_inputs(self):
        with self.assertRaises(ValueError):
            taker_fee_micro("quadratic", Decimal(1), -1, 5000)
        with self.assertRaises(ValueError):
            taker_fee_micro("quadratic", Decimal(1), 1, 10001)


class SpreadTests(unittest.TestCase):
    def test_spread_and_midpoint(self):
        self.assertEqual(spread(3200, 3300), 100)
        self.assertEqual(spread(15, 20), 5)
        self.assertIsNone(spread(None, 3300))
        self.assertEqual(midpoint(3200, 3300), Decimal(3250))
        self.assertEqual(midpoint(10, 25), Decimal("17.5"))

    def test_is_quoted(self):
        self.assertTrue(is_quoted(3200, 3300))
        self.assertFalse(is_quoted(0, 3300))
        self.assertFalse(is_quoted(3200, 10000))
        self.assertFalse(is_quoted(3300, 3300))
        self.assertFalse(is_quoted(None, 3300))

    def test_median(self):
        self.assertEqual(median([300, 100, 200]), Decimal(200))
        self.assertEqual(median([100, 200, 300, 400]), Decimal(250))
        self.assertIsNone(median([]))

    def test_orderbook_best_quotes(self):
        raw = {
            "orderbook_fp": {
                "yes_dollars": [["0.0100", "5.00"], ["0.3200", "4818.01"], ["0.2000", "1.00"]],
                "no_dollars": [["0.1000", "2.00"], ["0.6700", "6300.18"]],
            }
        }
        book = OrderBook.from_api("T", raw)
        self.assertEqual(book.best_yes_bid().price, 3200)
        self.assertEqual(book.best_yes_ask(), 3300)
        self.assertEqual(book.best_yes_ask_size(), Decimal("6300.18"))
        self.assertEqual(spread(book.best_yes_bid().price, book.best_yes_ask()), 100)

    def test_empty_orderbook(self):
        book = OrderBook.from_api("T", {"orderbook_fp": {"yes_dollars": None, "no_dollars": []}})
        self.assertIsNone(book.best_yes_bid())
        self.assertIsNone(book.best_yes_ask())


class SportsFilterTests(unittest.TestCase):
    def test_event_category_sports(self):
        self.assertTrue(is_sports(make_event("KXNFLGAME-1", "KXNFLGAME", "Sports"), None))

    def test_series_category_sports(self):
        series = SeriesInfo("KXDONATEMRBEAST", "Sports", ("Sports",), "quadratic", Decimal(1))
        self.assertTrue(is_sports(make_event("KXDONATEMRBEAST-27JAN", "KXDONATEMRBEAST", "Social"), series))

    def test_substring_lookalikes_kept(self):
        for ticker, series, category in [
            ("KXNFLXREV-26Q4", "KXNFLXREV", "Financials"),
            ("KXHIGHINFLATION-26DEC", "KXHIGHINFLATION", "Economics"),
            ("KXLOWTATL-26DEC24", "KXLOWTATL", "Climate and Weather"),
        ]:
            info = SeriesInfo(series, category, (category,), "quadratic", Decimal(1))
            self.assertFalse(is_sports(make_event(ticker, series, category), info))

    def test_multivariate(self):
        self.assertTrue(is_sports(make_event("KXMVECROSSCATEGORY-1", "KXMVECROSSCATEGORY", "Exotics"), None))

    def test_non_sports_kept(self):
        for ticker, series, category in [
            ("KXFEDDECISION-27JAN", "KXFEDDECISION", "Economics"),
            ("KXHIGHNY-26DEC24", "KXHIGHNY", "Climate and Weather"),
            ("KXPRESNOMD-28", "KXPRESNOMD", "Elections"),
            ("KXBTC-26DEC2417", "KXBTC", "Crypto"),
        ]:
            info = SeriesInfo(series, category, (category,), "quadratic", Decimal(1))
            self.assertFalse(is_sports(make_event(ticker, series, category), info))


class BracketTests(unittest.TestCase):
    def build(self, legs, fees_type="quadratic", multiplier="1"):
        markets = tuple(make_market(t, st, fl, cp) for t, st, fl, cp, _, _ in legs)
        event = make_event("EVT", "SER", "Economics", markets, True)
        from models import FeeSchedule

        fees = FeeSchedule(fees_type, Decimal(multiplier))
        views = {}
        for t, _, _, _, bid, ask in legs:
            raw = {
                "orderbook_fp": {
                    "yes_dollars": [] if bid is None else [[bid, "10.00"]],
                    "no_dollars": [] if ask is None else [[str(Decimal(1) - Decimal(ask)), "10.00"]],
                }
            }
            m = [x for x in markets if x.ticker == t][0]
            views[t] = MarketView(m, event, "Economics", fees, OrderBook.from_api(t, raw))
        return event, views, fees

    def test_range_partition_detection(self):
        legs = [
            make_market("A", "less", None, 62),
            make_market("B", "between", 62, 63),
            make_market("C", "between", 64, 65),
            make_market("D", "greater", 65, None),
        ]
        self.assertTrue(is_range_partition(legs))
        self.assertFalse(is_range_partition(legs[1:]))
        self.assertFalse(is_range_partition([make_market("X", "custom"), make_market("Y", "custom")]))
        overlap = legs[:2] + [make_market("E", "between", 63, 64), legs[3]]
        self.assertFalse(is_range_partition(overlap))

    def test_underround_buy_all(self):
        legs = [
            ("A", "less", None, 1, "0.10", "0.20"),
            ("B", "between", 1, 2, "0.20", "0.30"),
            ("C", "greater", 2, None, "0.30", "0.40"),
        ]
        event, views, fees = self.build(legs)
        row = bracket_check(event, views, fees)
        self.assertEqual(row["sum_yes_asks_cents"], "90.00")
        self.assertEqual(row["sum_yes_bids_cents"], "60.00")
        self.assertTrue(row["exhaustive_range_partition"])
        self.assertEqual(row["buy_all_yes_gross_edge_cents"], "10.00")
        expected_fee = sum(
            Decimal(x) for x in ("1.12", "1.47", "1.68")
        )
        self.assertEqual(Decimal(row["buy_all_yes_net_taker_cents"]), Decimal(10) - expected_fee)
        self.assertEqual(row["buy_all_yes_net_maker_cents"], "10.00")

    def test_overround_sell_all(self):
        legs = [
            ("A", "custom", None, None, "0.40", "0.45"),
            ("B", "custom", None, None, "0.40", "0.45"),
            ("C", "custom", None, None, "0.30", "0.35"),
        ]
        event, views, fees = self.build(legs)
        row = bracket_check(event, views, fees)
        self.assertEqual(row["sum_yes_bids_cents"], "110.00")
        self.assertEqual(row["sum_yes_asks_cents"], "125.00")
        self.assertFalse(row["exhaustive_range_partition"])
        self.assertEqual(row["sell_all_yes_gross_edge_cents"], "10.00")
        no_fees = Decimal("1.68") + Decimal("1.68") + Decimal("1.47")
        self.assertEqual(Decimal(row["sell_all_yes_net_taker_cents"]), Decimal(10) - no_fees)

    def test_missing_ask_and_missing_bid(self):
        legs = [
            ("A", "custom", None, None, "0.40", None),
            ("B", "custom", None, None, None, "0.45"),
        ]
        event, views, fees = self.build(legs)
        row = bracket_check(event, views, fees)
        self.assertIsNone(row["sum_yes_asks_cents"])
        self.assertEqual(row["sum_yes_bids_cents"], "40.00")

    def test_incomplete_books_skipped(self):
        legs = [
            ("A", "custom", None, None, "0.40", "0.45"),
            ("B", "custom", None, None, "0.40", "0.45"),
        ]
        event, views, fees = self.build(legs)
        del views["B"]
        self.assertIsNone(bracket_check(event, views, fees))


if __name__ == "__main__":
    unittest.main()
