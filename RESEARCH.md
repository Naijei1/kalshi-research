# Why Kalshi Longshot-Bias Harvesting Fails Execution

A quantitative note on non-sports Kalshi contracts. Sports markets and multivariate event contracts (KXMVE) are excluded throughout. Every figure below is taken from saved reports, the forward shadow ledgers, the Lean 4 artifact, or the 25 December 2026 evidence packet. Derived bounds that are not stored in those files are recomputed here from the stored counts and labeled as such.

## Abstract

A tape-price backtest of buying No on non-sports contracts whose Yes reference price is between 1¢ and 10¢ looks like a longshot-bias harvest. On 179 settled trades the No side won 178 times, mean net PnL was +2.412¢ per contract, and the event-clustered one-sided p-value was 1.87×10⁻⁵ (Holm-adjusted 0.000412 across 29 tests). That entry price is the last non-block trade at the reference time, not the executable No ask.

Forward order books break the result. Across 180 unique Penny-No shadow signals logged from 01:26 to 07:53 ET on 25 December 2026, only 40 (22.2%) had an executable No ask, and the median of those asks was 99¢. At a 99¢ taker price the break-even No probability is 99.07%, and Lean 4 proves that 107 winning contracts are required to recover one loss. The one-sided 95% Clopper-Pearson lower bound on the tape win rate is 97.377%, already below that break-even. At the same bound and a 99¢ all-in cost, Kelly is −1.820, and mean EV on the 40 live executable asks is −1.157¢. The two-sided 95% lower bound is 96.927%, which is also below the tape-price break-even of 97.01%.

Mentions short-Yes, cross-event structural arbitrage, and eight niche families do not supply a replacement edge. Carbon Arc monthly vendor indexes remain a watch item only: October–November settlement was already tightly calibrated, and December holiday drift is unobserved. No shadow settlement has been scored. The conclusion is negative for live capital: the tape edge is not an executable edge.

## 1. Data and design

The settled universe used for the tape studies contains 165,875 non-sports markets. Settled last prices are not usable as pre-settlement entry prices: 80.63% of last prices sit at or below 3¢ or at or above 97¢, and 91.68% agree with the final outcome. Entry prices therefore come from trade tapes. The reference rule is the last non-block trade at or before close minus 24 hours, or close minus half the market lifetime when that lifetime is under 48 hours (minimum 1 hour).

Penny-No (Experiment 1) buys No when that Yes reference price is at least 1¢ and under 10¢, and holds to settlement. Mentions short-Yes (Experiment 5) buys No on mid-range Mentions contracts. Both tape studies charge the taker fee.

The forward recorder is separate. It logs live books under frozen rule hashes and does not place orders. Version 1.0.0 wrote 180 Penny-No signal rows. Version 1.1.0 wrote 60 further Penny-No rows and 60 Mentions rows. The Penny-No rows cover 180 unique tickers. One ticker, `KXPERFORM-NFLXMAS26-BRU`, had an executable No ask of 99¢ at 01:26 ET and no executable No ask at 07:54 ET. Taking the first observation of each ticker reproduces the packet count of 40 executable asks. Neither ledger contains a settlement record.

## 2. What the tape shows

| Quantity | Penny-No tape, taker |
| --- | ---: |
| Trades | 179 |
| No wins / Yes losses | 178 / 1 |
| Win rate | 99.44% |
| Mean net | +2.412¢ |
| Median net | +1.86¢ |
| Total net | +431.72¢ |
| Mean No entry | 96.82¢ |
| Average win / average loss | +2.966¢ / −96.27¢ |
| Break-even win rate | 97.01% |
| Events / series | 160 / 137 |
| Trade bootstrap 95% CI | [1.092, 3.232]¢ |
| Event-cluster bootstrap 95% CI | [1.081, 3.250]¢ |

The only loss is `KXHIGHDEN-26DEC05-T37` (Climate and Weather), reference Yes 4¢, net −96.27¢. Non-weather trades are 166 with 0 losses and mean +2.967¢. Weather trades are 13 with 1 loss and mean −4.677¢. By month: October n=8 mean +2.911¢; November n=47 mean +3.171¢; December n=124 mean +2.092¢, containing the one loss. The base tape alone is n=111, mean +1.916¢, bootstrap CI [−0.105, 3.15]¢, which includes zero. The later tape is n=68, mean +3.221¢, CI [2.657, 3.814]¢.

