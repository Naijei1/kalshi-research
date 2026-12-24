import hashlib
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from typing import Any, Iterable, Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from logger import JsonlLogger, compact_utc_stamp, utc_now_iso
from math_ops import SPORTS_CATEGORY, maker_fee_micro, taker_fee_micro
from models import ONE_DOLLAR, parse_price, parse_quantity

BASE_URL = "https://api.elections.kalshi.com/trade-api/v2"
USER_AGENT = "kalshi-phase2-experiments/1.0"
MAX_ATTEMPTS = 7
TIMEOUT_SECONDS = 90
MICRO_PER_UNIT = 100
DEFAULT_LIVE_SNAPSHOT = ROOT / "snapshots" / "snapshot_20261224T220451Z.json"
SETTLED_PREFIX = "phase2_settled_"
TAPES_PREFIX = "phase2_tapes_"


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n"


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def parse_ts(value: str | None) -> int | None:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    if "." in text:
        head, tail = text.split(".", 1)
        digits = ""
        rest = ""
        for i, ch in enumerate(tail):
            if ch.isdigit():
                digits += ch
            else:
                rest = tail[i:]
                break
        text = head + "." + (digits + "000000")[:6] + rest
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp())


def iso_from_ts(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def units_to_cents_str(units: int | Decimal | None, places: int = 2) -> str | None:
    if units is None:
        return None
    quantum = Decimal(1).scaleb(-places)
    return str((Decimal(units) / Decimal(100)).quantize(quantum, rounding=ROUND_HALF_EVEN))


def micro_to_cents_str(micro: int | Decimal | None, places: int = 4) -> str | None:
    if micro is None:
        return None
    quantum = Decimal(1).scaleb(-places)
    return str((Decimal(micro) / Decimal(10000)).quantize(quantum, rounding=ROUND_HALF_EVEN))


def ratio_str(numerator: int | Decimal, denominator: int | Decimal, places: int = 4) -> str | None:
    if denominator == 0:
        return None
    quantum = Decimal(1).scaleb(-places)
    return str((Decimal(numerator) / Decimal(denominator)).quantize(quantum, rounding=ROUND_HALF_EVEN))


def mean_decimal(values: Sequence[int | Decimal]) -> Decimal | None:
    if not values:
        return None
    return sum((Decimal(v) for v in values), Decimal(0)) / Decimal(len(values))


def fee_units(fee_micro: int) -> int:
    return -(-fee_micro // MICRO_PER_UNIT)


@dataclass(frozen=True)
class FeeModel:
    fee_type: str
    multiplier: Decimal

    @staticmethod
    def default() -> "FeeModel":
        return FeeModel(fee_type="quadratic", multiplier=Decimal(1))

    def taker_units(self, price: int, contracts: int = 1) -> int:
        return fee_units(taker_fee_micro(self.fee_type, self.multiplier, contracts, price))

    def maker_units(self, price: int, contracts: int = 1) -> int:
        return fee_units(maker_fee_micro(self.fee_type, self.multiplier, contracts, price))


def fee_models_from_series(series: Iterable[dict[str, Any]]) -> dict[str, FeeModel]:
    models: dict[str, FeeModel] = {}
    for raw in series:
        models[str(raw.get("ticker", ""))] = FeeModel(
            fee_type=str(raw.get("fee_type") or "quadratic"),
            multiplier=Decimal(str(raw.get("fee_multiplier", 1))),
        )
    return models


def series_categories(series: Iterable[dict[str, Any]]) -> dict[str, tuple[str, ...]]:
    out: dict[str, tuple[str, ...]] = {}
    for raw in series:
        names = [str(raw.get("category") or "")]
        names.extend(str(c) for c in (raw.get("categories") or []))
        out[str(raw.get("ticker", ""))] = tuple(names)
    return out


def is_sports_record(category: str, series_ticker: str, event_ticker: str, series_cats: dict[str, tuple[str, ...]]) -> bool:
    names = [category]
    names.extend(series_cats.get(series_ticker, ()))
    if any(n.strip().lower() == SPORTS_CATEGORY for n in names):
        return True
    return series_ticker.upper().startswith("KXMVE") or event_ticker.upper().startswith("KXMVE")


def save_immutable(payload: dict[str, Any], directory: Path, prefix: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    stamp = compact_utc_stamp()
    path = directory / f"{prefix}{stamp}.json"
    suffix = 1
    while path.exists():
        path = directory / f"{prefix}{stamp}_{suffix}.json"
        suffix += 1
    with path.open("x", encoding="utf-8") as handle:
        handle.write(canonical_json(payload))
    return path


def latest_snapshot(directory: Path, prefix: str) -> Path | None:
    matches = sorted(directory.glob(f"{prefix}*.json"))
    return matches[-1] if matches else None


def load_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


class PublicApi:
    def __init__(self, logger: JsonlLogger, base_url: str = BASE_URL, pause_seconds: float = 0.08) -> None:
        self.logger = logger
        self.base_url = base_url
        self.pause_seconds = pause_seconds
        self.requests = 0
        self.retries = 0

    def get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        query = urllib.parse.urlencode(sorted((params or {}).items()))
        url = f"{self.base_url}{path}" + (f"?{query}" if query else "")
        delay = 1.0
        for attempt in range(1, MAX_ATTEMPTS + 1):
            self.requests += 1
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
            try:
                with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                    body = response.read().decode("utf-8")
                time.sleep(self.pause_seconds)
                return json.loads(body)
            except urllib.error.HTTPError as error:
                if error.code not in (429, 500, 502, 503, 504) or attempt == MAX_ATTEMPTS:
                    self.logger.log("http_error", url=url, status=error.code, attempt=attempt)
                    raise
                self.retries += 1
                self.logger.log("http_retry", url=url, status=error.code, attempt=attempt)
            except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
                if attempt == MAX_ATTEMPTS:
                    self.logger.log("http_error", url=url, error=str(error), attempt=attempt)
                    raise
                self.retries += 1
                self.logger.log("http_retry", url=url, error=str(error), attempt=attempt)
            time.sleep(delay)
            delay *= 2
        raise RuntimeError("unreachable")

    def paginate(self, path: str, params: dict[str, Any], key: str, max_pages: int) -> tuple[list[dict[str, Any]], int]:
        items: list[dict[str, Any]] = []
        cursor = ""
        pages = 0
        while pages < max_pages:
            page_params = dict(params)
            if cursor:
                page_params["cursor"] = cursor
            page = self.get(path, page_params)
            items.extend(page.get(key) or [])
            pages += 1
            cursor = page.get("cursor") or ""
            if not cursor:
                break
        return items, pages
