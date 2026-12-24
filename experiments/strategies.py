from typing import Any

from common import ONE_DOLLAR, FeeModel, ratio_str, units_to_cents_str


def buy_yes_pnl(price: int, yes: int, fee: FeeModel, maker: bool) -> tuple[int, int]:
    gross = (ONE_DOLLAR if yes == 1 else 0) - price
    cost = fee.maker_units(price) if maker else fee.taker_units(price)
    return gross, gross - cost


def buy_no_pnl(yes_price: int, yes: int, fee: FeeModel, maker: bool) -> tuple[int, int]:
    no_price = ONE_DOLLAR - yes_price
    gross = (ONE_DOLLAR if yes == 0 else 0) - no_price
    cost = fee.maker_units(no_price) if maker else fee.taker_units(no_price)
    return gross, gross - cost


def longest_loss_streak(trades: list[dict[str, Any]], key: str = "net") -> int:
    ordered = sorted(trades, key=lambda t: (t["close_ts"], t["ticker"]))
    best = 0
    current = 0
    for t in ordered:
        if t[key] < 0:
            current += 1
            best = max(best, current)
        else:
            current = 0
    return best


def max_drawdown(trades: list[dict[str, Any]], key: str = "net") -> int:
    ordered = sorted(trades, key=lambda t: (t["close_ts"], t["ticker"]))
    equity = 0
    peak = 0
    worst = 0
    for t in ordered:
        equity += t[key]
        peak = max(peak, equity)
        worst = min(worst, equity - peak)
    return worst


def summarize_trades(trades: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(trades)
    if n == 0:
        return {
            "trades": 0,
            "wins": 0,
            "win_rate": None,
            "gross_ev_cents": None,
            "net_ev_cents": None,
            "gross_total_cents": "0.00",
            "net_total_cents": "0.00",
            "worst_loss_streak": 0,
            "max_drawdown_cents": "0.00",
            "worst_single_net_cents": None,
        }
    wins = sum(1 for t in trades if t["gross"] > 0)
    gross_total = sum(t["gross"] for t in trades)
    net_total = sum(t["net"] for t in trades)
    return {
        "trades": n,
        "wins": wins,
        "win_rate": ratio_str(wins, n),
        "gross_ev_cents": units_to_cents_str(gross_total / n),
        "net_ev_cents": units_to_cents_str(net_total / n),
        "gross_total_cents": units_to_cents_str(gross_total),
        "net_total_cents": units_to_cents_str(net_total),
        "worst_loss_streak": longest_loss_streak(trades),
        "max_drawdown_cents": units_to_cents_str(max_drawdown(trades)),
        "worst_single_net_cents": units_to_cents_str(min(t["net"] for t in trades)),
    }
