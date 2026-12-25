import ast
import io
import sys
import tokenize
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "experiments"))
sys.path.insert(0, str(ROOT / "experiments" / "discovery"))

from common import FeeModel
import launch_mispricing as launch
import niche_audit as niche
import transcript_check as transcript

TAKER = FeeModel.default()
DISCOVERY = ROOT / "experiments" / "discovery"


def trade(ts, price, count="10.00"):
    return [ts, price, count, "yes", False]


class NicheAuditTests(unittest.TestCase):
    def test_crowded_prefixes(self):
        self.assertTrue(niche.is_crowded("KXBTCD"))
        self.assertTrue(niche.is_crowded("KXHIGHNY"))
        self.assertTrue(niche.is_crowded("KXPRESNOMD"))
        self.assertFalse(niche.is_crowded("KXCOSTFT"))
        self.assertFalse(niche.is_crowded("KXNFLXINCREASE"))

    def test_family_matching_uses_word_boundaries(self):
        self.assertEqual(niche.family_for("KXAUDUSDAW", "AUDUSD Weekly", "Pyth - AUDUSD", ""), None)
        self.assertEqual(niche.family_for("KXIPOSKIMS", "Skims IPO", "ABC", ""), None)
        self.assertEqual(niche.family_for("KXCOSTFT", "Costco Foot Traffic", "Carbon Arc", ""), "carbon_arc_foot_traffic")
        self.assertEqual(niche.family_for("KXSTOWECLOSE", "Stowe Mountain Resort Closing", "Stowe", ""), "ski_resort_operations")
        self.assertIsNone(niche.family_for("KXALTASNOW", "Snowfall in Alta Ski Resort", "Alta Ski Area", ""))
        self.assertIsNone(niche.family_for("KXLEAVEGROUPKATSEYE", "Will person Leave group?", "Billboard", ""))

    def test_two_sided_spread(self):
        self.assertEqual(niche.two_sided_spread({"yes_bid_dollars": "0.4000", "yes_ask_dollars": "0.4700"}), 700)
        self.assertIsNone(niche.two_sided_spread({"yes_bid_dollars": "0.0000", "yes_ask_dollars": "0.4700"}))
        self.assertIsNone(niche.two_sided_spread({"yes_bid_dollars": "0.4000", "yes_ask_dollars": "1.0000"}))

    def test_eligibility_requires_activity_and_spread_band(self):
        base = {
            "series_ticker": "KXCOSTFT",
            "median_spread_units": Decimal(500),
            "two_sided_markets": 5,
            "open_interest": Decimal(2000),
            "volume_24h": Decimal(0),
        }
        self.assertTrue(niche.eligible(base))
        self.assertFalse(niche.eligible(dict(base, median_spread_units=Decimal(300))))
        self.assertFalse(niche.eligible(dict(base, median_spread_units=Decimal(5000))))
        self.assertFalse(niche.eligible(dict(base, open_interest=Decimal(10))))
        self.assertFalse(niche.eligible(dict(base, two_sided_markets=1)))

    def test_select_top_one_per_family(self):
        def row(ticker, family, spread, oi):
            return {
                "series_ticker": ticker,
                "family": family,
                "median_spread_units": Decimal(spread),
                "open_interest": Decimal(oi),
                "volume_24h": Decimal(0),
            }

        rows = [
            row("A1", "carbon_arc_foot_traffic", 900, 1000),
            row("A2", "carbon_arc_foot_traffic", 800, 5000),
            row("B1", "rotten_tomatoes", 700, 1000),
            row("C1", "menu_price_index", 600, 1000),
        ]
        chosen = niche.select_top(rows, top_n=3)
        self.assertEqual([c["series_ticker"] for c in chosen], ["A1", "B1", "C1"])

    def test_aggregate_series_counts_active_non_sports(self):
        snapshot = {
            "series": [{"ticker": "KXCOSTFT", "title": "Costco Foot Traffic", "category": "Financials"}],
            "events": [
                {
                    "category": "Financials",
                    "series_ticker": "KXCOSTFT",
                    "event_ticker": "KXCOSTFT-1",
                    "settlement_sources": [{"name": "Carbon Arc", "url": "https://www.carbonarc.co/"}],
                    "markets": [
                        {"ticker": "KXCOSTFT-1-A", "status": "active", "yes_bid_dollars": "0.30", "yes_ask_dollars": "0.40", "open_interest_fp": "1500", "volume_24h_fp": "10", "volume_fp": "20", "title": "t", "rules_primary": "r"},
                        {"ticker": "KXCOSTFT-1-B", "status": "finalized", "yes_bid_dollars": "0.30", "yes_ask_dollars": "0.40"},
                    ],
                },
                {
                    "category": "Sports",
                    "series_ticker": "KXNFL",
                    "event_ticker": "KXNFL-1",
                    "markets": [{"ticker": "KXNFL-1-A", "status": "active"}],
                },
            ],
        }
        rows, counts = niche.aggregate_series(snapshot)
        self.assertEqual(counts["non_sports_events"], 1)
        self.assertEqual(counts["active_non_sports_markets"], 1)
        self.assertEqual(rows[0]["median_spread_units"], Decimal(1000))
        self.assertEqual(rows[0]["open_interest"], Decimal(1500))