Event-clustered inference, with the G/(G−1) correction and a one-sided normal test: 160 event clusters, SE 0.585¢, t=4.123, p=1.87×10⁻⁵, CI [1.265, 3.558]¢. Clustering by series (137) gives p=1.85×10⁻⁵; clustering by close day (44) gives p=2.91×10⁻⁵. The event sign test is 159 positive events and 1 negative event, p=1.10×10⁻⁴⁶. That test is about sign, not dollars: one loss of 96.27¢ dominates many small wins.

This is evidence about tape prices. It is not evidence about the price a taker can lift.

## 3. Formal results in Lean 4

Artifact: `experiments/proof/KalshiFees.lean`. Compiler: Lean 4.37.1. The file compiles with exit code 0. Its only printed output is three `#print axioms` lines, not warnings. No other file sits in `experiments/proof/`.

Prices are integers in units of 0.0001 USD, so 9900 denotes 99¢. The fee function is

`takerFeeCenticents q = ceil(7 × q × (10000 − q) / 1,000,000)`,

matching `math_ops.taker_fee_micro` for multiplier 1 and one contract. All shadow Penny-No signals in the ledgers are fee type `quadratic` with multiplier 1.

**Expected value.** `ev_identity` states

p(10000 − q − fee) − (10000 − p)(q + fee) = 10000 p − 10000 (q + fee).

`positive_ev_iff` then gives: buying No has positive expected value if and only if q + fee < p. The break-even probability is therefore (q + fee) / 10000. The theorem depends on `propext`, `Classical.choice`, and `Quot.sound`.

**Exact taker fees, one contract, multiplier 1.**

| Price | Taker fee | Taker break-even No probability |
| --- | ---: | ---: |
| 99¢ | 0.07¢ | 99.07% |
| 98¢ | 0.14¢ | 98.14% |
| 97¢ | 0.21¢ | 97.21% |
| 95¢ | 0.34¢ | — |
| 90¢ | 0.63¢ | — |
| 59¢ | 1.70¢ | — |
| 50¢ | 1.75¢ | — |
| 1¢ | 0.07¢ | — |

On the ordinary quadratic schedule the maker fee is zero, so `maker_fee_zero_breakeven_is_price` gives maker break-even equal to the quoted price. The same fee code charges a maker fee on `quadratic_with_maker_fees` and `quadratic_with_combo_maker_fees`. The shadow Penny-No rows are ordinary quadratic, so the zero-maker-fee case is the one that applies to them.

The one-contract centicent rounding does not create a separate small-lot cliff at these prices. Recomputing `taker_fee_micro` at 97¢ gives a per-contract fee of 0.2100¢ on 1 contract and 0.2037¢ on 100 contracts. Break-even stays 97.21% on one contract.

**Recovery of one loss at 99¢ taker.** Win net = 0.93¢ and loss net = 99.07¢.

106 × 0.93¢ < 99.07¢ ≤ 107 × 0.93¢.

So 107 winning contracts are required to recover one loss. `wins_needed_per_loss_99c_lower` depends on no axioms. At 98¢ taker, 52 wins do not recover one loss and 53 do. As a maker at 99¢, 99 wins recover one 99¢ loss. The ratio 99.07 / 0.93 = 106.527.

**Ladders.** Sell the stricter Yes at bid bS and buy the looser Yes at ask aL. If the stricter contract is true, the payoff is bS − aL. If only the looser contract is true, the payoff is 10000 + (bS − aL). If neither is true, the payoff is bS − aL. The middle state is strictly better. `ladder_locked_iff_bid_covers_ask_and_fees` says the net locked profit is nonnegative if and only if aL + feeL + feeS ≤ bS.

**Partitions.** Buying every Yes locks a profit only if the listed set is exhaustive and the sum of Yes asks plus fees is below 10000. Buying every No locks at least N−1 dollars if at most one Yes can occur, and is an arbitrage if and only if the sum of No asks plus fees is below 10000 × (N − 1). Mutual exclusivity is not exhaustiveness: an unlisted outcome can settle every listed Yes as No.

