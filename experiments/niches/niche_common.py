import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from typing import Any, Iterable, Sequence

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from math_ops import taker_fee_micro
from models import ONE_DOLLAR, parse_price, parse_quantity

BASE_URL = "https://api.elections.kalshi.com/trade-api/v2"
USER_AGENT = "kalshi-niche-prototype/1.0"
BROWSER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
DISCOVERY_REPORT = ROOT / "reports" / "discovery_all.json"
SETTLED_SNAPSHOT = ROOT / "snapshots" / "phase2_settled_20261224T233141Z.json"
SNAPSHOT_DIR = ROOT / "snapshots"
REPORT_PATH = ROOT / "reports" / "niches_prototype.json"
SNAPSHOT_PREFIX = "niches_"
EXTRA_SERIES = ("KXRT",)
WILDCARD_FAMILIES = ("tsa_throughput", "maritime_transits", "aaa_gas_prices", "youtube_charts", "data_center_counts")
NICHE_OF_FAMILY = {
    "carbon_arc_foot_traffic": "carbon_arc",
    "carbon_arc_point_of_sale": "carbon_arc",
    "carbon_arc_card_spend": "carbon_arc",
    "carbon_arc_app_downloads": "carbon_arc",
    "carbon_arc_ad_spend": "carbon_arc",
    "menu_price_index": "spice_menu",
    "rotten_tomatoes": "rotten_tomatoes",
    "ski_resort_operations": "ski_closings",
    "tsa_throughput": "tsa_screenings",
    "maritime_transits": "hormuz_transits",
    "aaa_gas_prices": "aaa_texas_gas",
    "youtube_charts": "youtube_charts",
    "data_center_counts": "data_center_counts",
}
NICHE_ORDER = (
    "carbon_arc",
    "spice_menu",
    "rotten_tomatoes",
    "ski_closings",
    "tsa_screenings",
    "hormuz_transits",
    "aaa_texas_gas",
    "youtube_charts",
    "data_center_counts",
)
NICHE_LABELS = {
    "carbon_arc": "Carbon Arc monthly vendor indexes",
    "spice_menu": "Spice Data menu prices",
    "rotten_tomatoes": "Rotten Tomatoes scores",
    "ski_closings": "Ski resort season closings",
    "tsa_screenings": "TSA passenger screenings",
    "hormuz_transits": "IMF PortWatch Hormuz transits",
    "aaa_texas_gas": "AAA Texas gas prices",
    "youtube_charts": "YouTube Charts daily views",
    "data_center_counts": "Data Center Map counts",
}
PRIMARY_NICHES = ("carbon_arc", "spice_menu", "rotten_tomatoes", "ski_closings")
BAND_LOW = 1000
BAND_HIGH = 9000
MIN_BEST_DEPTH_CONTRACTS = Decimal(10)
MIN_CAPACITY_USD = Decimal(250)
MAX_MEDIAN_SPREAD_CENTS = Decimal(10)
CROWDED_VOLUME_24H = Decimal(100000)
MAX_ATTEMPTS = 7


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n"


def load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def compact_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def save_immutable(payload: Any, directory: Path, prefix: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    stamp = compact_stamp()
    path = directory / f"{prefix}{stamp}.json"
    suffix = 1
    while path.exists():
        path = directory / f"{prefix}{stamp}_{suffix}.json"
        suffix += 1
    with path.open("x", encoding="utf-8") as handle:
        handle.write(canonical_json(payload))
    return path


def latest_niche_snapshot(directory: Path = SNAPSHOT_DIR) -> Path | None:
    matches = sorted(directory.glob(f"{SNAPSHOT_PREFIX}*.json"))
    return matches[-1] if matches else None


def dec(value: Any) -> Decimal:
    if value is None or value == "":
        return Decimal(0)
    return Decimal(str(value))


def q2(value: Decimal | int | None) -> str | None:
    if value is None:
        return None
    return str(Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN))


def cents(units: int | Decimal | None) -> str | None:
    if units is None:
        return None
    return q2(Decimal(units) / Decimal(100))


def micro_cents(micro: int | None) -> str | None:
    if micro is None:
        return None
    return str((Decimal(micro) / Decimal(10000)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN))


def median_decimal(values: Sequence[Decimal]) -> Decimal | None:
    if not values:
        return None
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2 == 1:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / Decimal(2)


def http_get(url: str, agent: str, accept: str, timeout: int = 60) -> tuple[int, str, str]:
    delay = 2.0
    last_status = 0
    for attempt in range(1, MAX_ATTEMPTS + 1):
        request = urllib.request.Request(url, headers={"User-Agent": agent, "Accept": accept})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body = response.read().decode("utf-8", errors="replace")
                return response.status, body, response.geturl()
        except urllib.error.HTTPError as error:
            last_status = error.code
            if error.code not in (429, 500, 502, 503, 504) or attempt == MAX_ATTEMPTS:
                try:
                    body = error.read().decode("utf-8", errors="replace")
                except Exception:
                    body = ""
                return error.code, body, url
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            last_status = 0
            if attempt == MAX_ATTEMPTS:
                return 0, "", url
        time.sleep(delay)
        delay *= 2
    return last_status, "", url