class LaunchMispricingTests(unittest.TestCase):
    def test_ceil_fraction(self):
        self.assertEqual(launch.ceil_fraction(10, Decimal("0.10")), 1)
        self.assertEqual(launch.ceil_fraction(15, Decimal("0.10")), 2)
        self.assertEqual(launch.ceil_fraction(3, Decimal("0.10")), 1)

    def test_vwap_weights_by_count(self):
        self.assertEqual(launch.vwap([trade(1, 2000, "1"), trade(2, 4000, "3")]), 3500)
        self.assertIsNone(launch.vwap([]))

    def test_split_by_count(self):
        trades = [trade(i, 1000 + i) for i in range(20)]
        early, mid, late = launch.split_by_count(trades)
        self.assertEqual(len(early), 2)
        self.assertEqual(len(late), 2)
        self.assertEqual(len(mid), 16)
        self.assertIsNone(launch.split_by_count(trades[:5]))

    def test_split_by_time(self):
        hour = 3600
        trades = [trade(i * hour, 3000) for i in range(30)]
        parts = launch.split_by_time(trades, 30 * hour)
        self.assertIsNotNone(parts)
        early, mid, late = parts
        self.assertEqual(len(early), 7)
        self.assertEqual(len(late), 6)
        self.assertEqual(len(mid), 17)
        self.assertIsNone(launch.split_by_time(trades[:8], 8 * hour))

    def test_brier(self):
        self.assertEqual(launch.brier(10000, 1), Decimal(0))
        self.assertEqual(launch.brier(5000, 0), Decimal("0.25"))

    def test_extreme_trades_net_of_fees(self):
        rows = [
            {"ticker": "L", "close_ts": 1, "yes": 0, "fee": TAKER},
            {"ticker": "F", "close_ts": 2, "yes": 1, "fee": TAKER},
        ]
        prices = {"L": {"early": 1000}, "F": {"early": 9000}}
        result = launch.extreme_trades(rows, prices, "early")
        fade = result["fade_early_longshot_buy_no_when_yes_le_15c"]
        fav = result["buy_favorite_yes_when_yes_ge_85c"]
        self.assertEqual(fade["trades"], 1)
        self.assertEqual(fade["wins"], 1)
        self.assertEqual(fav["trades"], 1)
        self.assertLess(Decimal(fade["net_ev_cents"]), Decimal(fade["gross_ev_cents"]))

    def test_spike_fade_loses_when_move_continues(self):
        rows = [{"ticker": "M", "close_ts": 1, "yes": 1, "fee": TAKER}]
        prices = {"M": {"early": 3000, "mid": 6000}}
        result = launch.spike_fade(rows, prices)
        self.assertEqual(result["trades"], 1)
        self.assertEqual(result["wins"], 0)


class TranscriptCheckTests(unittest.TestCase):
    def test_normalize_keyword_merges_variants(self):
        self.assertEqual(transcript.normalize_keyword("Buyback / Buy Back"), "buy back / buyback")
        self.assertEqual(transcript.normalize_keyword("Buy Back / Buyback"), "buy back / buyback")
        self.assertEqual(transcript.normalize_keyword("AI / Artificial Intelligence (3+ times)"), "ai / artificial intelligence")

    def test_keyword_type(self):
        self.assertEqual(transcript.keyword_type("Tariff"), "generic_buzzword")
        self.assertEqual(transcript.keyword_type("AI / Artificial Intelligence"), "generic_buzzword")
        self.assertEqual(transcript.keyword_type("Bundle (3+ times)"), "repeat_count_threshold")
        self.assertEqual(transcript.keyword_type("Flagship Suite"), "company_specific")

    def test_company_from_title(self):
        self.assertEqual(transcript.company_from_title("What will Boeing say during their next earnings call?"), "Boeing")

    def test_historical_base_rates(self):
        rows = [
            {"normalized": "tariff", "yes": 1},
            {"normalized": "tariff", "yes": 0},
            {"normalized": "tariff", "yes": 1},
        ]
        base = transcript.historical_base_rates(rows)
        self.assertEqual(base["tariff"]["observations"], 3)
        self.assertEqual(base["tariff"]["rate"], Decimal(2) / Decimal(3))

    def test_live_vs_base_rate_gap(self):
        live = [{"ticker": "T", "event_ticker": "E", "company": "C", "keyword": "Tariff", "normalized": "tariff", "type": "generic_buzzword", "mid": 7000, "spread": 400}]
        base = {"tariff": {"observations": 4, "yes": 2, "rate": Decimal("0.5")}}
        result = transcript.live_vs_base_rate(live, base)
        self.assertEqual(result["comparable_live_markets"], 1)
        self.assertEqual(result["mean_abs_gap_cents"], "20.00")
        self.assertEqual(result["gap_15c_or_more"], 1)


class ZeroCommentTests(unittest.TestCase):
    def test_discovery_files_have_no_comments_or_docstrings(self):
        paths = sorted(DISCOVERY.glob("*.py")) + [Path(__file__).resolve()]
        self.assertGreaterEqual(len(paths), 5)
        for path in paths:
            source = path.read_text(encoding="utf-8")
            for token in tokenize.generate_tokens(io.StringIO(source).readline):
                self.assertNotEqual(token.type, tokenize.COMMENT, f"comment in {path.name}")
            tree = ast.parse(source)
            for node in ast.walk(tree):
                if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    self.assertIsNone(ast.get_docstring(node, clean=False), f"docstring in {path.name}")


if __name__ == "__main__":
    unittest.main()