**Kelly.** For a contract costing c and paying 1, f* = (p − c) / (1 − c). `kelly_fraction_sign_matches_edge` says that for c < 10000 the Kelly numerator has the sign of p − c: positive if and only if p > c, zero at p = c, and negative if and only if p < c. Sizing therefore flips sign exactly when the probability used for p falls through the all-in cost.

## 4. Tape price versus the live book

| Live Penny-No book, first observation per ticker | Value |
| --- | ---: |
| Unique tickers | 180 |
| Executable No ask | 40 (22.2%) |
| Non-weather executable | 38 of 152 |
| Median executable No ask | 99¢ |
| Ask counts | 94¢ × 1, 96¢ × 1, 97¢ × 6, 98¢ × 3, 99¢ × 29 |
| Median depth | 198 contracts |
| Depth below 10 contracts | 5 of 40 |
| Median spread | 5¢ |

If every executable signal wins, the median net win is 0.93¢ and the mean is 1.466¢. Capped profit if all 40 win: 10 contracts, $5.07 on $352.55 capital; 50 contracts, $22.88 on $1,671.35; 100 contracts, $42.86 on $3,246.88. The uncapped figure, $1,106.97, is outlier depth, not typical capacity. The shadow window is about 6.5 hours, and each run samples candidates, so a weekly dollar profit is not identified.

Transferring the tape win rate of 178/179 onto a 99¢ taker ask gives EV +0.371¢. The same realized rate on the 40 live executable asks gives mean EV +0.907¢. Those transfers assume the tape win rate is the live win rate at the executable ask. The book does not support that assumption: 140 of 180 signals had no executable No ask, and the asks that exist sit at 99¢ rather than at the tape mean No entry of 96.82¢.

At the one-sided Clopper-Pearson lower bound 0.97377 and a 99¢ taker cost, EV is −1.693¢ and Kelly is −1.820. The non-weather lower bound 0.98212 still gives EV −0.858¢ and Kelly −0.923 at 99¢. The event-level lower bound 0.97070 gives EV −2.000¢ and Kelly −2.151. On the 40 live asks, the trade-level lower bound gives mean EV −1.157¢, and only 8 of 40 asks remain positive. Those 8 are exactly the asks at or below 97¢.

Kelly at the backtest mean all-in cost of 97.0295¢ is +0.8119 at the realized win rate 0.99441, +0.1171 at the trade-level lower bound, +0.0135 at the event-level lower bound, and 0 at break-even 0.97029. At live prices the same trade-level lower bound gives Kelly −1.820 at 99¢, −0.410 at 98¢, and +0.060 at 97¢. The move from +0.81 to −1.82 is therefore a change of both the probability and the cost: realized tape win rate at the tape all-in cost, versus the lower confidence bound at the live 99¢ all-in cost.

Closed shadow tickers checked on the live API: 24. Sixteen weather markets were closed with an empty result. Eight politics markets were finalized No. Of those finalized markets, three had an executable No ask: `KXVHAPRPOTUS-26DEC25-B36.4` at 97¢, `KXVHAPRPOTUS-26DEC25-B36.7` at 99¢, and `KXVHAPRPOTUS-26DEC25-B37.3` at 99¢. Three unscored wins do not estimate the live loss rate.

## 5. Clopper-Pearson bounds

The stored one-sided 95% upper bound on the tape loss rate 1/179 is 0.0262265, so the No-win lower bound is 0.9737735. Non-weather 0/166 gives a win lower bound of 0.9821153. At the event level, 1 losing event out of 160 gives an event win lower bound of 0.9706955.

A one-sided 95% Clopper-Pearson lower bound is the lower end of a two-sided 90% interval. Recomputing the two-sided 95% lower bound from the same counts gives:

| Sample | One-sided 95% lower | Two-sided 95% lower |
| --- | ---: | ---: |
| 178/179 tape No wins | 97.377% | 96.927% |
| 166/166 non-weather | 98.212% | 97.802% |
| 159/160 events | 97.070% | 96.567% |
| 8/8, the ≤97¢ live asks | 68.766% | 63.058% |

