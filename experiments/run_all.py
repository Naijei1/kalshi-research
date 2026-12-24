import argparse
import sys
from pathlib import Path
from typing import Any

from common import (
    DEFAULT_LIVE_SNAPSHOT,
    ROOT,
    SETTLED_PREFIX,
    TAPES_PREFIX,
    canonical_json,
    fee_models_from_series,
    latest_snapshot,
    load_json,
    sha256_text,
)
from dataset import build_dataset
from logger import JsonlLogger

import exp1_longshot
import exp2_ladders
import exp3_expiry_decay
import exp4_tape_shock
import exp5_mentions_bias
import fetch_phase2


def resolve_inputs(args: argparse.Namespace, logger: JsonlLogger) -> tuple[Path, Path]:
    if args.replay:
        settled = args.settled or latest_snapshot(args.snapshot_dir, SETTLED_PREFIX)
        tapes = args.tapes or latest_snapshot(args.snapshot_dir, TAPES_PREFIX)
        if settled is None or tapes is None:
            raise SystemExit("replay requires phase2 settled and tapes snapshots")
        return settled, tapes
    if args.settled is not None and args.tapes is not None:
        return args.settled, args.tapes
    fetch_argv = ["--snapshot-dir", str(args.snapshot_dir), "--live-snapshot", str(args.live_snapshot), "--log", str(args.log)]
    fetch_phase2.main(fetch_argv)
    settled = latest_snapshot(args.snapshot_dir, SETTLED_PREFIX)
    tapes = latest_snapshot(args.snapshot_dir, TAPES_PREFIX)
    if settled is None or tapes is None:
        raise SystemExit("fetch did not produce snapshots")
    return settled, tapes


def write_report(report: dict[str, Any], path: Path) -> str:
    text = canonical_json(report)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return sha256_text(text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="run_all")
    parser.add_argument("--replay", action="store_true")
    parser.add_argument("--settled", type=Path, default=None)
    parser.add_argument("--tapes", type=Path, default=None)
    parser.add_argument("--live-snapshot", type=Path, default=DEFAULT_LIVE_SNAPSHOT)
    parser.add_argument("--snapshot-dir", type=Path, default=ROOT / "snapshots")
    parser.add_argument("--reports-dir", type=Path, default=ROOT / "reports")
    parser.add_argument("--log", type=Path, default=ROOT / "logs" / "experiments.jsonl")
    args = parser.parse_args(argv)
    logger = JsonlLogger(args.log)
    logger.log("experiments_started", replay=args.replay)
    settled_path, tapes_path = resolve_inputs(args, logger)
    settled = load_json(settled_path)
    tapes = load_json(tapes_path)
    live = load_json(args.live_snapshot)
    fees = fee_models_from_series(live.get("series") or [])
    dataset = build_dataset(settled, tapes, fees)
    logger.log("dataset_built", markets=len(dataset), settled=settled_path.name, tapes=tapes_path.name)
    results = {
        "exp1_longshot": exp1_longshot.run(dataset),
        "exp2_ladders": exp2_ladders.run(live),
        "exp3_expiry_decay": exp3_expiry_decay.run(dataset),
        "exp4_tape_shock": exp4_tape_shock.run(dataset),
        "exp5_mentions_bias": exp5_mentions_bias.run(dataset),
    }
    hashes = {}
    for name in sorted(results):
        hashes[name] = write_report(results[name], args.reports_dir / f"phase2_{name}.json")
        logger.log("experiment_report_written", experiment=name, sha256=hashes[name])
    combined = {
        "schema_version": 1,
        "sources": {
            "live_snapshot": args.live_snapshot.name,
            "settled_snapshot": settled_path.name,
            "tapes_snapshot": tapes_path.name,
            "settled_markets": len(settled["markets"]),
            "tape_markets": len(tapes["tapes"]),
            "dataset_markets": len(dataset),
        },
        "report_sha256": hashes,
        "experiments": {k: results[k] for k in sorted(results)},
    }
    combined_hash = write_report(combined, args.reports_dir / "phase2_all.json")
    logger.log("experiments_finished", combined_sha256=combined_hash, replay=args.replay)
    sys.stdout.write(canonical_json({"reports_dir": str(args.reports_dir), "combined_sha256": combined_hash, "sources": combined["sources"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
