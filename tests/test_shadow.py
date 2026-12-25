import hashlib
import json
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "shadow"))

import recorder
from core import (
    EXP1,
    EXP5,
    RULES_PATH,
    SeriesIndex,
    book_matches,
    book_quote,
    build_signal,
    candidate_from_market,
    is_earnings_call,
    is_excluded,
    is_weather,
    listing_matches,
    load_rules,
    logged_keys,
    parse_ts,
    passive_no_bid,
    read_ledger,
    rules_sha256,
    select_books,
)
from math_ops import maker_fee_micro, taker_fee_micro
from models import OrderBook
from scorer import build_report, buy_no_gross, fold_ledger, maker_fill_from_trades, settlement_record

RULES = load_rules()
HASH = rules_sha256()
NOW = "2026-12-25T06:00:00Z"
NOW_TS = parse_ts(NOW)
SERIES = [
    {"ticker": "KXHIGHNY", "category": "Climate and Weather", "fee_type": "quadratic", "fee_multiplier": 1},
    {"ticker": "KXBTC", "category": "Crypto", "fee_type": "quadratic", "fee_multiplier": 1},
    {"ticker": "KXEARNINGSMENTIONNFLX", "category": "Mentions", "fee_type": "quadratic", "fee_multiplier": 1},
    {"ticker": "KXMENTIONEARNAIR", "category": "Mentions", "fee_type": "quadratic", "fee_multiplier": 1},
    {"ticker": "KXSECPRESSMENTION", "category": "Mentions", "fee_type": "quadratic_with_maker_fees", "fee_multiplier": 1},
    {"ticker": "KXNFLGAME", "category": "Sports", "fee_type": "quadratic", "fee_multiplier": 1},
    {"ticker": "KXNEWSPORT", "category": "Entertainment", "categories": ["Sports"], "fee_type": "quadratic", "fee_multiplier": 1},
]
INDEX = SeriesIndex.from_api(SERIES)


def dollars(units):
    return None if units is None else str((Decimal(units) / Decimal(10000)).quantize(Decimal("0.0001")))


def market(ticker, event, close_time, yes_bid, yes_ask, status="active"):
    return {
        "ticker": ticker,
        "event_ticker": event,
        "status": status,
        "close_time": close_time,
        "yes_bid_dollars": dollars(yes_bid),
        "yes_ask_dollars": dollars(yes_ask),
        "market_type": "binary",
    }


def candidate(ticker, event, close_time, yes_bid, yes_ask, status="active"):
    return candidate_from_market(market(ticker, event, close_time, yes_bid, yes_ask, status), INDEX)


def book(yes_bids, no_bids):
    return {
        "orderbook_fp": {
            "yes_dollars": [[dollars(p), s] for p, s in yes_bids],
            "no_dollars": [[dollars(p), s] for p, s in no_bids],
        }
    }


def quote(ticker, yes_bids, no_bids):
    return book_quote(OrderBook.from_api(ticker, book(yes_bids, no_bids)))


def signal(strategy, cand, q, ts=NOW):
    return build_signal(strategy, cand, q, ts, RULES, HASH, "test")


class RulesTests(unittest.TestCase):
    def test_rules_hash_matches_file_bytes(self):
        self.assertEqual(HASH, hashlib.sha256(RULES_PATH.read_bytes()).hexdigest())
        self.assertEqual(RULES["version"], "1.0.0")
        self.assertEqual(set(RULES["strategies"]), {EXP1, EXP5})

    def test_rules_hash_changes_when_rules_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rules.json"
            path.write_bytes(RULES_PATH.read_bytes() + b" ")
            self.assertNotEqual(rules_sha256(path), HASH)

    def test_frozen_thresholds(self):
        e1 = RULES["strategies"][EXP1]
        e5 = RULES["strategies"][EXP5]
        self.assertEqual((e1["close_hours_min"], e1["close_hours_max"]), (6, 72))
        self.assertEqual((e1["yes_ask_min"], e1["yes_ask_max"]), (100, 1000))
        self.assertEqual((e5["close_hours_min"], e5["close_hours_max"]), (1, 168))
        self.assertEqual((e5["yes_mid_min"], e5["yes_mid_max"]), (2000, 8000))
        self.assertEqual(RULES["execution"]["maker"]["min_spread"], 200)


