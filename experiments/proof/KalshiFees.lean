import Std

def ceilDiv (a b : Nat) : Nat := (a + b - 1) / b

def takerFeeCenticents (q : Nat) : Nat := ceilDiv (7 * q * (10000 - q)) 1000000

def evNo (p q fee : Int) : Int := p * 10000 - q * 10000 - fee * 10000

theorem ev_identity (p q fee : Int) :
    p * (10000 - q - fee) - (10000 - p) * (q + fee) = 10000 * p - 10000 * (q + fee) := by
  simp [Int.mul_sub, Int.sub_mul, Int.mul_add]
  omega

theorem positive_ev_iff (p q fee : Int) :
    0 < p * (10000 - q - fee) - (10000 - p) * (q + fee) ↔ q + fee < p := by
  rw [ev_identity]
  omega

theorem taker_fee_at_99c : takerFeeCenticents 9900 = 7 := by decide
theorem taker_fee_at_98c : takerFeeCenticents 9800 = 14 := by decide
theorem taker_fee_at_97c : takerFeeCenticents 9700 = 21 := by decide
theorem taker_fee_at_95c : takerFeeCenticents 9500 = 34 := by decide
theorem taker_fee_at_90c : takerFeeCenticents 9000 = 63 := by decide
theorem taker_fee_at_50c : takerFeeCenticents 5000 = 175 := by decide
theorem taker_fee_at_59c : takerFeeCenticents 5900 = 170 := by decide
theorem taker_fee_at_1c : takerFeeCenticents 100 = 7 := by decide

theorem breakeven_no_at_99c_taker : 9900 + takerFeeCenticents 9900 = 9907 := by decide
theorem breakeven_no_at_98c_taker : 9800 + takerFeeCenticents 9800 = 9814 := by decide
theorem breakeven_no_at_97c_taker : 9700 + takerFeeCenticents 9700 = 9721 := by decide

def winNet99 : Int := 10000 - 9900 - 7
def lossNet99 : Int := 9900 + 7

theorem win_net_99c : winNet99 = 93 := by decide
theorem loss_net_99c : lossNet99 = 9907 := by decide
theorem wins_needed_per_loss_99c_lower : 106 * winNet99 < lossNet99 := by decide
theorem wins_needed_per_loss_99c_upper : lossNet99 ≤ 107 * winNet99 := by decide

def winNet98 : Int := 10000 - 9800 - 14
def lossNet98 : Int := 9800 + 14

theorem wins_needed_per_loss_98c_lower : 52 * winNet98 < lossNet98 := by decide
theorem wins_needed_per_loss_98c_upper : lossNet98 ≤ 53 * winNet98 := by decide

theorem maker_win_net_99c : (10000 - 9900 : Int) = 100 := by decide
theorem maker_wins_needed_99c : 99 * 100 = 9900 := by decide

theorem ladder_payoff_strict_true (aL bS : Int) :
    (10000 - aL) + (bS - 10000) = bS - aL := by omega

theorem ladder_payoff_loose_only (aL bS : Int) :
    (10000 - aL) + bS = 10000 + (bS - aL) := by omega

theorem ladder_payoff_neither (aL bS : Int) :
    (0 - aL) + bS = bS - aL := by omega

theorem ladder_min_payoff_nonneg (aL bS feeL feeS : Int) (h : aL + feeL + feeS ≤ bS) :
    0 ≤ bS - aL - feeL - feeS := by omega

theorem ladder_middle_state_strictly_better (aL bS : Int) :
    bS - aL ≤ 10000 + (bS - aL) := by omega

theorem partition_yes_arb (sumAsks fees : Int) (h : sumAsks + fees < 10000) :
    0 < 10000 - sumAsks - fees := by omega

theorem partition_no_arb (n : Int) (sumNoAsks fees : Int) (h : sumNoAsks + fees < 10000 * (n - 1)) :
    0 < 10000 * (n - 1) - sumNoAsks - fees := by omega

theorem kelly_sign (p c : Int) (hc : c < 10000) (h : c < p) : 0 < (p - c) * (10000 - c) := by
  have h1 : 0 < p - c := by omega
  have h2 : 0 < 10000 - c := by omega
  exact Int.mul_pos h1 h2

theorem kelly_zero_at_breakeven (c : Int) : (c - c) = 0 := by omega

theorem kelly_negative_below_breakeven (p c : Int) (hc : c < 10000) (h : p < c) : (p - c) * (10000 - c) < 0 := by
  have h1 : p - c < 0 := by omega
  have h2 : 0 < 10000 - c := by omega
  exact Int.mul_neg_of_neg_of_pos h1 h2

#print axioms positive_ev_iff
#print axioms wins_needed_per_loss_99c_lower
#print axioms ladder_min_payoff_nonneg

def kellyNumerator (p c : Int) : Int := p - c

theorem kelly_numerator_positive_iff (p c : Int) : 0 < kellyNumerator p c ↔ c < p := by
  unfold kellyNumerator
  omega

theorem kelly_fraction_sign_matches_edge (p c : Int) (hc : c < 10000) :
    (0 < (p - c) * (10000 - c) ↔ c < p) ∧ ((p - c) * (10000 - c) < 0 ↔ p < c) := by
  constructor
  · constructor
    · intro h
      by_cases hp : c < p
      · exact hp
      · have hle : p - c ≤ 0 := by omega
        have hpos : 0 < 10000 - c := by omega
        have : (p - c) * (10000 - c) ≤ 0 := Int.mul_nonpos_of_nonpos_of_nonneg hle (Int.le_of_lt hpos)
        omega
    · intro h
      exact Int.mul_pos (by omega) (by omega)
  · constructor
    · intro h
      by_cases hp : p < c
      · exact hp
      · have hge : 0 ≤ p - c := by omega
        have hpos : 0 < 10000 - c := by omega
        have : 0 ≤ (p - c) * (10000 - c) := Int.mul_nonneg hge (Int.le_of_lt hpos)
        omega
    · intro h
      exact Int.mul_neg_of_neg_of_pos (by omega) (by omega)

theorem maker_fee_zero_breakeven_is_price (q : Int) : q + 0 = q := by omega

theorem ladder_locked_iff_bid_covers_ask_and_fees (aL bS feeL feeS : Int) :
    0 ≤ bS - aL - feeL - feeS ↔ aL + feeL + feeS ≤ bS := by
  omega
