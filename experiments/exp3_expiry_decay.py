from typing import Any

from common import mean_decimal, ratio_str, units_to_cents_str
from dataset import HOUR, last_trade_at_or_before
from strategies import buy_no_pnl, buy_yes_pnl, summarize_trades

HORIZONS = (
    ("72h", 72 * HOUR),
    ("24h", 24 * HOUR),
    ("6h", 6 * HOUR),
    ("1h", 1 * HOUR),
    ("10m", 600),
)
LONGSHOT_HIGH = 1000
FAVORITE_LOW = 9000


def price_at_horizon(row: dict[str, Any], seconds: int) -> int | None:
    trade = last_trade_at_or_before(row["trades"], row["close_ts"] - seconds)
    return None if trade is None else int(trade[1])


def horizon_stats(dataset: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for name, seconds in HORIZONS:
        priced = []
        for row in dataset:
            p = price_at_horizon(row, seconds)
            if p is not None:
                priced.append((row, p))
        n = len(priced)
        if n == 0:
            out.append({"horizon": name, "markets": 0})
            continue
        brier = sum(((p - r["yes"] * 10000) / 10000) ** 2 for r, p in priced) / n
        extremity = mean_decimal([abs(2 * p - 10000) for _, p in priced])
        confident = [(r, p) for r, p in priced if p <= 2000 or p >= 8000]
        confident_correct = sum(1 for r, p in confident if (p >= 8000) == (r["yes"] == 1))
        fav = []
        lng = []
        for r, p in priced:
            if p >= FAVORITE_LOW and p < 9901:
                gross, net = buy_yes_pnl(p, r["yes"], r["fee"], maker=False)
                fav.append({"ticker": r["ticker"], "close_ts": r["close_ts"], "gross": gross, "net": net})
            if 100 <= p < LONGSHOT_HIGH:
                gross, net = buy_no_pnl(p, r["yes"], r["fee"], maker=False)
                lng.append({"ticker": r["ticker"], "close_ts": r["close_ts"], "gross": gross, "net": net})
        buckets = []
        for label, low, high in (("1-10c", 100, 1000), ("10-30c", 1000, 3000), ("30-70c", 3000, 7000), ("70-90c", 7000, 9000), ("90-99c", 9000, 9901)):
            members = [(r, p) for r, p in priced if low <= p < high]
            buckets.append(
                {
                    "bucket": label,
                    "markets": len(members),
                    "mean_implied_cents": units_to_cents_str(mean_decimal([p for _, p in members])),
                    "realized_yes_rate": None if not members else ratio_str(sum(r["yes"] for r, _ in members), len(members)),
                }
            )
        out.append(
            {
                "horizon": name,
                "markets": n,
                "brier_score": str(round(brier, 4)),
                "mean_extremity_cents": units_to_cents_str(extremity / 2),
                "confident_markets": len(confident),
                "confident_accuracy": None if not confident else ratio_str(confident_correct, len(confident)),
                "buy_yes_favorites_90_99c_taker": summarize_trades(fav),
                "buy_no_longshots_1_10c_taker": summarize_trades(lng),
                "buckets": buckets,
            }
        )
    return out


def drift_between(dataset: list[dict[str, Any]], start_seconds: int, end_seconds: int) -> dict[str, Any]:
    toward = 0
    away = 0
    unchanged = 0
    moves_toward = []
    follow = []
    for row in dataset:
        p0 = price_at_horizon(row, start_seconds)
        p1 = price_at_horizon(row, end_seconds)
        if p0 is None or p1 is None:
            continue
        outcome = row["yes"] * 10000
        d0 = abs(p0 - outcome)
        d1 = abs(p1 - outcome)
        if d1 < d0:
            toward += 1
        elif d1 > d0:
            away += 1
        else:
            unchanged += 1
        signed = (p1 - p0) if outcome == 10000 else (p0 - p1)
        moves_toward.append(signed)
        if p1 != p0 and 100 < p1 < 9900:
            if p1 > p0:
                gross, net = buy_yes_pnl(p1, row["yes"], row["fee"], maker=False)
            else:
                gross, net = buy_no_pnl(p1, row["yes"], row["fee"], maker=False)
            follow.append({"ticker": row["ticker"], "close_ts": row["close_ts"], "gross": gross, "net": net})
    total = toward + away + unchanged
    return {
        "markets": total,
        "moved_toward_outcome": toward,
        "moved_away_from_outcome": away,
        "unchanged": unchanged,
        "toward_share_of_moves": None if toward + away == 0 else ratio_str(toward, toward + away),
        "mean_move_toward_outcome_cents": units_to_cents_str(mean_decimal(moves_toward)),
        "follow_late_move_to_settlement_taker": summarize_trades(follow),
    }


def run(dataset: list[dict[str, Any]]) -> dict[str, Any]:
    horizons = horizon_stats(dataset)
    examples = []
    for row in sorted(dataset, key=lambda r: r["ticker"]):
        p72 = price_at_horizon(row, 72 * HOUR)
        p1 = price_at_horizon(row, HOUR)
        if p72 is None or p1 is None:
            continue
        if abs(p1 - p72) >= 3000 and len(examples) < 8:
            examples.append(
                {
                    "ticker": row["ticker"],
                    "category": row["category"],
                    "price_72h_cents": units_to_cents_str(p72),
                    "price_1h_cents": units_to_cents_str(p1),
                    "result": row["result"],
                }
            )
    return {
        "experiment": "exp3_expiry_decay",
        "title": "Near-expiry clock decay and resolution lag",
        "sample_markets_with_tapes": len(dataset),
        "horizons": horizons,
        "drift_72h_to_1h": drift_between(dataset, 72 * HOUR, HOUR),
        "drift_24h_to_1h": drift_between(dataset, 24 * HOUR, HOUR),
        "drift_6h_to_10m": drift_between(dataset, 6 * HOUR, 600),
        "large_move_examples": examples,
    }
