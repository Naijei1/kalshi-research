import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from logger import JsonlLogger, compact_utc_stamp, utc_now_iso

BASE_URL = "https://api.elections.kalshi.com/trade-api/v2"
USER_AGENT = "kalshi-phase1-scanner/1.0"
MAX_ATTEMPTS = 6
TIMEOUT_SECONDS = 60


@dataclass(frozen=True)
class FetchStats:
    requests: int
    retries: int


class KalshiPublicClient:
    def __init__(self, logger: JsonlLogger, base_url: str = BASE_URL, pause_seconds: float = 0.12) -> None:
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
                self.logger.log("http_retry", url=url, status=error.code, attempt=attempt, sleep_seconds=delay)
            except (urllib.error.URLError, TimeoutError) as error:
                if attempt == MAX_ATTEMPTS:
                    self.logger.log("http_error", url=url, error=str(error), attempt=attempt)
                    raise
                self.retries += 1
                self.logger.log("http_retry", url=url, error=str(error), attempt=attempt, sleep_seconds=delay)
            time.sleep(delay)
            delay *= 2
        raise RuntimeError("unreachable")

    def get_series(self) -> list[dict[str, Any]]:
        return list(self.get("/series").get("series") or [])

    def get_open_events(self) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        cursor = ""
        pages = 0
        while True:
            params: dict[str, Any] = {"limit": 200, "status": "open", "with_nested_markets": "true"}
            if cursor:
                params["cursor"] = cursor
            page = self.get("/events", params)
            events.extend(page.get("events") or [])
            pages += 1
            cursor = page.get("cursor") or ""
            if not cursor:
                break
        self.logger.log("events_fetched", pages=pages, events=len(events))
        return events

    def get_orderbook(self, ticker: str) -> dict[str, Any]:
        return self.get(f"/markets/{urllib.parse.quote(ticker, safe='')}/orderbook")


def fetch_snapshot(client: KalshiPublicClient, tickers: list[str], snapshot_dir: Path, base: dict[str, Any]) -> dict[str, Any]:
    orderbooks: dict[str, Any] = {}
    for ticker in sorted(tickers):
        orderbooks[ticker] = client.get_orderbook(ticker)
    snapshot = dict(base)
    snapshot["orderbooks"] = orderbooks
    snapshot["orderbook_tickers"] = sorted(tickers)
    return snapshot


def save_snapshot(snapshot: dict[str, Any], snapshot_dir: Path) -> Path:
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    stamp = compact_utc_stamp()
    path = snapshot_dir / f"snapshot_{stamp}.json"
    suffix = 1
    while path.exists():
        path = snapshot_dir / f"snapshot_{stamp}_{suffix}.json"
        suffix += 1
    with path.open("x", encoding="utf-8") as handle:
        handle.write(json.dumps(snapshot, sort_keys=True, separators=(",", ":")))
    return path


def load_snapshot(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def new_snapshot_base(base_url: str) -> dict[str, Any]:
    return {"schema_version": 1, "base_url": base_url, "fetched_at_utc": utc_now_iso()}