def kalshi_get(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    query = urllib.parse.urlencode(sorted((params or {}).items()))
    url = f"{BASE_URL}{path}" + (f"?{query}" if query else "")
    status, body, _ = http_get(url, USER_AGENT, "application/json")
    time.sleep(0.25)
    if status != 200:
        raise RuntimeError(f"kalshi request failed {status} {url}")
    return json.loads(body)


def kalshi_markets(params: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    cursor = ""
    while True:
        page_params = dict(params)
        page_params["limit"] = 1000
        if cursor:
            page_params["cursor"] = cursor
        page = kalshi_get("/markets", page_params)
        items.extend(page.get("markets") or [])
        cursor = page.get("cursor") or ""
        if not cursor:
            break
    return items


def niche_series_map() -> dict[str, str]:
    report = load_json(DISCOVERY_REPORT)
    mapping: dict[str, str] = {}
    for row in report["niche_audit"]["all_niche_candidates"]:
        niche = NICHE_OF_FAMILY.get(row["family"])
        if niche is not None:
            mapping[row["series_ticker"]] = niche
    for series in EXTRA_SERIES:
        mapping[series] = "rotten_tomatoes"
    return dict(sorted(mapping.items()))


def is_excluded_ticker(ticker: str) -> bool:
    return ticker.upper().startswith("KXMVE")


def parse_levels(raw: Iterable[Sequence[Any]] | None) -> list[tuple[int, Decimal]]:
    levels = []
    for price, size in raw or []:
        p = parse_price(price)
        if p is None:
            continue
        levels.append((p, parse_quantity(size)))
    levels.sort(key=lambda lv: lv[0])
    return levels


def book_metrics(ticker: str, raw: dict[str, Any] | None, fee_multiplier: Decimal) -> dict[str, Any]:
    book = {}
    if raw:
        book = raw.get("orderbook_fp") or raw.get("orderbook") or {}
    yes = parse_levels(book.get("yes_dollars"))
    no = parse_levels(book.get("no_dollars"))
    yes_bid = yes[-1][0] if yes and yes[-1][0] > 0 else None
    yes_bid_size = yes[-1][1] if yes_bid is not None else None
    no_bid = no[-1][0] if no and no[-1][0] > 0 else None
    no_bid_size = no[-1][1] if no_bid is not None else None
    yes_ask = None if no_bid is None else ONE_DOLLAR - no_bid
    no_ask = None if yes_bid is None else ONE_DOLLAR - yes_bid
    two_sided = yes_bid is not None and yes_ask is not None and yes_ask > yes_bid
    spread = (yes_ask - yes_bid) if two_sided else None
    mid = Decimal(yes_ask + yes_bid) / Decimal(2) if two_sided else None
    in_band = mid is not None and Decimal(BAND_LOW) <= mid <= Decimal(BAND_HIGH)
    yes_ask_usd = None if yes_ask is None else Decimal(yes_ask) * no_bid_size / Decimal(ONE_DOLLAR)
    no_ask_usd = None if no_ask is None else Decimal(no_ask) * yes_bid_size / Decimal(ONE_DOLLAR)
    yes_fee = None if yes_ask is None else taker_fee_micro("quadratic", fee_multiplier, 1, yes_ask)
    no_fee = None if no_ask is None else taker_fee_micro("quadratic", fee_multiplier, 1, no_ask)
    yes_depth_5c = Decimal(0)
    if yes_ask is not None:
        for price, size in no:
            if ONE_DOLLAR - price <= yes_ask + 500:
                yes_depth_5c += size
    no_depth_5c = Decimal(0)
    if no_ask is not None:
        for price, size in yes:
            if ONE_DOLLAR - price <= no_ask + 500:
                no_depth_5c += size
    return {
        "ticker": ticker,
        "yes_bid": yes_bid,
        "yes_bid_size": yes_bid_size,
        "yes_ask": yes_ask,
        "yes_ask_size": no_bid_size,
        "no_bid": no_bid,
        "no_ask": no_ask,
        "no_ask_size": yes_bid_size,
        "two_sided": two_sided,
        "in_band": in_band,
        "spread": spread,
        "mid": mid,
        "yes_ask_depth_usd": yes_ask_usd,
        "no_ask_depth_usd": no_ask_usd,
        "yes_taker_fee_micro": yes_fee,
        "no_taker_fee_micro": no_fee,
        "yes_depth_within_5c": yes_depth_5c,
        "no_depth_within_5c": no_depth_5c,
        "book_present": raw is not None,
    }
