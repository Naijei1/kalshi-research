import json
from decimal import Decimal
from typing import Any

from common import ONE_DOLLAR, FeeModel, units_to_cents_str

DISLOCATION_THRESHOLD = 300
SPORTS_TAGS = ("Sports", "Esports", "Games")

PAIR_SPECS: tuple[dict[str, Any], ...] = (
    {"pair": "fed_jan_cut_gt25", "topic": "Fed", "pm_event": "Fed Decision in January?", "pm_group": "50+ bps decrease", "kalshi": "KXFEDDECISION-27JAN-C26", "basis": "same"},
    {"pair": "fed_jan_cut25", "topic": "Fed", "pm_event": "Fed Decision in January?", "pm_group": "25 bps decrease", "kalshi": "KXFEDDECISION-27JAN-C25", "basis": "same"},
    {"pair": "fed_jan_hold", "topic": "Fed", "pm_event": "Fed Decision in January?", "pm_group": "No change", "kalshi": "KXFEDDECISION-27JAN-H0", "basis": "same"},
    {"pair": "fed_jan_hike25", "topic": "Fed", "pm_event": "Fed Decision in January?", "pm_group": "25 bps increase", "kalshi": "KXFEDDECISION-27JAN-H25", "basis": "same"},
    {"pair": "fed_jan_hike_gt25", "topic": "Fed", "pm_event": "Fed Decision in January?", "pm_group": "50+ bps increase", "kalshi": "KXFEDDECISION-27JAN-H26", "basis": "same"},
    {"pair": "fed_mar_hold", "topic": "Fed", "pm_event": "Fed Decision in March?", "pm_group": "No change", "kalshi": "KXFEDDECISION-27MAR-H0", "basis": "same"},
    {"pair": "fed_mar_hike25", "topic": "Fed", "pm_event": "Fed Decision in March?", "pm_group": "25 bps increase", "kalshi": "KXFEDDECISION-27MAR-H25", "basis": "same"},
    {"pair": "fed_jun_hold", "topic": "Fed", "pm_event": "Fed Decision in June?", "pm_group": "No change", "kalshi": "KXFEDDECISION-27JUN-H0", "basis": "same"},
    {"pair": "fed_jun_hike25", "topic": "Fed", "pm_event": "Fed Decision in June?", "pm_group": "25 bps increase", "kalshi": "KXFEDDECISION-27JUN-H25", "basis": "same"},
    {"pair": "cpi_dec_le_3_2", "topic": "CPI", "pm_event": "December Inflation US - Annual", "pm_group": "\u22643.2%", "kalshi_threshold_diff": ("KXCPIYOY-26DEC", None, "3.2"), "basis": "same"},
    {"pair": "cpi_dec_eq_3_3", "topic": "CPI", "pm_event": "December Inflation US - Annual", "pm_group": "3.3%", "kalshi_threshold_diff": ("KXCPIYOY-26DEC", "3.2", "3.3"), "basis": "same"},
    {"pair": "cpi_dec_eq_3_4", "topic": "CPI", "pm_event": "December Inflation US - Annual", "pm_group": "3.4%", "kalshi_threshold_diff": ("KXCPIYOY-26DEC", "3.3", "3.4"), "basis": "same"},
    {"pair": "cpi_dec_eq_3_5", "topic": "CPI", "pm_event": "December Inflation US - Annual", "pm_group": "3.5%", "kalshi_threshold_diff": ("KXCPIYOY-26DEC", "3.4", "3.5"), "basis": "same"},
    {"pair": "dem_nom_ossoff", "topic": "Politics", "pm_event": "Democratic Presidential Nominee 2028", "pm_group": "Jon Ossoff", "kalshi": "KXPRESNOMD-28-JOSS", "basis": "same"},
    {"pair": "dem_nom_newsom", "topic": "Politics", "pm_event": "Democratic Presidential Nominee 2028", "pm_group": "Gavin Newsom", "kalshi": "KXPRESNOMD-28-GN", "basis": "same"},
    {"pair": "dem_nom_buttigieg", "topic": "Politics", "pm_event": "Democratic Presidential Nominee 2028", "pm_group": "Pete Buttigieg", "kalshi": "KXPRESNOMD-28-PB", "basis": "same"},
    {"pair": "dem_nom_harris", "topic": "Politics", "pm_event": "Democratic Presidential Nominee 2028", "pm_group": "Kamala Harris", "kalshi": "KXPRESNOMD-28-KH", "basis": "same"},
    {"pair": "dem_nom_shapiro", "topic": "Politics", "pm_event": "Democratic Presidential Nominee 2028", "pm_group": "Josh Shapiro", "kalshi": "KXPRESNOMD-28-JS", "basis": "same"},
    {"pair": "dem_nom_pritzker", "topic": "Politics", "pm_event": "Democratic Presidential Nominee 2028", "pm_group": "J.B. Pritzker", "kalshi": "KXPRESNOMD-28-JBP", "basis": "same"},
    {"pair": "dem_nom_warnock", "topic": "Politics", "pm_event": "Democratic Presidential Nominee 2028", "pm_group": "Raphael Warnock", "kalshi": "KXPRESNOMD-28-RW", "basis": "same"},
    {"pair": "dem_nom_beshear", "topic": "Politics", "pm_event": "Democratic Presidential Nominee 2028", "pm_group": "Andy Beshear", "kalshi": "KXPRESNOMD-28-AB", "basis": "same"},
    {"pair": "dem_nom_moore", "topic": "Politics", "pm_event": "Democratic Presidential Nominee 2028", "pm_group": "Wes Moore", "kalshi": "KXPRESNOMD-28-WM", "basis": "same"},
    {"pair": "rep_nom_vance", "topic": "Politics", "pm_event": "Republican Presidential Nominee 2028", "pm_group": "J.D. Vance", "kalshi": "KXPRESNOMR-28-JDV", "basis": "same"},
    {"pair": "rep_nom_rubio", "topic": "Politics", "pm_event": "Republican Presidential Nominee 2028", "pm_group": "Marco Rubio", "kalshi": "KXPRESNOMR-28-MR", "basis": "same"},
    {"pair": "rep_nom_desantis", "topic": "Politics", "pm_event": "Republican Presidential Nominee 2028", "pm_group": "Ron DeSantis", "kalshi": "KXPRESNOMR-28-RDS", "basis": "same"},
    {"pair": "rep_nom_youngkin", "topic": "Politics", "pm_event": "Republican Presidential Nominee 2028", "pm_group": "Glenn Youngkin", "kalshi": "KXPRESNOMR-28-GY", "basis": "same"},
    {"pair": "rep_nom_trump", "topic": "Politics", "pm_event": "Republican Presidential Nominee 2028", "pm_group": "Donald Trump", "kalshi": "KXPRESNOMR-28-DJT", "basis": "same"},
    {"pair": "pres_2028_vance", "topic": "Politics", "pm_event": "Presidential Election Winner 2028", "pm_group": "JD Vance", "kalshi": "KXPRESPERSON-28-JVAN", "basis": "same"},
    {"pair": "pres_2028_newsom", "topic": "Politics", "pm_event": "Presidential Election Winner 2028", "pm_group": "Gavin Newsom", "kalshi": "KXPRESPERSON-28-GNEWS", "basis": "same"},
    {"pair": "pres_2028_rubio", "topic": "Politics", "pm_event": "Presidential Election Winner 2028", "pm_group": "Marco Rubio", "kalshi": "KXPRESPERSON-28-MRUB", "basis": "same"},
    {"pair": "pres_2028_ossoff", "topic": "Politics", "pm_event": "Presidential Election Winner 2028", "pm_group": "Jon Ossoff", "kalshi": "KXPRESPERSON-28-JOSS", "basis": "same"},
    {"pair": "french_pres_lepen", "topic": "Politics", "pm_event": "French Presidential Election Winner", "pm_group": "Marine Le Pen", "kalshi_name": ("KXFRENCHPRES-27", "Marine Le Pen"), "basis": "same"},
    {"pair": "french_pres_bardella", "topic": "Politics", "pm_event": "French Presidential Election Winner", "pm_group": "Jordan Bardella", "kalshi_name": ("KXFRENCHPRES-27", "Jordan Bardella"), "basis": "same"},
    {"pair": "french_pres_philippe", "topic": "Politics", "pm_event": "French Presidential Election Winner", "pm_group": "\u00c9douard Philippe", "kalshi_name": ("KXFRENCHPRES-27", "\u00c9douard Philippe"), "basis": "same"},
    {"pair": "french_pres_lisnard", "topic": "Politics", "pm_event": "French Presidential Election Winner", "pm_group": "David Lisnard", "kalshi_name": ("KXFRENCHPRES-27", "David Lisnard"), "basis": "same"},
    {"pair": "ai_best_openai", "topic": "Tech/AI", "pm_event": "Which company has best AI model end of 2026?", "pm_group": "OpenAI", "kalshi": "KXLLM1-26DEC31-OAI", "basis": "same"},
    {"pair": "ai_best_google", "topic": "Tech/AI", "pm_event": "Which company has best AI model end of 2026?", "pm_group": "Google", "kalshi": "KXLLM1-26DEC31-GOOG", "basis": "same"},
    {"pair": "ai_best_anthropic", "topic": "Tech/AI", "pm_event": "Which company has best AI model end of 2026?", "pm_group": "Anthropic", "kalshi": "KXLLM1-26DEC31-A", "basis": "same"},
    {"pair": "ai_best_xai", "topic": "Tech/AI", "pm_event": "Which company has best AI model end of 2026?", "pm_group": "xAI", "kalshi": "KXLLM1-26DEC31-XAI", "basis": "same"},
    {"pair": "trump_out_before_2027", "topic": "Politics", "pm_event": "Trump out as President before 2027?", "pm_group": "", "kalshi": "KXTRUMPOUT27-27-DJT", "basis": "same"},
    {"pair": "aliens_before_2027", "topic": "Science", "pm_event": "Will the US confirm that aliens exist by...?", "pm_group": "December 31", "kalshi": "KXALIENS-27", "basis": "same"},
    {"pair": "recession_2026", "topic": "Macro", "pm_event": "US recession by end of 2026?", "pm_group": "", "kalshi": "KXRECSSNBER-26", "basis": "definition_differs"},
    {"pair": "btc_dec25_above_48000", "topic": "Crypto", "pm_event": "Bitcoin above ___ on December 25?", "pm_group": "48,000", "kalshi": "KXBTCD-26DEC2517-T47999.99", "basis": "timing_and_source_differ"},
    {"pair": "btc_dec25_above_50000", "topic": "Crypto", "pm_event": "Bitcoin above ___ on December 25?", "pm_group": "50,000", "kalshi": "KXBTCD-26DEC2517-T49999.99", "basis": "timing_and_source_differ"},
    {"pair": "btc_dec25_above_52000", "topic": "Crypto", "pm_event": "Bitcoin above ___ on December 25?", "pm_group": "52,000", "kalshi": "KXBTCD-26DEC2517-T51999.99", "basis": "timing_and_source_differ"},
)


