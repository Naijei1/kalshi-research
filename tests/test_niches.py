import ast
import io
import sys
import tokenize
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NICHE_DIR = ROOT / "experiments" / "niches"
if str(NICHE_DIR) not in sys.path:
    sys.path.insert(0, str(NICHE_DIR))

from niche_common import DISCOVERY_REPORT, book_metrics, canonical_json, latest_niche_snapshot, load_json, niche_series_map
from niche_liquidity import analyze_liquidity, liquidity_gate
from public_feed_probe import analyze_feeds, implied_median, parse_aaa_state, parse_rt, parse_spice, parse_tsa
from run_niches import build_report, rt_page_matches, rt_slug_candidates


def sample_book() -> dict:
    return {
        "orderbook_fp": {
            "yes_dollars": [["0.0100", "500.00"], ["0.4000", "30.00"], ["0.4500", "20.00"]],
            "no_dollars": [["0.0200", "700.00"], ["0.4800", "10.00"], ["0.5000", "40.00"]],
        }
    }


class BookMetricTests(unittest.TestCase):
    def test_best_quotes_and_depth(self) -> None:
        m = book_metrics("T", sample_book(), Decimal(1))
        self.assertEqual(m["yes_bid"], 4500)
        self.assertEqual(m["yes_bid_size"], Decimal("20.00"))
        self.assertEqual(m["yes_ask"], 5000)
        self.assertEqual(m["yes_ask_size"], Decimal("40.00"))
        self.assertEqual(m["no_ask"], 5500)
        self.assertEqual(m["spread"], 500)
        self.assertTrue(m["two_sided"])
        self.assertTrue(m["in_band"])
        self.assertEqual(m["yes_ask_depth_usd"], Decimal("20.00"))
        self.assertEqual(m["no_ask_depth_usd"], Decimal("11.00"))

    def test_fee_is_positive_and_bounded(self) -> None:
        m = book_metrics("T", sample_book(), Decimal(1))
        self.assertGreater(m["yes_taker_fee_micro"], 0)
        self.assertLessEqual(m["yes_taker_fee_micro"], 17500)

    def test_empty_book(self) -> None:
        m = book_metrics("T", None, Decimal(1))
        self.assertFalse(m["two_sided"])
        self.assertIsNone(m["spread"])
        self.assertFalse(m["book_present"])

    def test_one_sided_book(self) -> None:
        m = book_metrics("T", {"orderbook_fp": {"yes_dollars": [["0.3000", "5.00"]], "no_dollars": []}}, Decimal(1))
        self.assertEqual(m["yes_bid"], 3000)
        self.assertIsNone(m["yes_ask"])
        self.assertFalse(m["two_sided"])


class GateTests(unittest.TestCase):
    def test_gate_passes(self) -> None:
        summary = {
            "band_markets": 4,
            "best_level_capacity_usd_band": "1000.00",
            "median_min_best_depth_contracts_band": "50.00",
            "median_spread_cents_band": "3.00",
        }
        self.assertTrue(liquidity_gate(summary)["passes"])

    def test_gate_fails_on_spread_and_depth(self) -> None:
        summary = {
            "band_markets": 4,
            "best_level_capacity_usd_band": "1000.00",
            "median_min_best_depth_contracts_band": "2.00",
            "median_spread_cents_band": "19.00",
        }
        gate = liquidity_gate(summary)
        self.assertFalse(gate["passes"])
        self.assertIn("median_best_depth_below_10_contracts", gate["failed_checks"])
        self.assertIn("median_band_spread_above_10c", gate["failed_checks"])


