import sys
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "experiments"))

from common import FeeModel
from exp1_scale import event_clustered, longshot_trades, no_buy_depth, price_field_inventory
from exp5_mentions_scale import mentions_group, mid_range
from exp6_cross_venue import evaluate_pair, pm_yes_quote, to_units
from exp7_physical_feed_lag import (
    bracket_bounds,
    c_to_f,
    classify_bracket,
    parse_iem_observations,
    parse_metar_observations,
    round_half_up,
)
from exp8_overnight_liquidity import day_type, session_bucket
from fetch_round2 import allocate, select_exp1_markets, select_live_books, select_mentions_markets
from run_round2 import merge_tapes

TAKER = FeeModel.default()


def market(ticker, month, category, series="S"):
    return {
        "ticker": ticker,
        "category": category,
        "series_ticker": series,
        "close_time": f"{month}-15T12:00:00Z",
    }


def row(ticker, price, yes, category="Mentions", series="KXEARNINGSMENTIONX", event=None, close_ts=1797000000):
    return {
        "ticker": ticker,
        "event_ticker": event or ticker,
        "series_ticker": series,
        "category": category,
        "title": ticker,
        "result": "yes" if yes else "no",
        "yes": yes,
        "volume": Decimal(100),
        "close_ts": close_ts,
        "reference_ts": close_ts - 86400,
        "reference_price": price,
        "reference_trade_ts": None,
        "trades": [],
        "fee": TAKER,
    }


class SelectionTests(unittest.TestCase):
    def test_allocate_respects_availability(self):
        quotas = allocate({"a": 1, "b": 10, "c": 10}, 9, ["a", "b", "c"])
        self.assertEqual(sum(quotas.values()), 9)
        self.assertLessEqual(quotas["a"], 1)

    def test_exp1_selection_is_deterministic_and_excludes(self):
        markets = []
        for month in ("2026-10", "2026-11", "2026-12"):
            for category in ("Crypto", "Politics", "Entertainment"):
                for i in range(30):
                    markets.append(market(f"{category[:3]}-{month}-{i:02d}", month, category))
        first = select_exp1_markets(markets, set(), target=60)
        second = select_exp1_markets(list(reversed(markets)), set(), target=60)
        self.assertEqual([m["ticker"] for m in first], [m["ticker"] for m in second])
        self.assertEqual(len(first), 60)
        excluded = {m["ticker"] for m in first[:5]}
        third = select_exp1_markets(markets, excluded, target=60)
        self.assertFalse(excluded & {m["ticker"] for m in third})

    def test_mentions_selection_only_mentions(self):
        markets = [market(f"M-{i:03d}", "2026-12" if i % 2 else "2026-11", "Mentions") for i in range(50)]
        markets += [market(f"P-{i:03d}", "2026-12", "Politics") for i in range(50)]
        chosen = select_mentions_markets(markets, set(), target=20)
        self.assertEqual(len(chosen), 20)
        self.assertTrue(all(m["category"] == "Mentions" for m in chosen))
        months = {m["close_time"][:7] for m in chosen}
        self.assertEqual(months, {"2026-11", "2026-12"})

    def test_live_book_selection_balances_bid_presence(self):
        candidates = []
        for i in range(10):
            candidates.append({"ticker": f"W{i}", "category": "Crypto", "yes_bid": 0 if i < 5 else 200, "yes_ask": 500})
        chosen = select_live_books(candidates, target=4)
        self.assertEqual(len(chosen), 4)
        with_bid = [t for t in chosen if int(t[1:]) >= 5]
        self.assertEqual(len(with_bid), 2)


