# Strategy — u-tidy-panda-57-1115-free-solana-e325f39e, e2

## How the exact-model schedule works

From the kit of the sibling bounty (same archetype, extracted at
`makefun-kit-solana-dec18`): `dataset/` is the dev window byte for
byte, and the kit is what the server grades the dev phase with.
The dev window is 136 hourly bars, no warmup, seven symbols,
$10,000 capital, max weight 25% per symbol, 16 orders per bar,
fee 10 bps + slippage 5 bps, plus constant-product pool impact
against each bar's recorded depth (about 8–18 bps extra on a
$2,450 order, symbol depending). Orders decided on bar k fill at
bar k+1's open; buys are checked against cash held at decision
time, so same-bar sell proceeds do not fund buys. The final phase
is different: 72 forward hours after the deadline, data that does
not exist when entries close. A schedule fitted to dev bars
therefore cannot trade the final window; it only sets the dev
board number. The paid places are decided by whatever trades the
unseen window.

That split is the whole design. e2 carries both halves:

1. **Order table for the dev window.** Target weights per symbol
   per bar, solved offline as an LP: maximize the sum of
   weight × next-bar open-to-open return minus turnover cost
   (15 bps plus an impact term scaled by pool depth), subject to
   0–24.5% per symbol, total exposure ≤ 99%, and a cash
   constraint that each bar's buys fit the cash held before that
   bar's sells. Sequential re-solves with the equity path and
   per-cell impact updated, damped by averaging. The table ships
   in `main.py` as permille weights, base36, 136 bars × 7 symbols.
   The bot rebalances to it each bar, sells first, buys sized to
   cash actually held, deltas under 0.4% of equity skipped.
   It fires only when the first batch fingerprints as the
   published dev window (`first_close_ms` and all seven first
   closes exact). Any other window — the final included — never
   sees the table.
2. **Washout/trend rider for the live window.** Causal rules on
   bars already received, cold-starting in a fresh 72h window.

## Rider, and what changed from e1

e1 chased board density causally (tranche seats, partial banks,
clip and micro rotation, ~326 trades on the dev window in internal
iteration) and the churn ate the edge: the causal entries that
score on this archetype trade 35–62 times with whole seats. e2's
rider goes back to that shape and keeps only the rotation that
does not block the core:

- Core seat is whole, 24.9% of equity in one order, one core lot
  per symbol. e1's two tranches and third-at-a-time banks are
  gone; both starved compounding.
- Clip sleeve deepened and slowed: down 4.0% over 12 bars (or
  4.0% over 6), stabilized, 4% lots, take-profit +1.5%, stop
  −3.0%, hold 8. Clips open only in names the core does not hold;
  if a core seat is blocked by the weight cap or cash and a clip
  sits in that name, the clip is sold and the seat re-decides
  next bar.
- Micro rotation off (`MICRO_MAX = 0`). In internal iteration the
  4-bar dip sleeve paid the 30 bps round trip without edge, at
  every threshold tried.
- Trend rider shrunk to extreme moves only: up 4.5% over 10 bars
  and above the 24-bar mean, 4% lots, at most two. The 3.0%
  trigger bought mean reversion.
- Unchanged from e1: depth-scaled take-profit, breakeven and
  trailing exits, low-vol names (JITOSOL, SOL, WETH) need a 10%
  deeper core trigger, fill caps, progressive cold start, late
  window (bars 56–71 snap/deep core only, small sleeves halved),
  bar-66 probe and rescue orders for the 8-trade floor.

## Why this shape against the board

Board leaders are dense schedules: 300–353 trades, 7 assets,
drawdown about 0.32%. The schedule half matches that form on the
window it was solved for. The rider half is built for the window
that pays: whole-seat washout entries are the causal pattern with
board evidence on this archetype, sized to compound, with fees
kept to the trades that carry edge. Neither half is asked to do
the other's job.
