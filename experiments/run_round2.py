import argparse
import sys
from pathlib import Path
from typing import Any

from common import (
    DEFAULT_LIVE_SNAPSHOT,
    ROOT,
    canonical_json,
    fee_models_from_series,
    latest_snapshot,
    load_json,
    sha256_text,
)
from dataset import build_dataset
from fetch_round2 import ROUND2_EXTERNAL_PREFIX, ROUND2_TAPES_PREFIX
from logger import JsonlLogger

import exp1_scale
import exp5_mentions_scale
import exp6_cross_venue
import exp7_physical_feed_lag
import exp8_overnight_liquidity

SETTLED_SNAPSHOT = ROOT / "snapshots" / "phase2_settled_20261224T233141Z.json"
BASE_TAPES_SNAPSHOT = ROOT / "snapshots" / "phase2_tapes_20261224T234704Z.json"


def merge_tapes(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    tapes = dict(base["tapes"])
    for ticker in sorted(extra["tapes"]):
        tapes.setdefault(ticker, extra["tapes"][ticker])
    return {"tapes": tapes}


def write_report(report: dict[str, Any], path: Path) -> str:
    text = canonical_json(report)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return sha256_text(text)


def resolve(explicit: Path | None, directory: Path, prefix: str) -> Path:
    path = explicit or latest_snapshot(directory, prefix)
    if path is None:
        raise SystemExit(f"missing snapshot with prefix {prefix}; run fetch_round2 first")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="run_round2")
    parser.add_argument("--replay", action="store_true")
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument("--settled", type=Path, default=SETTLED_SNAPSHOT)
    parser.add_argument("--base-tapes", type=Path, default=BASE_TAPES_SNAPSHOT)
    parser.add_argument("--round2-tapes", type=Path, default=None)
    parser.add_argument("--external", type=Path, default=None)
    parser.add_argument("--live-snapshot", type=Path, default=DEFAULT_LIVE_SNAPSHOT)
    parser.add_argument("--snapshot-dir", type=Path, default=ROOT / "snapshots")
    parser.add_argument("--reports-dir", type=Path, default=ROOT / "reports")
    parser.add_argument("--log", type=Path, default=ROOT / "logs" / "round2.jsonl")
    args = parser.parse_args(argv)
    logger = JsonlLogger(args.log)
    if args.fetch and not args.replay:
        import fetch_round2

        fetch_round2.main(["--snapshot-dir", str(args.snapshot_dir), "--log", str(args.log)])
    tapes_path = resolve(args.round2_tapes, args.snapshot_dir, ROUND2_TAPES_PREFIX)
    external_path = resolve(args.external, args.snapshot_dir, ROUND2_EXTERNAL_PREFIX)
    logger.log("round2_started", replay=args.replay, tapes=tapes_path.name, external=external_path.name)
    settled = load_json(args.settled)
    base_tapes = load_json(args.base_tapes)
    round2_tapes = load_json(tapes_path)
    external = load_json(external_path)
    live = load_json(args.live_snapshot)
    fees = fee_models_from_series(live.get("series") or [])
    dataset = build_dataset(settled, merge_tapes(base_tapes, round2_tapes), fees)
    base_tickers = set(base_tapes["tapes"])
    exp1_selected = set(round2_tapes.get("exp1_selected_tickers") or [])
    results = {
        "exp1_scale": exp1_scale.run(settled, dataset, live, external, base_tickers, exp1_selected),
        "exp5_mentions_scale": exp5_mentions_scale.run(dataset, base_tickers),
        "exp6_cross_venue": exp6_cross_venue.run(external, args.live_snapshot.name),
        "exp7_physical_feed_lag": exp7_physical_feed_lag.run(external),
        "exp8_overnight_liquidity": exp8_overnight_liquidity.run(dataset),
    }
    hashes = {}
    for name in sorted(results):
        hashes[name] = write_report(results[name], args.reports_dir / f"round2_{name}.json")
        logger.log("round2_report_written", experiment=name, sha256=hashes[name])
    combined = {
        "schema_version": 1,
        "sources": {
            "settled_snapshot": args.settled.name,
            "base_tapes_snapshot": args.base_tapes.name,
            "round2_tapes_snapshot": tapes_path.name,
            "external_snapshot": external_path.name,
            "live_snapshot": args.live_snapshot.name,
            "settled_markets": len(settled["markets"]),
            "base_tape_markets": len(base_tapes["tapes"]),
            "round2_tape_markets": len(round2_tapes["tapes"]),
            "dataset_markets": len(dataset),
        },
        "report_sha256": hashes,
        "experiments": {k: results[k] for k in sorted(results)},
    }
    combined_hash = write_report(combined, args.reports_dir / "round2_all.json")
    logger.log("round2_finished", combined_sha256=combined_hash, replay=args.replay)
    sys.stdout.write(canonical_json({"combined_sha256": combined_hash, "report_sha256": hashes, "sources": combined["sources"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