class Exp1ScaleTests(unittest.TestCase):
    def test_longshot_filter_and_month(self):
        rows = [row("A", 500, 0), row("B", 1500, 0), row("C", 300, 1), row("D", None, 0)]
        trades = longshot_trades(rows, maker=False)
        self.assertEqual([t["ticker"] for t in trades], ["A", "C"])
        self.assertEqual(trades[0]["month"], "2026-12")
        self.assertGreater(trades[0]["net"], 0)
        self.assertLess(trades[1]["net"], -9000)

    def test_event_clustered_counts_losing_events(self):
        trades = [
            {"event_ticker": "E1", "net": 100, "yes": 0},
            {"event_ticker": "E1", "net": 300, "yes": 0},
            {"event_ticker": "E2", "net": -9600, "yes": 1},
        ]
        out = event_clustered(trades)
        self.assertEqual(out["events"], 2)
        self.assertEqual(out["events_with_a_longshot_yes"], 1)
        self.assertEqual(out["event_weighted_net_ev_cents"], "-47.00")

    def test_price_field_inventory_flags_settled_prices(self):
        settled = {
            "markets": [
                {"ticker": "A", "result": "yes", "last_price": 9900, "previous_price": 9800},
                {"ticker": "B", "result": "no", "last_price": 100, "previous_price": 5000},
            ]
        }
        inv = price_field_inventory(settled)
        self.assertEqual(inv["price_fields"], ["last_price", "previous_price"])
        self.assertEqual(inv["last_price"]["consistent_with_final_outcome"], 2)
        self.assertFalse(inv["usable_as_pre_settlement_entry_price"])

    def test_no_buy_depth_from_yes_bids(self):
        book = {"orderbook_fp": {"yes_dollars": [["0.0100", "5"], ["0.0300", "12"]], "no_dollars": [["0.9500", "7"]]}}
        depth = no_buy_depth(book)
        self.assertTrue(depth["fillable"])
        self.assertEqual(depth["no_ask_cents"], "97.00")
        self.assertEqual(depth["contracts_at_best"], "12")
        self.assertEqual(depth["best_no_bid_cents"], "95.00")
        empty = no_buy_depth({"orderbook_fp": {"yes_dollars": [], "no_dollars": [["0.9900", "1"]]}})
        self.assertFalse(empty["fillable"])


class Exp5ScaleTests(unittest.TestCase):
    def test_mentions_group(self):
        self.assertEqual(mentions_group("KXEARNINGSMENTIONAMZN"), "earnings_call_mentions")
        self.assertEqual(mentions_group("KXFEDMENTION"), "political_speech_other_mentions")

    def test_mid_range_bounds_inclusive(self):
        rows = [row("A", 1900, 0), row("B", 2000, 0), row("C", 8000, 1), row("D", 8100, 1)]
        self.assertEqual([r["ticker"] for r in mid_range(rows)], ["B", "C"])


class Exp6Tests(unittest.TestCase):
    def test_to_units(self):
        self.assertEqual(to_units(0.115), 1150)
        self.assertEqual(to_units("0.0045"), 45)
        self.assertIsNone(to_units(None))

    def test_pm_yes_quote_requires_yes_first(self):
        self.assertEqual(pm_yes_quote({"outcomes": '["Yes", "No"]', "bestBid": 0.11, "bestAsk": 0.12}), (1100, 1200))
        self.assertEqual(pm_yes_quote({"outcomes": '["No", "Yes"]', "bestBid": 0.11, "bestAsk": 0.12}), (None, None))

    def test_dislocation_detected_only_on_same_basis(self):
        events = [{"title": "E", "markets": [{"groupItemTitle": "X", "outcomes": '["Yes", "No"]', "bestBid": 0.40, "bestAsk": 0.42, "closed": False}]}]
        external = {"cross_venue_kalshi": {"EV": [{"ticker": "K-X", "yes_bid": 3000, "yes_ask": 3200, "status": "active"}]}}
        spec = {"pair": "p", "topic": "T", "pm_event": "E", "pm_group": "X", "kalshi": "K-X", "basis": "same"}
        out = evaluate_pair(spec, events, external)
        self.assertTrue(out["matched"])
        self.assertEqual(out["oracle_signal"], "buy_yes_on_kalshi")
        self.assertTrue(out["dislocation_3c_plus"])
        other = dict(spec, basis="timing_and_source_differ")
        self.assertFalse(evaluate_pair(other, events, external)["dislocation_3c_plus"])

    def test_no_signal_when_oracle_inside_spread(self):
        events = [{"title": "E", "markets": [{"groupItemTitle": "X", "outcomes": '["Yes", "No"]', "bestBid": 0.30, "bestAsk": 0.31, "closed": False}]}]
        external = {"cross_venue_kalshi": {"EV": [{"ticker": "K-X", "yes_bid": 3000, "yes_ask": 3200, "status": "active"}]}}
        spec = {"pair": "p", "topic": "T", "pm_event": "E", "pm_group": "X", "kalshi": "K-X", "basis": "same"}
        out = evaluate_pair(spec, events, external)
        self.assertIsNone(out["oracle_signal"])
        self.assertFalse(out["dislocation_3c_plus"])