class SeriesTests(unittest.TestCase):
    def test_resolve_series_from_event(self):
        self.assertEqual(INDEX.resolve("KXHIGHNY-26DEC25"), "KXHIGHNY")
        self.assertEqual(INDEX.resolve("KXEARNINGSMENTIONNFLX-27JAN19"), "KXEARNINGSMENTIONNFLX")
        self.assertIsNone(INDEX.resolve("KXUNKNOWN-1"))

    def test_sports_and_multivariate_excluded(self):
        self.assertTrue(is_excluded(candidate("KXNFLGAME-1-A", "KXNFLGAME-1", NOW, 100, 200), RULES))
        self.assertTrue(is_excluded(candidate("KXNEWSPORT-1-A", "KXNEWSPORT-1", NOW, 100, 200), RULES))
        self.assertTrue(is_excluded(candidate("KXMVE-1-A", "KXMVE-1", NOW, 100, 200), RULES))
        self.assertFalse(is_excluded(candidate("KXBTC-1-T1", "KXBTC-1", NOW, 100, 200), RULES))

    def test_weather_and_earnings_tags(self):
        self.assertTrue(is_weather(candidate("KXHIGHNY-26DEC25-T1", "KXHIGHNY-26DEC25", NOW, 100, 200), RULES))
        self.assertFalse(is_weather(candidate("KXBTC-1-T1", "KXBTC-1", NOW, 100, 200), RULES))
        self.assertTrue(is_earnings_call(candidate("KXEARNINGSMENTIONNFLX-27JAN19-AI", "KXEARNINGSMENTIONNFLX-27JAN19", NOW, 3000, 3500), RULES))
        self.assertTrue(is_earnings_call(candidate("KXMENTIONEARNAIR-27JAN05-DELT", "KXMENTIONEARNAIR-27JAN05", NOW, 3000, 3500), RULES))
        self.assertFalse(is_earnings_call(candidate("KXSECPRESSMENTION-27FEB01-AI", "KXSECPRESSMENTION-27FEB01", NOW, 3000, 3500), RULES))


