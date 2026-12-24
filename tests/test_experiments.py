import sys
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "experiments"))

from common import FeeModel, fee_units, parse_ts, ratio_str, units_to_cents_str
from dataset import build_dataset, clean_trades, reference_ts
from exp1_longshot import bucket_for, calibration, favorite_yes_trades, longshot_no_trades
from exp2_ladders import Quote, evaluate_pair, parse_before_deadline, scan_ordered_ladder
from exp3_expiry_decay import drift_between, price_at_horizon
from exp4_tape_shock import detect_shocks, evaluate_horizon, exit_pnl, price_after_trades
from exp5_mentions_bias import category_row
from fetch_phase2 import evenly_spaced, select_tape_markets
from math_ops import taker_fee_micro
from strategies import buy_no_pnl, buy_yes_pnl, longest_loss_streak, summarize_trades

FREE = FeeModel(fee_type="quadratic", multiplier=Decimal(0))
TAKER = FeeModel.default()


def row(ticker, price, yes, close_ts=1000, category="Mentions", trades=None, fee=TAKER, event=None):
    return {
        "ticker": ticker,
        "event_ticker": event or ticker,
        "series_ticker": "S",
        "category": category,
        "title": ticker,
        "result": "yes" if yes else "no",
        "yes": yes,
        "volume": Decimal(100),
        "close_ts": close_ts,
        "reference_ts": close_ts - 86400,
        "reference_price": price,
        "reference_trade_ts": None,
        "trades": trades or [],
        "fee": fee,
    }


class CommonTests(unittest.TestCase):
    def test_parse_ts_handles_fraction_lengths(self):
        a = parse_ts("2026-12-24T23:00:00Z")
        b = parse_ts("2026-12-24T23:00:00.5Z")
        c = parse_ts("2026-12-24T23:00:00.123456789Z")
        self.assertEqual(b, a)
        self.assertEqual(c, a)
        self.assertEqual(parse_ts("1970-01-01T00:00:01Z"), 1)

    def test_fee_units_round_up(self):
        self.assertEqual(fee_units(0), 0)
        self.assertEqual(fee_units(1), 1)
        self.assertEqual(fee_units(100), 1)
        self.assertEqual(fee_units(101), 2)

    def test_taker_fee_matches_phase1(self):
        micro = taker_fee_micro("quadratic", Decimal(1), 1, 5000)
        self.assertEqual(TAKER.taker_units(5000), fee_units(micro))
        self.assertEqual(micro, 17500)

    def test_formatting(self):
        self.assertEqual(units_to_cents_str(1234), "12.34")
        self.assertEqual(ratio_str(1, 3), "0.3333")
        self.assertIsNone(ratio_str(1, 0))


class StrategyTests(unittest.TestCase):
    def test_buy_no_payoff(self):
        gross, net = buy_no_pnl(500, 0, FREE, maker=False)
        self.assertEqual(gross, 500)
        self.assertEqual(net, 500)
        gross, net = buy_no_pnl(500, 1, FREE, maker=False)
        self.assertEqual(gross, -9500)

    def test_buy_yes_payoff_with_fee(self):
        gross, net = buy_yes_pnl(9500, 1, TAKER, maker=False)
        self.assertEqual(gross, 500)
        self.assertEqual(net, 500 - TAKER.taker_units(9500))
        self.assertLess(net, gross)

    def test_maker_fee_zero_on_quadratic(self):
        _, maker_net = buy_no_pnl(500, 0, TAKER, maker=True)
        _, taker_net = buy_no_pnl(500, 0, TAKER, maker=False)
        self.assertEqual(maker_net, 500)
        self.assertLess(taker_net, maker_net)

    def test_loss_streak_orders_by_close(self):
        trades = [
            {"ticker": "C", "close_ts": 3, "gross": -1, "net": -1},
            {"ticker": "A", "close_ts": 1, "gross": -1, "net": -1},
            {"ticker": "B", "close_ts": 2, "gross": 5, "net": 5},
            {"ticker": "D", "close_ts": 4, "gross": -1, "net": -1},
        ]
        self.assertEqual(longest_loss_streak(trades), 2)
        summary = summarize_trades(trades)
        self.assertEqual(summary["trades"], 4)
        self.assertEqual(summary["wins"], 1)