class Exp7Tests(unittest.TestCase):
    def test_conversion_and_rounding(self):
        self.assertEqual(c_to_f(Decimal("18.3")).quantize(Decimal("0.01")), Decimal("64.94"))
        self.assertEqual(round_half_up(Decimal("64.5")), 65)
        self.assertEqual(round_half_up(Decimal("64.94")), 65)

    def test_bracket_bounds(self):
        self.assertEqual(bracket_bounds({"strike_type": "less", "cap_strike": "54"}), (None, 53))
        self.assertEqual(bracket_bounds({"strike_type": "greater", "floor_strike": "61"}), (62, None))
        self.assertEqual(bracket_bounds({"strike_type": "between", "floor_strike": "54", "cap_strike": "55"}), (54, 55))

    def test_classify_bracket(self):
        self.assertEqual(classify_bracket(None, 53, 55, 55), "dead_observed_high_above_bracket")
        self.assertEqual(classify_bracket(62, None, 62, 62), "locked_yes_observed_high_reached_bracket")
        self.assertEqual(classify_bracket(None, 53, 53, 55), "dead_if_rounding_high_side")
        self.assertEqual(classify_bracket(54, 55, 55, 55), "near_top_of_bracket")
        self.assertEqual(classify_bracket(56, 57, 55, 55), "one_degree_above_observed")

    def test_metar_uses_precise_and_six_hour_groups(self):
        rows = [
            {"icaoId": "KAUS", "obsTime": 1798134780, "rawOb": "METAR KAUS 241753Z VRB03KT 10SM FEW080 FEW100 08/M10 A3032 RMK AO2 SLP272 T00781100 10078 21011 58002"},
            {"icaoId": "KAUS", "obsTime": 1798156380, "rawOb": "METAR KAUS 242353Z 00000KT 10SM CLR 07/M05 A3024 RMK AO2 SLP247 T00671050 10128 20067 53000"},
            {"icaoId": "KNYC", "obsTime": 1798156380, "rawOb": "METAR KNYC 242351Z 17/17 A2965 RMK T01670167 10183 20161"},
        ]
        out = parse_metar_observations(rows, "KAUS", -6)
        self.assertEqual(out["max_c"], Decimal("12.8"))
        self.assertEqual(out["max_source"], "metar_6h_max_group")

    def test_iem_filters_local_standard_day(self):
        text = "station,valid,tmpf\nNYC,2026-12-24 04:00,70.00\nNYC,2026-12-24 20:00,64.00\nNYC,2026-12-25 06:00,50.00\n"
        out = parse_iem_observations(text, "NYC", -5)
        self.assertEqual(out["observations"], 1)
        self.assertEqual(out["max_f"], Decimal("64.00"))


class Exp8Tests(unittest.TestCase):
    def test_session_buckets_eastern(self):
        friday_0940_et = 1797000000
        self.assertEqual(session_bucket(friday_0940_et), "regular_hours_weekday")
        self.assertEqual(session_bucket(friday_0940_et + 8 * 3600), "shoulder_weekday")
        self.assertEqual(session_bucket(friday_0940_et + 13 * 3600), "overnight_weekday")
        self.assertEqual(session_bucket(friday_0940_et - 4 * 3600), "overnight_weekday")
        self.assertEqual(day_type(friday_0940_et + 86400), "weekend")
        self.assertEqual(session_bucket(friday_0940_et + 86400), "weekend")


class MergeTests(unittest.TestCase):
    def test_merge_keeps_base_tape_on_overlap(self):
        base = {"tapes": {"A": [[1, 100, "1", "yes", False]]}}
        extra = {"tapes": {"A": [[2, 200, "1", "yes", False]], "B": []}}
        merged = merge_tapes(base, extra)
        self.assertEqual(merged["tapes"]["A"][0][1], 100)
        self.assertIn("B", merged["tapes"])


if __name__ == "__main__":
    unittest.main()