class FilterTests(unittest.TestCase):
    def test_exp1_window_and_price_bounds(self):
        inside = candidate("KXBTC-A-T1", "KXBTC-A", "2026-12-26T06:00:00Z", 0, 500)
        self.assertTrue(listing_matches(EXP1, inside, NOW_TS, RULES))
        too_soon = candidate("KXBTC-A-T2", "KXBTC-A", "2026-12-25T10:00:00Z", 0, 500)
        self.assertFalse(listing_matches(EXP1, too_soon, NOW_TS, RULES))
        too_late = candidate("KXBTC-A-T3", "KXBTC-A", "2026-12-28T12:00:00Z", 0, 500)
        self.assertFalse(listing_matches(EXP1, too_late, NOW_TS, RULES))
        edge_low = candidate("KXBTC-A-T4", "KXBTC-A", "2026-12-25T12:00:00Z", 0, 100)
        self.assertTrue(listing_matches(EXP1, edge_low, NOW_TS, RULES))
        edge_high = candidate("KXBTC-A-T5", "KXBTC-A", "2026-12-28T06:00:00Z", 0, 1000)
        self.assertTrue(listing_matches(EXP1, edge_high, NOW_TS, RULES))
        too_high = candidate("KXBTC-A-T6", "KXBTC-A", "2026-12-26T06:00:00Z", 0, 1100)
        self.assertFalse(listing_matches(EXP1, too_high, NOW_TS, RULES))
        inactive = candidate("KXBTC-A-T7", "KXBTC-A", "2026-12-26T06:00:00Z", 0, 500, status="closed")
        self.assertFalse(listing_matches(EXP1, inactive, NOW_TS, RULES))

    def test_exp5_requires_mentions_bid_and_mid_range(self):
        ok = candidate("KXEARNINGSMENTIONNFLX-A-AI", "KXEARNINGSMENTIONNFLX-A", "2026-12-27T06:00:00Z", 3000, 3600)
        self.assertTrue(listing_matches(EXP5, ok, NOW_TS, RULES))
        no_bid = candidate("KXEARNINGSMENTIONNFLX-A-B", "KXEARNINGSMENTIONNFLX-A", "2026-12-27T06:00:00Z", 0, 3600)
        self.assertFalse(listing_matches(EXP5, no_bid, NOW_TS, RULES))
        high_mid = candidate("KXEARNINGSMENTIONNFLX-A-C", "KXEARNINGSMENTIONNFLX-A", "2026-12-27T06:00:00Z", 8000, 8200)
        self.assertFalse(listing_matches(EXP5, high_mid, NOW_TS, RULES))
        not_mentions = candidate("KXBTC-A-T1", "KXBTC-A", "2026-12-27T06:00:00Z", 3000, 3600)
        self.assertFalse(listing_matches(EXP5, not_mentions, NOW_TS, RULES))
        far = candidate("KXEARNINGSMENTIONNFLX-A-D", "KXEARNINGSMENTIONNFLX-A", "2027-01-19T15:00:00Z", 3000, 3600)
        self.assertFalse(listing_matches(EXP5, far, NOW_TS, RULES))

    def test_book_quote_inverts_no_bids(self):
        q = quote("X", [(100, "5.00"), (300, "12.50")], [(9000, "7.00"), (9400, "3.00")])
        self.assertEqual(q.best_yes_bid, 300)
        self.assertEqual(q.best_yes_bid_size, Decimal("12.50"))
        self.assertEqual(q.best_yes_ask, 600)
        empty = quote("Y", [], [(9900, "1.00")])
        self.assertIsNone(empty.best_yes_bid)
        self.assertEqual(empty.best_yes_ask, 100)

    def test_book_confirmation(self):
        c = candidate("KXBTC-A-T1", "KXBTC-A", "2026-12-26T06:00:00Z", 0, 500)
        self.assertTrue(book_matches(EXP1, c, quote("X", [], [(9000, "1")]), NOW_TS, RULES))
        self.assertFalse(book_matches(EXP1, c, quote("X", [], [(8800, "1")]), NOW_TS, RULES))