def to_units(value: Any) -> int | None:
    if value is None or value == "":
        return None
    scaled = Decimal(str(value)) * Decimal(10000)
    return int(scaled.quantize(Decimal(1)))


def parse_json_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, str) and value:
        try:
            parsed = json.loads(value)
        except ValueError:
            return []
        return parsed if isinstance(parsed, list) else []
    return []


def polymarket_events(external: dict[str, Any]) -> list[dict[str, Any]]:
    events = []
    for page in (external.get("polymarket") or {}).get("pages") or []:
        events.extend(page.get("events") or [])
    return events


def is_sports_event(event: dict[str, Any]) -> bool:
    return any(tag in SPORTS_TAGS for tag in event.get("tags") or [])


def find_pm_market(events: list[dict[str, Any]], event_title: str, group: str) -> dict[str, Any] | None:
    for event in events:
        if event.get("title") != event_title:
            continue
        for m in event.get("markets") or []:
            if m.get("closed"):
                continue
            if group == "":
                if len(event.get("markets") or []) == 1:
                    return m
                continue
            if m.get("groupItemTitle") == group:
                return m
    return None


def pm_yes_quote(market: dict[str, Any]) -> tuple[int | None, int | None]:
    outcomes = [str(o).lower() for o in parse_json_list(market.get("outcomes"))]
    if outcomes and outcomes[0] != "yes":
        return None, None
    return to_units(market.get("bestBid")), to_units(market.get("bestAsk"))