The two-sided bound on 178/179, 96.927%, is below the tape break-even of 97.01% and below the 97¢ taker break-even of 97.21%. The one-sided bound, 97.377%, clears the tape break-even and the 97¢ taker break-even, and fails the 99¢ taker break-even of 99.07%.

The ≤97¢ subset cannot inherit the 178/179 bound. It is a conditioned live subset, and the cutoff was examined after the shadow books were seen. Even if all 8 of those asks won, the one-sided lower bound would be 68.766%. A zero-loss one-sided 95% lower bound reaches 97.21% only after 106 consecutive wins, and reaches 99.07% only after 321 consecutive wins. The two-sided zero-loss bound reaches 97.21% after 131 consecutive wins. At the observed rate of 8 asks at or below 97¢ per 180 signals, 106 such wins correspond to about 2,385 signals. That extrapolation is a sample-size calculation, not a forecast.

Clopper-Pearson treats trials as i.i.d. Penny-No losses can cluster by event, series, and resolution. The event-level bound is the stored correction for that dependence: 97.070% one-sided, below every taker break-even at 98¢ and 99¢.

One-sided binomial tail probabilities against the tape break-even: P(losses ≤ 1 | win rate = 0.9701) = 0.0285, and the non-weather P(0 losses | break-even) = 0.0065. These compare the tape with the tape-price break-even, not with 99.07%.

At the realized loss rate 1/179, the expected number of wins between losses is 178, above 107. At the one-sided upper loss rate 0.02623, the expected number of wins between losses is 37.1, below 107. If losses arrive independently at rate 1/179, the probability that the win streak before a loss is shorter than 107 is 0.451. That is a streak probability, not a bankroll ruin probability.

## 6. Passive resting orders and adverse selection

Eight unique Penny-No maker fills are logged, and none is scored. One is visibly adverse: `KXPERFORM-NFLXMAS26-SNO`, passive No bid 94¢, crossing trade No price 62¢. The other logged Penny-No fills printed 0¢ to 4¢ through the resting bid, and those markets were still open.

A resting No bid is filled by a seller of No, equivalently a buyer of Yes. The unconditional tape probability P(No) is not the fill-conditioned probability. With a base rate π = P(Yes) and likelihood ratio

L = P(fill | Yes) / P(fill | No),

Bayes' rule gives

P(Yes | fill) = L π / (L π + (1 − π)).

At a 97¢ maker price with zero maker fee, a No win earns 3¢ and a No loss costs 97¢. Break-even is P(Yes | fill) ≤ 3%, which at π = 0.01 requires L ≤ 3.06. The table is a sensitivity calculation under that base rate. L is not estimated from the unscored fills.

| L = P(fill \| Yes) / P(fill \| No) | P(Yes \| fill) | EV per contract at 97¢ maker |
| ---: | ---: | ---: |
| 1.00 | 1.00% | +2.000¢ |
| 2.00 | 1.98% | +1.020¢ |
| 3.06 | 3.00% | +0.002¢ |
| 5.00 | 4.81% | −1.808¢ |
| 8.00 | 7.48% | −4.477¢ |
| 16.00 | 13.91% | −10.913¢ |
| 20.00 | 16.81% | −13.807¢ |

If Yes reversals fill the resting bid much more often than quiet No outcomes, the fill-conditioned Yes probability rises through 3% and the resting 97¢ No bid has negative EV. The eight asks at or below 97¢ are also the asks where the displayed book already prices Yes at 3¢ or more, which is the selection problem: those quotes are not a random draw from the tape.

## 7. Multiple testing across 29 tests

The reconstructed family has 29 one-sided clustered PnL tests. Horizons and launch slices are separate tests, so the family is larger than the original experiment list.

Penny-No at scale survives: n=179, mean +2.412¢, clustered p=1.87×10⁻⁵, Holm 0.000412, BH 0.0000679. The price basis is the tape, not the executable ask.

The earlier Penny-No tape does not survive Holm: n=111, mean +1.916¢, clustered p=0.0186, Holm 0.335, BH 0.0449.

Mentions mid-range does not survive: n=147, mean +4.468¢, clustered p=0.167, Holm 1, BH 0.270.

