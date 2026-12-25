import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal
from pathlib import Path
from typing import Any

DISCOVERY_DIR = Path(__file__).resolve().parent
EXPERIMENTS_DIR = DISCOVERY_DIR.parent
ROOT = EXPERIMENTS_DIR.parent
for entry in (str(ROOT), str(EXPERIMENTS_DIR)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from common import canonical_json, is_sports_record, series_categories, sha256_text

LIVE_SNAPSHOT = ROOT / "snapshots" / "snapshot_20261224T220451Z.json"
SETTLED_SNAPSHOT = ROOT / "snapshots" / "phase2_settled_20261224T233141Z.json"
PHASE2_TAPES = ROOT / "snapshots" / "phase2_tapes_20261224T234704Z.json"
ROUND2_TAPES = ROOT / "snapshots" / "round2_tapes_20261224T235904Z.json"
REPORTS_DIR = ROOT / "reports"
BASE_URL = "https://api.elections.kalshi.com/trade-api/v2"
USER_AGENT = "kalshi-discovery/1.0"


def load_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def write_report(report: dict[str, Any], path: Path) -> str:
    text = canonical_json(report)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return sha256_text(text)


def dec(value: Any) -> Decimal:
    if value is None or value == "":
        return Decimal(0)
    return Decimal(str(value))


def dollars_to_units(value: Any) -> int | None:
    if value is None or value == "":
        return None
    return int((Decimal(str(value)) * Decimal(10000)).to_integral_value())


def median_decimal(values: list[Decimal]) -> Decimal | None:
    if not values:
        return None
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2 == 1:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / Decimal(2)


def cents(units: Decimal | int | None, places: int = 2) -> str | None:
    if units is None:
        return None
    quantum = Decimal(1).scaleb(-places)
    return str((Decimal(units) / Decimal(100)).quantize(quantum))


def ratio(numerator: Any, denominator: Any, places: int = 4) -> str | None:
    if denominator == 0:
        return None
    quantum = Decimal(1).scaleb(-places)
    return str((Decimal(numerator) / Decimal(denominator)).quantize(quantum))


def non_sports_events(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    cats = series_categories(snapshot.get("series") or [])
    out = []
    for event in snapshot.get("events") or []:
        if is_sports_record(
            str(event.get("category") or ""),
            str(event.get("series_ticker") or ""),
            str(event.get("event_ticker") or ""),
            cats,
        ):
            continue
        out.append(event)
    return out


def merge_tape_maps(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, list[list[Any]]]:
    tapes = dict(base["tapes"])
    for ticker in sorted(extra["tapes"]):
        tapes.setdefault(ticker, extra["tapes"][ticker])
    return tapes


def fetch_json(path: str, params: dict[str, Any] | None = None, timeout: int = 15, attempts: int = 3) -> dict[str, Any] | None:
    query = urllib.parse.urlencode(sorted((params or {}).items()))
    url = f"{BASE_URL}{path}" + (f"?{query}" if query else "")
    delay = 1.0
    for attempt in range(attempts):
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            if error.code not in (429, 500, 502, 503, 504):
                return None
        except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError):
            pass
        if attempt + 1 < attempts:
            time.sleep(delay)
            delay *= 2
    return None