class DatasetTests(unittest.TestCase):
    def test_reference_rule(self):
        long_market = {"open_time": "2026-12-01T00:00:00Z", "close_time": "2026-12-20T00:00:00Z"}
        close = parse_ts("2026-12-20T00:00:00Z")
        self.assertEqual(reference_ts(long_market), close - 86400)
        short_market = {"open_time": "2026-12-19T00:00:00Z", "close_time": "2026-12-20T00:00:00Z"}
        self.assertEqual(reference_ts(short_market), close - 43200)
        hourly = {"open_time": "2026-12-19T23:00:00Z", "close_time": "2026-12-20T00:00:00Z"}
        self.assertEqual(reference_ts(hourly), close - 3600)

    def test_clean_trades_drops_blocks_and_bounds(self):
        rows = [[3, 5000, "1", "yes", False], [1, 0, "1", "yes", False], [2, 4000, "1", "no", True], [0, 10000, "1", "yes", False]]
        self.assertEqual(clean_trades(rows), [[3, 5000, "1", "yes", False]])

    def test_build_dataset_reference_price(self):
        close = parse_ts("2026-12-20T00:00:00Z")
        settled = {
            "markets": [
                {
                    "ticker": "M1",
                    "event_ticker": "E1",
                    "series_ticker": "S",
                    "category": "Mentions",
                    "title": "t",
                    "result": "no",
                    "volume": "50",
                    "open_time": "2026-12-01T00:00:00Z",
                    "close_time": "2026-12-20T00:00:00Z",
                }
            ]
        }
        tapes = {"tapes": {"M1": [[close - 90000, 700, "1", "yes", False], [close - 80000, 900, "1", "yes", False], [close - 10, 100, "1", "yes", False]]}}
        data = build_dataset(settled, tapes, {})
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["reference_price"], 700)
        self.assertEqual(data[0]["yes"], 0)


class Exp1Tests(unittest.TestCase):
    def test_buckets(self):
        self.assertEqual(bucket_for(100), "1-5c")
        self.assertEqual(bucket_for(499), "1-5c")
        self.assertEqual(bucket_for(500), "5-10c")
        self.assertEqual(bucket_for(9900), "95-99c")
        self.assertIsNone(bucket_for(50))
        self.assertIsNone(bucket_for(9950))

    def test_longshot_selection(self):
        rows = [row("A", 300, 0), row("B", 900, 1), row("C", 5000, 1), row("D", 9500, 1), row("E", 9900, 0)]
        no_trades = longshot_no_trades(rows, maker=False)
        self.assertEqual([t["ticker"] for t in no_trades], ["A", "B"])
        self.assertEqual(no_trades[0]["gross"], 300)
        self.assertEqual(no_trades[1]["gross"], -9100)
        fav = favorite_yes_trades(rows, maker=False)
        self.assertEqual([t["ticker"] for t in fav], ["D", "E"])

    def test_calibration_counts(self):
        rows = [row("A", 300, 0), row("B", 400, 1), row("C", 9600, 1)]
        table = {c["bucket"]: c for c in calibration(rows)}
        self.assertEqual(table["1-5c"]["markets"], 2)
        self.assertEqual(table["1-5c"]["yes_settled"], 1)
        self.assertEqual(table["1-5c"]["realized_yes_rate"], "0.5000")
        self.assertEqual(table["95-99c"]["markets"], 1)


class Exp2Tests(unittest.TestCase):
    def test_parse_before_deadline(self):
        self.assertEqual(parse_before_deadline("Before 2027"), 20270101)
        self.assertEqual(parse_before_deadline("Before Jan 1, 2027"), 20270101)
        self.assertEqual(parse_before_deadline("Before Mar 15, 2027"), 20270315)
        self.assertEqual(parse_before_deadline("By Jul 1, 2030"), 20300701)
        self.assertIsNone(parse_before_deadline("Above 30%"))
        self.assertIsNone(parse_before_deadline("In 2028"))

    def test_executable_cross_profit(self):
        strict = Quote("S", "above 30", 4000, 4500, "market", TAKER)
        loose = Quote("L", "above 20", 3000, 3500, "market", TAKER)
        result = evaluate_pair("E", "threshold_above", "E", "X", strict, loose, "30", "20")
        self.assertTrue(result["executable_cross"])
        self.assertEqual(result["_gross"], 500)
        expected_fees = TAKER.taker_units(4000) + TAKER.taker_units(3500)
        self.assertEqual(result["_net"], 500 - expected_fees)

    def test_mid_inversion_not_executable(self):
        strict = Quote("S", "s", 3000, 5000, "market", TAKER)
        loose = Quote("L", "l", 3200, 4000, "market", TAKER)
        result = evaluate_pair("E", "threshold_above", "E", "X", strict, loose, "2", "1")
        self.assertFalse(result["executable_cross"])
        self.assertTrue(result["mid_inversion"])

    def test_monotone_ladder_has_no_violation(self):
        ordered = [
            (1, Quote("A", "a", 6000, 6200, "market", TAKER), "1"),
            (2, Quote("B", "b", 4000, 4200, "market", TAKER), "2"),
            (3, Quote("C", "c", 2000, 2200, "market", TAKER), "3"),
        ]
        stats = {"pairs_checked": 0}
        self.assertEqual(scan_ordered_ladder("E", "k", "E", "c", ordered, stats), [])
        self.assertEqual(stats["pairs_checked"], 3)

    def test_one_sided_quotes_skipped(self):
        strict = Quote("S", "s", 4000, 10000, "market", TAKER)
        loose = Quote("L", "l", 3000, 3500, "market", TAKER)
        self.assertIsNone(evaluate_pair("E", "k", "E", "c", strict, loose, "2", "1"))