Overnight fade of a 10-trade shock does not survive Holm: n=483, mean +2.065¢, clustered p=0.00580, Holm 0.110, BH 0.0153.

Several launch slices on VWAP prints survive Holm, including count-split mid longshot fade (n=175, mean +5.456¢) and count-split late favorite (n=279, mean +2.718¢). Those prints are the contract-weighted average Yes trade price within a life phase, not an executable ask. Early launch longshot fades do not survive. Fading an early spike is negative: count-split mean −19.391¢, time-split mean −14.769¢. A Holm survivor on a VWAP print is not an executable launch edge.

## 8. Mentions short-Yes

Tape, mid-range, buy No: n=147, No wins 75, win rate 51.02%, mean net +4.468¢, median +18.88¢, mean No entry 45.04¢, break-even win rate 45.74%. Trade bootstrap CI [−2.902, 11.702]¢. Event-cluster bootstrap CI [−4.688, 13.094]¢ across 46 events. One-sided Clopper-Pearson lower bound on the No win rate: 43.93%, below break-even 45.74%. Event-clustered SE 4.633¢, t=0.965, p=0.1674, CI [−4.611, 13.548]¢. Close-day clusters: 15, p=0.2074. Event sign test: 26 positive and 20 negative, p=0.2307. Dropping December leaves mean +1.04¢. November alone is −6.138¢. The maker version has mean +5.980¢ and bootstrap CI [−1.388, 13.218]¢.

Live v1.1 books: 60 signals, all with an executable No ask. Median No ask 59¢, median depth 100 contracts, median spread 8¢. The median executable No ask is 4.0¢ worse than 100 minus the Yes mid. 21 of 60 spreads are at least 10¢. Earnings-call subset: 40 signals, 6 events. SEC press subset: 20 signals, 1 event, median depth 16.6. Four maker fills, all on `KXSECPRESSMENTION-27FEB01`, are unscored.

Liquidity is not the objection here. The clustered interval includes zero, the lower win-rate bound is below break-even, and the test fails Holm and BH.

## 9. Cross-event structural arbitrage

Live open events fetched at 10:50 ET: 16,909 events and 149,167 markets. Non-sports events scanned: 11,835. Ladder pairs checked: 126,609. Quote inversions: 2,005. Executable crosses: 5. Positive after taker fees: 2.

Both survivors are on `KXGOVTCUTS-28`, capacity 1 contract:

| Pair | Gross | Fees | Net | Capacity |
| --- | ---: | ---: | ---: | ---: |
| Sell `KXGOVTCUTS-28-1000` Yes at 2.2¢, buy `KXGOVTCUTS-28-250` Yes at 1.3¢ | 0.9¢ | 0.25¢ | +0.65¢ | 1 |
| Sell `KXGOVTCUTS-28-500` Yes at 2.0¢, buy `KXGOVTCUTS-28-250` Yes at 1.3¢ | 0.7¢ | 0.23¢ | +0.47¢ | 1 |
| `KXGOVTCUTS-28-1000` versus 500 | 0.10¢ | 0.31¢ | −0.21¢ | — |
| `KXNEWSOMRUN-28-27APR01` bid 68¢ versus May ask 67¢ | 1¢ | 3.08¢ | −2.08¢ | — |
| `KXZECMINMON-ZEC-26DEC31-57000` bid 11¢ versus 58000 ask 10¢ | — | — | −0.32¢ | — |

Partitions: 7,628 mutually exclusive non-sports events with Yes asks. Yes baskets with sum of asks below $1: 224 gross, 112 still positive after fees. These are not locked, because mutual exclusivity means at most one Yes, not that a listed outcome must win. `KXNEWROLEX-27JAN` has a Yes-ask sum of 14¢, and the rules can resolve every market No if the contest is not held. No baskets with sum of No asks below N−1 dollars: 21 gross, 0 positive after fees. The best are `KXTSLAEARN-Q42026` at −0.01¢ and `KXAMZNEARN-Q42026` at −0.02¢.

The two positive crosses are one contract each and under one cent. This is not a scalable arbitrage.

## 10. Carbon Arc and eight niche families

Carbon Arc settled history pulled at 10:48 ET: 1,201 markets, 105 events, 67 series, October 2026 (38 events) and November 2026 (67 events). No December month had settled. Results: 644 No, 557 Yes.