class SignalTests(unittest.TestCase):
    def test_exp1_taker_and_maker_fields(self):
        c = candidate("KXBTC-A-T1", "KXBTC-A", "2026-12-26T06:00:00Z", 200, 700)
        s = signal(EXP1, c, quote("X", [(200, "40.00")], [(9300, "10.00")]))
        self.assertEqual(s["executable_no_ask"], 9800)
        self.assertEqual(s["no_ask_depth"], "40.00")
        self.assertEqual(s["passive_no_bid_price"], 9400)
        self.assertEqual(s["spread"], 500)
        self.assertTrue(s["taker_eligible"])
        self.assertTrue(s["maker_eligible"])
        self.assertEqual(s["taker_fee_micro"], taker_fee_micro("quadratic", Decimal(1), 1, 9800))
        self.assertEqual(s["maker_fee_micro"], maker_fee_micro("quadratic", Decimal(1), 1, 9400))
        self.assertEqual(s["rules_sha256"], HASH)
        self.assertEqual(s["status"], "open")
        self.assertFalse(s["is_weather"])

    def test_exp1_empty_bid_is_logged_but_not_taker(self):
        c = candidate("KXHIGHNY-A-T1", "KXHIGHNY-A", "2026-12-26T06:00:00Z", 0, 300)
        s = signal(EXP1, c, quote("X", [], [(9700, "10.00")]))
        self.assertIsNone(s["best_yes_bid"])
        self.assertIsNone(s["executable_no_ask"])
        self.assertFalse(s["taker_eligible"])
        self.assertFalse(s["maker_eligible"])
        self.assertTrue(s["is_weather"])

    def test_exp1_bid_below_one_cent_not_taker(self):
        c = candidate("KXBTC-A-T1", "KXBTC-A", "2026-12-26T06:00:00Z", 50, 300)
        s = signal(EXP1, c, quote("X", [(50, "3.00")], [(9700, "10.00")]))
        self.assertEqual(s["executable_no_ask"], 9950)
        self.assertFalse(s["taker_eligible"])

    def test_maker_requires_two_cent_spread_and_caps_at_99c(self):
        c = candidate("KXBTC-A-T1", "KXBTC-A", "2026-12-26T06:00:00Z", 100, 200)
        s = signal(EXP1, c, quote("X", [(100, "3.00")], [(9800, "10.00")]))
        self.assertEqual(s["spread"], 100)
        self.assertFalse(s["maker_eligible"])
        self.assertIsNone(s["maker_fee_micro"])
        self.assertEqual(passive_no_bid(50, RULES), 9900)
        self.assertEqual(passive_no_bid(700, RULES), 9400)
        self.assertIsNone(passive_no_bid(None, RULES))

    def test_exp5_earnings_flag_and_maker_fee(self):
        c = candidate("KXSECPRESSMENTION-A-AI", "KXSECPRESSMENTION-A", "2026-12-27T06:00:00Z", 4000, 4500)
        s = signal(EXP5, c, quote("X", [(4000, "20.00")], [(5500, "8.00")]))
        self.assertFalse(s["is_earnings_call"])
        self.assertTrue(s["taker_eligible"])
        self.assertTrue(s["maker_eligible"])
        self.assertEqual(s["executable_no_ask"], 6000)
        self.assertEqual(s["passive_no_bid_price"], 5600)
        self.assertEqual(s["maker_fee_micro"], maker_fee_micro("quadratic_with_maker_fees", Decimal(1), 1, 5600))
        self.assertGreater(s["maker_fee_micro"], 0)
        e = candidate("KXEARNINGSMENTIONNFLX-A-AI", "KXEARNINGSMENTIONNFLX-A", "2026-12-27T06:00:00Z", 4000, 4500)
        self.assertTrue(signal(EXP5, e, quote("X", [(4000, "20.00")], [(5500, "8.00")]))["is_earnings_call"])


class SelectionTests(unittest.TestCase):
    def test_selection_alternates_strategies_and_categories(self):
        e5 = [candidate(f"KXEARNINGSMENTIONNFLX-A-{i}", "KXEARNINGSMENTIONNFLX-A", "2026-12-27T06:00:00Z", 3000, 3500) for i in range(3)]
        e1 = [candidate(f"KXBTC-A-{i}", "KXBTC-A", "2026-12-26T06:00:00Z", 0, 500) for i in range(3)]
        e1 += [candidate(f"KXHIGHNY-A-{i}", "KXHIGHNY-A", "2026-12-26T06:00:00Z", 0, 500) for i in range(3)]
        chosen = select_books({EXP5: e5, EXP1: e1}, set(), 4)
        self.assertEqual(chosen, ["KXEARNINGSMENTIONNFLX-A-0", "KXHIGHNY-A-0", "KXEARNINGSMENTIONNFLX-A-1", "KXBTC-A-0"])
        self.assertEqual(select_books({EXP5: e5, EXP1: e1}, set(), 4), chosen)

    def test_selection_skips_logged_and_respects_cap(self):
        e1 = [candidate(f"KXBTC-A-{i}", "KXBTC-A", "2026-12-26T06:00:00Z", 0, 500) for i in range(5)]
        chosen = select_books({EXP1: e1}, {(EXP1, "KXBTC-A-0")}, 3)
        self.assertEqual(chosen, ["KXBTC-A-1", "KXBTC-A-2", "KXBTC-A-3"])