class ParserTests(unittest.TestCase):
    def test_spice_parser(self) -> None:
        body = 'x{\\"data\\":[{\\"month\\":\\"2026-10\\",\\"price_mean\\":6.09},{\\"month\\":\\"2026-11\\",\\"price_mean\\":6.21}]}'
        self.assertEqual(
            parse_spice(body),
            [{"month": "2026-10", "price_mean": "6.09"}, {"month": "2026-11", "price_mean": "6.21"}],
        )

    def test_rt_parser(self) -> None:
        body = '"criticsScore":{"averageRating":"7.20","certified":true,"likedCount":108,"notLikedCount":28,"ratingCount":136,"reviewCount":136,"reviewsPageUrl":"/m/x/reviews","scorePercent":"79%"'
        self.assertEqual(parse_rt(body), {"average_rating": "7.20", "review_count": 136, "tomatometer": 79})
        empty = '"criticsScore":{"likedCount":0,"notLikedCount":0,"ratingCount":0,"reviewCount":0,"title":"Avg. Tomatometer"}'
        self.assertEqual(parse_rt(empty), {"average_rating": None, "review_count": 0, "tomatometer": None})

    def test_tsa_parser(self) -> None:
        body = "<tr><td>12/23/2026</td><td>2,855,105</td></tr><tr><td>12/22/2026</td><td>2,767,735</td></tr>"
        self.assertEqual(
            parse_tsa(body),
            [{"date": "2026-12-23", "screenings": 2855105}, {"date": "2026-12-22", "screenings": 2767735}],
        )

    def test_aaa_parser(self) -> None:
        body = "<div>Today's AAA Texas Avg. $2.9441</div><div>Price as of 12/24/26</div><table><tr><td>Yesterday Avg.</td><td>$2.9567</td></tr><tr><td>Week Ago Avg.</td><td>$2.9473</td></tr></table>"
        parsed = parse_aaa_state(body)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["current_regular"], "2.9441")
        self.assertEqual(parsed["yesterday_regular"], "2.9567")

    def test_implied_median(self) -> None:
        points = [(Decimal("1"), Decimal("80")), (Decimal("2"), Decimal("60")), (Decimal("3"), Decimal("40")), (Decimal("4"), Decimal("10"))]
        self.assertEqual(implied_median(points), Decimal("2.5"))
        self.assertIsNone(implied_median([(Decimal("1"), Decimal("20"))]))

    def test_rt_slug_candidates(self) -> None:
        self.assertEqual(rt_slug_candidates("Jumanji: Open World Rotten Tomatoes score?"), ["jumanji_open_world", "jumanji"])
        self.assertTrue(rt_page_matches("<html><title>Jumanji: Open World | Rotten Tomatoes</title>", "Jumanji: Open World Rotten Tomatoes score?"))
        self.assertFalse(rt_page_matches("<html><title>Jumanji | Rotten Tomatoes</title>", "Jumanji: Open World Rotten Tomatoes score?"))


class UniverseTests(unittest.TestCase):
    def test_niche_map_excludes_sports_and_multivariate(self) -> None:
        if not DISCOVERY_REPORT.exists():
            self.skipTest("no discovery report")
        mapping = niche_series_map()
        self.assertIn("KXRT", mapping)
        self.assertTrue(all(not s.startswith("KXMVE") for s in mapping))
        self.assertEqual(sum(1 for n in mapping.values() if n == "carbon_arc"), 67)


class SnapshotReplayTests(unittest.TestCase):
    def test_offline_replay_is_deterministic(self) -> None:
        path = latest_niche_snapshot()
        if path is None:
            self.skipTest("no niches snapshot")
        snapshot = load_json(path)
        first = canonical_json(build_report(snapshot, path.name))
        second = canonical_json(build_report(load_json(path), path.name))
        self.assertEqual(first, second)

    def test_snapshot_has_no_sports_or_multivariate(self) -> None:
        path = latest_niche_snapshot()
        if path is None:
            self.skipTest("no niches snapshot")
        snapshot = load_json(path)
        for series, markets in snapshot["open_markets_by_series"].items():
            self.assertFalse(series.upper().startswith("KXMVE"))
            category = str((snapshot["series"].get(series) or {}).get("category") or "")
            self.assertNotEqual(category.strip().lower(), "sports")
            for m in markets:
                self.assertFalse(m["ticker"].upper().startswith("KXMVE"))

    def test_liquidity_and_feeds_shapes(self) -> None:
        path = latest_niche_snapshot()
        if path is None:
            self.skipTest("no niches snapshot")
        snapshot = load_json(path)
        liq = analyze_liquidity(snapshot)
        self.assertIn("carbon_arc", liq["niches"])
        feeds = analyze_feeds(snapshot)
        self.assertTrue(feeds["carbon_arc"]["accessible"])
        self.assertEqual(feeds["carbon_arc"]["series_mapped"], 67)


class SourceHygieneTests(unittest.TestCase):
    def test_no_comments_or_docstrings(self) -> None:
        files = sorted(NICHE_DIR.glob("*.py")) + [Path(__file__).resolve()]
        self.assertGreaterEqual(len(files), 5)
        for path in files:
            source = path.read_text(encoding="utf-8")
            for token in tokenize.generate_tokens(io.StringIO(source).readline):
                self.assertNotEqual(token.type, tokenize.COMMENT, f"comment in {path.name}")
            tree = ast.parse(source)
            for node in ast.walk(tree):
                if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    self.assertIsNone(ast.get_docstring(node, clean=False), f"docstring in {path.name}")


if __name__ == "__main__":
    unittest.main()