class Exp3Tests(unittest.TestCase):
    def test_price_at_horizon(self):
        close = 1000000
        trades = [[close - 100000, 2000, "1", "yes", False], [close - 7000, 3000, "1", "yes", False], [close - 100, 9000, "1", "yes", False]]
        r = row("A", None, 1, close_ts=close, trades=trades)
        self.assertEqual(price_at_horizon(r, 7200), 2000)
        self.assertEqual(price_at_horizon(r, 3600), 3000)
        self.assertIsNone(price_at_horizon(r, 200000))

    def test_drift_toward_outcome(self):
        close = 1000000
        trades = [[close - 80 * 3600, 4000, "1", "yes", False], [close - 7200, 8000, "1", "yes", False]]
        r = row("A", None, 1, close_ts=close, trades=trades)
        drift = drift_between([r], 72 * 3600, 3600)
        self.assertEqual(drift["moved_toward_outcome"], 1)
        self.assertEqual(drift["mean_move_toward_outcome_cents"], "40.00")


class Exp4Tests(unittest.TestCase):
    def test_detect_shock(self):
        trades = [[0, 3000, "1", "yes", False], [10, 3100, "1", "yes", False], [20, 4000, "1", "yes", False], [30, 4100, "1", "yes", False]]
        shocks = detect_shocks(trades)
        self.assertEqual(len(shocks), 1)
        self.assertEqual(shocks[0]["index"], 2)
        self.assertEqual(shocks[0]["move"], 1000)

    def test_small_moves_ignored(self):
        trades = [[0, 3000, "1", "yes", False], [10, 3500, "1", "yes", False], [20, 3700, "1", "yes", False]]
        self.assertEqual(detect_shocks(trades), [])

    def test_exit_pnl_directions(self):
        gross, net = exit_pnl(1, 4000, 4500, FREE)
        self.assertEqual((gross, net), (500, 500))
        gross, net = exit_pnl(-1, 4000, 3500, FREE)
        self.assertEqual((gross, net), (500, 500))
        gross, net = exit_pnl(-1, 4000, 3500, TAKER)
        self.assertEqual(net, 500 - TAKER.taker_units(6000) - TAKER.taker_units(6500))

    def test_horizon_classification(self):
        trades = [[0, 3000, "1", "yes", False], [5, 4000, "1", "yes", False]] + [[10 + i, 3600, "1", "yes", False] for i in range(6)]
        self.assertEqual(price_after_trades(trades, 1, 5), 3600)
        shock = {"ticker": "A", "ts": 5, "price": 4000, "move": 1000, "fee": FREE, "after": {"5_trades": 3600}}
        result = evaluate_horizon([shock], "5_trades")
        self.assertEqual(result["reverted"], 1)
        self.assertEqual(result["fade_taker"]["net_ev_cents"], "4.00")
        self.assertEqual(result["follow_taker"]["net_ev_cents"], "-4.00")


class Exp5Tests(unittest.TestCase):
    def test_category_bias(self):
        rows = [row("A", 6000, 0), row("B", 4000, 0), row("C", 5000, 1)]
        result = category_row("Mentions", rows)
        self.assertEqual(result["markets"], 3)
        self.assertEqual(result["realized_yes_rate"], "0.3333")
        self.assertEqual(result["mean_implied_yes_cents"], "50.00")
        self.assertEqual(result["implied_minus_realized_cents"], "16.67")
        self.assertEqual(result["short_yes_buy_no_taker"]["wins"], 2)


class SelectionTests(unittest.TestCase):
    def test_evenly_spaced(self):
        self.assertEqual(evenly_spaced(list(range(10)), 3), [0, 3, 6])
        self.assertEqual(evenly_spaced([1, 2], 5), [1, 2])

    def test_selection_is_deterministic_and_sorted(self):
        markets = [{"ticker": f"T{i:03d}", "category": "Politics"} for i in range(1000)]
        a = select_tape_markets(markets)
        b = select_tape_markets(list(reversed(markets)))
        self.assertEqual(a, b)
        self.assertEqual(len(a), 450)
        self.assertEqual([m["ticker"] for m in a], sorted(m["ticker"] for m in a))


if __name__ == "__main__":
    unittest.main()