def trade(ts, no_price, taker_side="yes", block=False, trade_id="t"):
    return {
        "created_time": ts,
        "no_price_dollars": dollars(no_price),
        "yes_price_dollars": dollars(10000 - no_price),
        "taker_side": taker_side,
        "is_block_trade": block,
        "trade_id": trade_id,
    }


class MakerFillTests(unittest.TestCase):
    def setUp(self):
        c = candidate("KXBTC-A-T1", "KXBTC-A", "2026-12-26T06:00:00Z", 200, 700)
        self.s = signal(EXP1, c, quote("X", [(200, "40.00")], [(9300, "10.00")]))

    def test_fill_when_yes_taker_sells_no_at_or_below_passive_bid(self):
        fill = maker_fill_from_trades(self.s, [trade("2026-12-25T07:00:00Z", 9400)])
        self.assertIsNotNone(fill)
        self.assertEqual(fill["fill_no_price"], 9400)

    def test_no_fill_above_passive_or_wrong_side_or_block(self):
        self.assertIsNone(maker_fill_from_trades(self.s, [trade("2026-12-25T07:00:00Z", 9500)]))
        self.assertIsNone(maker_fill_from_trades(self.s, [trade("2026-12-25T07:00:00Z", 9000, taker_side="no")]))
        self.assertIsNone(maker_fill_from_trades(self.s, [trade("2026-12-25T07:00:00Z", 9000, block=True)]))

    def test_trades_before_signal_or_after_close_ignored(self):
        self.assertIsNone(maker_fill_from_trades(self.s, [trade("2026-12-25T05:00:00Z", 9000)]))
        self.assertIsNone(maker_fill_from_trades(self.s, [trade(NOW, 9000)]))
        self.assertIsNone(maker_fill_from_trades(self.s, [trade("2026-12-26T06:00:00Z", 9000)]))
        self.assertIsNone(maker_fill_from_trades(self.s, [trade("2026-12-25T09:00:00Z", 9000)], until_ts=parse_ts("2026-12-25T08:00:00Z")))

    def test_ineligible_maker_never_fills(self):
        c = candidate("KXBTC-A-T2", "KXBTC-A", "2026-12-26T06:00:00Z", 100, 200)
        s = signal(EXP1, c, quote("X", [(100, "3.00")], [(9800, "10.00")]))
        self.assertIsNone(maker_fill_from_trades(s, [trade("2026-12-25T07:00:00Z", 100)]))