Pre-settlement calibration from hourly candles: at close minus 168 hours, 1,123 of 1,164 markets were two-sided, median spread 1¢, Brier score of the mid 0.03819. At close minus 72 hours the Brier score is 0.03212 with a 1¢ median spread. The implied median versus the final, at month-end minus 7 days, has median absolute error 0.898 index points across 102 events.

The morning niche snapshot passed 11 series through the series-level liquidity gate, with band capacity $264,560.41. The family-level gate failed because the median band spread was 17¢. On the 10:55 ET books, only 5 series still passed: `KXAMZNCC`, `KXANFCC`, `KXCELSIUSPOS`, `KXCMGCC`, `KXTEMUCC`, with band best-level capacity $154,681.49.

December month-to-date gaps are one-directional by family: card spend median implied minus month-to-date +3.32, share of series with implied above month-to-date 1.00; POS +4.19, share 1.00; foot traffic −3.04, share 0.05. That pattern is what priced drift looks like. December is a holiday month and is outside the settled sample. The prototype verdict is WATCH, not an edge.

| Family | Median band spread | Gate | Verdict | Reason recorded |
| --- | ---: | --- | --- | --- |
| Carbon Arc monthly vendor indexes | 17¢ | family gate failed | WATCH | daily month-to-date feed exists, but the gap looks like priced drift |
| Spice Data menu prices | 9¢ | failed depth | KILL | completed months only; thin band depth |
| Rotten Tomatoes scores | 1¢ | passed | KILL | crowded; ladders sit near the live public score |
| Ski resort season closings | 10¢ | passed | KILL | resort pages errored; 24h volume 2 contracts |
| TSA passenger screenings | 8¢ | failed depth | KILL | depth gate; target day not yet published |
| IMF PortWatch Hormuz transits | 8.40¢ | passed | KILL | public data; near strikes at 1–2¢ |
| AAA Texas gas prices | 18¢ | failed capacity, depth, spread | KILL | 1–2 contract clips |
| YouTube Charts daily views | 37¢ | failed depth and spread | KILL | chart values not readable; wide or one-sided quotes |
| Data Center Map counts | 8¢ | passed | KILL | source returned HTTP 429; year-end resolution |

Eight families are killed. Carbon Arc is the only watch. None of the killed families has both a demonstrated edge and usable near-touch capacity.

## 11. Conclusion

The claim the tape supports is narrow: on the last non-block trade, non-sports longshot Yes contracts in this sample settled No more often than that tape price implied, with one loss in 179 trades, and the scale test survives Holm correction.

The claim the tape does not support is execution. Live executable No asks are missing on 140 of 180 shadow signals and cluster at 99¢ when present. At that price, break-even is 99.07% and one loss consumes 107 wins. The tape's one-sided lower bound is 97.377%, and the two-sided lower bound is 96.927%. Under the one-sided bound at 99¢, Kelly is negative and the live executable subset has mean EV −1.157¢. Resting bids replace the ask problem with a fill-conditioned probability that the ledger has not yet measured.

Mentions, structural crosses, and the niche screen do not reverse that conclusion. Shadow logging can continue at zero capital. It cannot be read as a live edge until fill-conditioned settlements exist, and the settlements recorded so far do not estimate that quantity.

## 12. Reproducibility

From `/workspace/kalshi-bot`:

```bash
~/.elan/bin/lean experiments/proof/KalshiFees.lean
python3 -m unittest discover -s tests
```

The Lean command exits 0. The unit suite is 156 tests.

Inputs:

- `experiments/proof/KalshiFees.lean`
- `reports/round2_exp1_scale.json`, `reports/round2_exp5_mentions_scale.json`, `reports/niches_prototype.json`
- `logs/shadow_ledger.jsonl`, `logs/shadow_ledger_v1_1.jsonl`
- Evidence packet `/tmp/proof/doubter_brief.md`, with the 29-test adjustments in `/tmp/proof/multi.json`

Two-sided Clopper-Pearson bounds, the zero-loss sample sizes, and the adverse-selection table are recomputed from the stored counts and the fee identity. They are not separate stored outputs.