def kalshi_index(external: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out = {}
    for rows in (external.get("cross_venue_kalshi") or {}).values():
        for m in rows:
            out[m["ticker"]] = m
    return out


def threshold_market(external: dict[str, Any], event_ticker: str, strike: str) -> dict[str, Any] | None:
    rows = (external.get("cross_venue_kalshi") or {}).get(event_ticker) or []
    target = Decimal(strike)
    for m in rows:
        if m.get("strike_type") in ("greater", "greater_or_equal") and m.get("floor_strike") is not None:
            if Decimal(m["floor_strike"]) == target:
                return m
    return None


def named_market(external: dict[str, Any], event_ticker: str, name: str) -> dict[str, Any] | None:
    rows = (external.get("cross_venue_kalshi") or {}).get(event_ticker) or []
    for m in rows:
        if m.get("yes_sub_title") == name:
            return m
    return None


def mid(bid: int | None, ask: int | None) -> int | None:
    if bid is None or ask is None:
        return None
    return (bid + ask) // 2


def kalshi_quote_for_spec(spec: dict[str, Any], external: dict[str, Any]) -> dict[str, Any] | None:
    index = kalshi_index(external)
    if "kalshi" in spec:
        m = index.get(spec["kalshi"])
        if m is None:
            return None
        return {"label": m["ticker"], "bid": m["yes_bid"], "ask": m["yes_ask"], "status": m["status"]}
    if "kalshi_name" in spec:
        event_ticker, name = spec["kalshi_name"]
        m = named_market(external, event_ticker, name)
        if m is None:
            return None
        return {"label": m["ticker"], "bid": m["yes_bid"], "ask": m["yes_ask"], "status": m["status"]}
    if "kalshi_threshold_diff" in spec:
        event_ticker, lower, upper = spec["kalshi_threshold_diff"]
        upper_m = threshold_market(external, event_ticker, upper)
        if upper_m is None:
            return None
        if lower is None:
            if upper_m["yes_bid"] is None or upper_m["yes_ask"] is None:
                return None
            return {
                "label": f"NO on {upper_m['ticker']} (CPI <= {upper}%)",
                "bid": ONE_DOLLAR - upper_m["yes_ask"],
                "ask": ONE_DOLLAR - upper_m["yes_bid"],
                "status": upper_m["status"],
            }
        lower_m = threshold_market(external, event_ticker, lower)
        if lower_m is None or None in (lower_m["yes_bid"], lower_m["yes_ask"], upper_m["yes_bid"], upper_m["yes_ask"]):
            return None
        return {
            "label": f"{lower_m['ticker']} minus {upper_m['ticker']} (CPI in ({lower}%, {upper}%])",
            "bid": max(0, lower_m["yes_bid"] - upper_m["yes_ask"]),
            "ask": min(ONE_DOLLAR, lower_m["yes_ask"] - upper_m["yes_bid"]),
            "status": lower_m["status"],
        }
    return None


def evaluate_pair(spec: dict[str, Any], events: list[dict[str, Any]], external: dict[str, Any]) -> dict[str, Any]:
    pm = find_pm_market(events, spec["pm_event"], spec["pm_group"])
    kq = kalshi_quote_for_spec(spec, external)
    row: dict[str, Any] = {
        "pair": spec["pair"],
        "topic": spec["topic"],
        "basis": spec["basis"],
        "polymarket_event": spec["pm_event"],
        "polymarket_outcome": spec["pm_group"] or spec["pm_event"],
        "matched": pm is not None and kq is not None,
    }
    if pm is None or kq is None:
        row["missing"] = "polymarket" if pm is None else "kalshi"
        return row
    pm_bid, pm_ask = pm_yes_quote(pm)
    pm_mid = mid(pm_bid, pm_ask)
    k_bid, k_ask = kq["bid"], kq["ask"]
    k_mid = mid(k_bid, k_ask)
    row.update(
        {
            "polymarket_question": pm.get("question"),
            "polymarket_bid_cents": units_to_cents_str(pm_bid),
            "polymarket_ask_cents": units_to_cents_str(pm_ask),
            "polymarket_mid_cents": units_to_cents_str(pm_mid),
            "kalshi_contract": kq["label"],
            "kalshi_status": kq["status"],
            "kalshi_bid_cents": units_to_cents_str(k_bid),
            "kalshi_ask_cents": units_to_cents_str(k_ask),
            "kalshi_mid_cents": units_to_cents_str(k_mid),
        }
    )
    row["mid_gap_cents"] = None if pm_mid is None or k_mid is None else units_to_cents_str(pm_mid - k_mid)
    signal = None
    edge = None
    fee = None
    if pm_mid is not None and k_ask is not None and pm_mid - k_ask > 0 and (k_bid is None or pm_mid > k_bid):
        if k_mid is None or pm_mid > k_mid:
            signal = "buy_yes_on_kalshi"
            edge = pm_mid - k_ask
            fee = FeeModel.default().taker_units(k_ask)
    if pm_mid is not None and k_bid is not None and k_bid - pm_mid > 0:
        signal = "buy_no_on_kalshi"
        edge = k_bid - pm_mid
        fee = FeeModel.default().taker_units(ONE_DOLLAR - k_bid)
    row["oracle_signal"] = signal
    row["executable_edge_before_fee_cents"] = units_to_cents_str(edge)
    row["kalshi_taker_fee_cents"] = units_to_cents_str(fee)
    row["executable_edge_after_fee_cents"] = None if edge is None or fee is None else units_to_cents_str(edge - fee)
    row["dislocation_3c_plus"] = bool(
        spec["basis"] == "same" and edge is not None and fee is not None and edge - fee >= DISLOCATION_THRESHOLD
    )
    row["_abs_gap"] = 0 if pm_mid is None or k_mid is None else abs(pm_mid - k_mid)
    row["_net_edge"] = None if edge is None or fee is None else edge - fee
    return row


def run(external: dict[str, Any], live_snapshot_name: str) -> dict[str, Any]:
    events = polymarket_events(external)
    non_sports = [e for e in events if not is_sports_event(e)]
    rows = [evaluate_pair(spec, events, external) for spec in PAIR_SPECS]
    matched = [r for r in rows if r["matched"]]
    same = [r for r in matched if r["basis"] == "same"]
    flagged = [r for r in same if r["dislocation_3c_plus"]]
    gaps = [r["_abs_gap"] for r in same]
    net_edges = [r["_net_edge"] for r in same if r["_net_edge"] is not None]
    for r in rows:
        r.pop("_abs_gap", None)
        r.pop("_net_edge", None)
    same_sorted = sorted(same, key=lambda r: (-(r["_sort"] if "_sort" in r else 0), r["pair"]))
    topic_summary = []
    for topic in sorted({r["topic"] for r in same}):
        group = [r for r in same if r["topic"] == topic]
        abs_gaps = []
        for r in group:
            if r["mid_gap_cents"] is not None:
                abs_gaps.append(abs(Decimal(r["mid_gap_cents"])))
        topic_summary.append(
            {
                "topic": topic,
                "pairs": len(group),
                "mean_abs_mid_gap_cents": None if not abs_gaps else str((sum(abs_gaps, Decimal(0)) / Decimal(len(abs_gaps))).quantize(Decimal("0.01"))),
                "max_abs_mid_gap_cents": None if not abs_gaps else str(max(abs_gaps)),
                "dislocations_3c_plus_after_fee": sum(1 for r in group if r["dislocation_3c_plus"]),
            }
        )
    return {
        "experiment": "exp6_cross_venue",
        "title": "Kalshi vs Polymarket cross-venue dislocation scanner",
        "polymarket_events_fetched": len(events),
        "polymarket_non_sports_events": len(non_sports),
        "polymarket_pages": len((external.get("polymarket") or {}).get("pages") or []),
        "kalshi_quote_source": "fresh Kalshi quotes for matched events fetched alongside Polymarket in the Round 2 external snapshot",
        "kalshi_quotes_fetched_at_utc": external.get("cross_venue_kalshi_fetched_at_utc"),
        "external_snapshot_fetched_at_utc": external.get("fetched_at_utc"),
        "phase1_live_snapshot_not_used_for_quotes": live_snapshot_name,
        "pair_specs": len(PAIR_SPECS),
        "pairs_matched": len(matched),
        "pairs_same_basis": len(same),
        "pairs_basis_differs": len(matched) - len(same),
        "unmatched_pairs": [r["pair"] for r in rows if not r["matched"]],
        "mean_abs_mid_gap_same_basis_cents": None if not gaps else units_to_cents_str(Decimal(sum(gaps)) / Decimal(len(gaps))),
        "max_abs_mid_gap_same_basis_cents": None if not gaps else units_to_cents_str(max(gaps)),
        "best_executable_edge_after_fee_cents": None if not net_edges else units_to_cents_str(max(net_edges)),
        "dislocations_3c_plus_after_fee": len(flagged),
        "by_topic": topic_summary,
        "pairs": rows,
        "notes": [
            "Polymarket is treated as an external pricing oracle; a signal means Polymarket mid sits outside the Kalshi bid/ask, and the edge is measured to the executable Kalshi quote after the Kalshi taker fee",
            "CPI bracket pairs are synthesized from adjacent Kalshi threshold strikes, so their bid/ask is conservative",
            "pairs marked definition_differs or timing_and_source_differ are shown for transparency and never counted as dislocations",
        ],
    }