class SettlementTests(unittest.TestCase):
    def base_signal(self):
        c = candidate("KXBTC-A-T1", "KXBTC-A", "2026-12-26T06:00:00Z", 200, 700)
        return signal(EXP1, c, quote("X", [(200, "40.00")], [(9300, "10.00")]))

    def test_buy_no_gross(self):
        self.assertEqual(buy_no_gross(9800, "no"), 200)
        self.assertEqual(buy_no_gross(9800, "yes"), -9800)

    def test_settlement_pnl_taker_win_and_maker_unfilled(self):
        s = self.base_signal()
        state = {"signal": s, "maker_filled": False, "rules": RULES}
        rec = settlement_record(state, {"status": "finalized", "result": "no"}, NOW, HASH)
        self.assertEqual(rec["taker_gross_units"], 200)
        self.assertEqual(rec["taker_net_micro"], 200 * 100 - s["taker_fee_micro"])
        self.assertEqual(rec["maker_net_micro"], 0)
        self.assertFalse(rec["maker_filled"])

    def test_settlement_pnl_maker_filled_loss(self):
        s = self.base_signal()
        state = {"signal": s, "maker_filled": True, "rules": RULES}
        rec = settlement_record(state, {"status": "determined", "result": "yes"}, NOW, HASH)
        self.assertEqual(rec["taker_net_micro"], -9800 * 100 - s["taker_fee_micro"])
        self.assertEqual(rec["maker_gross_units"], -9400)
        self.assertEqual(rec["maker_net_micro"], -9400 * 100 - s["maker_fee_micro"])

    def test_unsettled_and_void(self):
        s = self.base_signal()
        state = {"signal": s, "maker_filled": False, "rules": RULES}
        self.assertIsNone(settlement_record(state, {"status": "active", "result": ""}, NOW, HASH))
        self.assertIsNone(settlement_record(state, {"status": "closed", "result": ""}, NOW, HASH))
        void = settlement_record(state, {"status": "finalized", "result": "void"}, NOW, HASH)
        self.assertFalse(void["scored"])
        self.assertIsNone(void["taker_net_micro"])

    def test_fold_and_report(self):
        s = self.base_signal()
        state = {"signal": s, "maker_filled": True, "rules": RULES}
        settle = settlement_record(state, {"status": "finalized", "result": "no"}, NOW, HASH)
        fill = {"record_type": "maker_fill", "strategy_id": EXP1, "ticker": s["ticker"], "rules_sha256": HASH}
        records = [s, fill, settle, settle]
        states = fold_ledger(records)
        self.assertEqual(states[(EXP1, s["ticker"])]["status"], "settled")
        report = build_report(records, HASH)
        e1 = report["strategies"][EXP1]
        self.assertEqual(e1["signals"], 1)
        self.assertEqual(e1["settled"], 1)
        self.assertEqual(e1["taker"]["trades"], 1)
        self.assertEqual(e1["taker"]["wins"], 1)
        self.assertEqual(e1["maker"]["filled"], 1)
        self.assertEqual(e1["maker"]["trades"], 1)
        self.assertEqual(e1["non_weather"]["signals"], 1)
        self.assertTrue(report["rules_hash_matches_ledger"])
        self.assertEqual(logged_keys(records), {(EXP1, s["ticker"])})


