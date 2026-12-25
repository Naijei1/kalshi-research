import argparse
import sys
from pathlib import Path
from typing import Any

DISCOVERY_DIR = Path(__file__).resolve().parent
if str(DISCOVERY_DIR) not in sys.path:
    sys.path.insert(0, str(DISCOVERY_DIR))

from discovery_common import (
    LIVE_SNAPSHOT,
    PHASE2_TAPES,
    REPORTS_DIR,
    ROUND2_TAPES,
    SETTLED_SNAPSHOT,
    canonical_json,
    load_json,
    merge_tape_maps,
    sha256_text,
    write_report,
)
from common import fee_models_from_series
import launch_mispricing
import niche_audit
import transcript_check


def build_report(fetch: bool) -> dict[str, Any]:
    live = load_json(LIVE_SNAPSHOT)
    settled = load_json(SETTLED_SNAPSHOT)
    tapes = merge_tape_maps(load_json(PHASE2_TAPES), load_json(ROUND2_TAPES))
    fees = fee_models_from_series(live.get("series") or [])
    return {
        "report": "kalshi_discovery",
        "inputs": {
            "live_snapshot": LIVE_SNAPSHOT.name,
            "settled_snapshot": SETTLED_SNAPSHOT.name,
            "phase2_tapes": PHASE2_TAPES.name,
            "round2_tapes": ROUND2_TAPES.name,
            "taped_markets_union": len(tapes),
        },
        "niche_audit": niche_audit.run(live, fetch=fetch),
        "launch_mispricing": launch_mispricing.run(settled, tapes, fees),
        "transcript_check": transcript_check.run(settled, tapes, live, fees),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="run_discovery")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--out", type=Path, default=REPORTS_DIR / "discovery_all.json")
    args = parser.parse_args(argv)
    report = build_report(fetch=not args.offline)
    digest = write_report(report, args.out)
    print(canonical_json({"out": str(args.out), "sha256": digest, "niche_counts": report["niche_audit"]["counts"]}), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