class ReplayTests(unittest.TestCase):
    def snapshot(self, path):
        payload = {
            "fetched_at_utc": NOW,
            "series": SERIES,
            "events": [
                {
                    "event_ticker": "KXBTC-A",
                    "series_ticker": "KXBTC",
                    "category": "Crypto",
                    "markets": [market("KXBTC-A-T1", "KXBTC-A", "2026-12-26T06:00:00Z", 200, 700)],
                },
                {
                    "event_ticker": "KXHIGHNY-A",
                    "series_ticker": "KXHIGHNY",
                    "category": "Climate and Weather",
                    "markets": [market("KXHIGHNY-A-T1", "KXHIGHNY-A", "2026-12-26T06:00:00Z", 0, 300)],
                },
                {
                    "event_ticker": "KXEARNINGSMENTIONNFLX-A",
                    "series_ticker": "KXEARNINGSMENTIONNFLX",
                    "category": "Mentions",
                    "markets": [market("KXEARNINGSMENTIONNFLX-A-AI", "KXEARNINGSMENTIONNFLX-A", "2026-12-28T06:00:00Z", 4000, 4500)],
                },
                {
                    "event_ticker": "KXNFLGAME-A",
                    "series_ticker": "KXNFLGAME",
                    "category": "Sports",
                    "markets": [market("KXNFLGAME-A-X", "KXNFLGAME-A", "2026-12-26T06:00:00Z", 200, 500)],
                },
            ],
            "orderbooks": {
                "KXBTC-A-T1": book([(200, "40.00")], [(9300, "10.00")]),
                "KXHIGHNY-A-T1": book([], [(9700, "10.00")]),
                "KXEARNINGSMENTIONNFLX-A-AI": book([(4000, "20.00")], [(5500, "8.00")]),
                "KXNFLGAME-A-X": book([(200, "5.00")], [(9500, "5.00")]),
            },
            "trades": {
                "KXBTC-A-T1": [trade("2026-12-25T07:00:00Z", 9300)],
            },
            "market_details": {},
        }
        path.write_text(json.dumps(payload), encoding="utf-8")

    def test_replay_logs_dedups_and_tracks_maker_fill(self):
        with tempfile.TemporaryDirectory() as tmp:
            snap = Path(tmp) / "snap.json"
            ledger = Path(tmp) / "ledger.jsonl"
            self.snapshot(snap)
            first = recorder.run_capture(RULES_PATH, ledger, snap, None)
            self.assertEqual(first["new_signals"], {EXP1: 2, EXP5: 1})
            records = read_ledger(ledger)
            signals = [r for r in records if r["record_type"] == "signal"]
            self.assertEqual(sorted(r["ticker"] for r in signals), ["KXBTC-A-T1", "KXEARNINGSMENTIONNFLX-A-AI", "KXHIGHNY-A-T1"])
            self.assertTrue(all(r["rules_sha256"] == HASH for r in records))
            weather = [r for r in signals if r["ticker"] == "KXHIGHNY-A-T1"][0]
            self.assertTrue(weather["is_weather"])
            self.assertFalse(weather["taker_eligible"])
            second = recorder.run_capture(RULES_PATH, ledger, snap, None, now_iso="2026-12-25T08:00:00Z")
            self.assertEqual(second["new_signals"], {EXP1: 0, EXP5: 0})
            records = read_ledger(ledger)
            self.assertEqual(sum(1 for r in records if r["record_type"] == "signal"), 3)
            fills = [r for r in records if r["record_type"] == "maker_fill"]
            self.assertEqual([f["ticker"] for f in fills], ["KXBTC-A-T1"])
            before = ledger.read_bytes()
            recorder.run_capture(RULES_PATH, ledger, snap, None, now_iso="2026-12-25T09:00:00Z")
            after = read_ledger(ledger)
            self.assertEqual(sum(1 for r in after if r["record_type"] == "maker_fill"), 1)
            self.assertTrue(ledger.read_bytes().startswith(before))

    def test_replay_is_deterministic(self):
        with tempfile.TemporaryDirectory() as tmp:
            snap = Path(tmp) / "snap.json"
            self.snapshot(snap)
            a = Path(tmp) / "a.jsonl"
            b = Path(tmp) / "b.jsonl"
            recorder.run_capture(RULES_PATH, a, snap, None)
            recorder.run_capture(RULES_PATH, b, snap, None)
            self.assertEqual(a.read_bytes(), b.read_bytes())

    def test_settlement_update_appends_settled_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            snap = Path(tmp) / "snap.json"
            ledger = Path(tmp) / "ledger.jsonl"
            self.snapshot(snap)
            recorder.run_capture(RULES_PATH, ledger, snap, None)
            payload = json.loads(snap.read_text(encoding="utf-8"))
            payload["market_details"] = {"KXBTC-A-T1": {"status": "finalized", "result": "no", "close_time": "2026-12-26T06:00:00Z"}}
            snap.write_text(json.dumps(payload), encoding="utf-8")
            summary = recorder.run_capture(RULES_PATH, ledger, snap, None, now_iso="2026-12-26T07:00:00Z")
            self.assertEqual(summary["updates"]["settlements"], 1)
            report = build_report(read_ledger(ledger), HASH)
            self.assertEqual(report["strategies"][EXP1]["settled"], 1)
            self.assertEqual(report["strategies"][EXP1]["taker"]["wins"], 1)
            again = recorder.run_capture(RULES_PATH, ledger, snap, None, now_iso="2026-12-26T08:00:00Z")
            self.assertEqual(again["updates"]["settlements"], 0)

    def test_rules_hash_guard_blocks_append(self):
        with tempfile.TemporaryDirectory() as tmp:
            snap = Path(tmp) / "snap.json"
            ledger = Path(tmp) / "ledger.jsonl"
            self.snapshot(snap)
            ledger.write_text(json.dumps({"record_type": "signal", "strategy_id": EXP1, "ticker": "Z", "rules_sha256": "0" * 64}) + "\n", encoding="utf-8")
            with self.assertRaises(SystemExit):
                recorder.run_capture(RULES_PATH, ledger, snap, None)


if __name__ == "__main__":
    unittest.main()
