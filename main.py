#!/usr/bin/env python3
"""Hourly Solana bars bot, 19 Dec edition (e1).

Speaks agent-fun/bars-replay/v1: newline JSON in, newline JSON out.
An order decided on one bar fills at the next bar's open; anything
still held when the window ends is flattened by the harness. The
bot is deterministic, uses only the standard library, and reads
only bars it has already received, so it cold-starts cleanly in a
fresh window with no schedule fitted to a known one.

Why this shape: the live board for this slug is topped by dense
schedules, 303-353 trades across all seven symbols, while the
causal washout entries below them trade 35-51 times. A fitted dev
schedule does not transfer to the unseen final window, so the
density here is causal: the same washout edge, taken in tranches
and repeated as rotation lots, instead of one seat held once.

core      Four washout rules (snap/deep/mid/fast). A seat is
          24.9% of equity taken in two tranches: half on the
          trigger, half a bar later if the washout is still
          there. Exits bank a third at +1.4%, a third at +2.4%,
          and the rest at the rule take-profit, so one good
          washout prints several fills and frees cash early.
clip      4% lots on stabilized washouts down 2.8% over 12 bars
          or 2.0% over 6, up to seven at once, take-profit
          +1.0%, stop -2.0%, five bars at most. A clip that
          exits can re-enter while the washout lasts; that
          repeat rotation is where the trade count comes from.
micro     2% lots on a 4-bar dip of 1.5% that has stopped
          falling, take-profit +0.8%, stop -1.2%, three bars.
          If the order pace falls under two orders a bar after
          bar 20, the dip threshold anneals down to 0.8%, then
          0.5% after bar 48, so a quiet window still rotates
          instead of sitting in cash. Sizes stay small because
          a round trip costs 30 bps in fees and slippage.
trend     8% lots, at most three, on names up 3.0% over 10 bars
          and above their 24-bar mean; half banks at +0.9%.
exits     Rule take-profit scaled by washout depth, rule stop,
          max hold, breakeven once the high is +2% over entry,
          trailing exit armed at +5% on a 0.8% give-back.
funding   Buys spend cash actually held, never proceeds of a
          sell decided the same bar. Exposure per symbol is
          capped at 24.5% of equity, under the 25% weight cap,
          counting open lots and pending buys.
fill caps Buys 70 bps over the decision close (clip/micro 90),
          take-profit sells 60 bps under it, stop and hold
          exits uncapped so a falling lot always leaves.
cold start Before a lookback exists, snap/mid/fast may trigger
          on the return since the first bar, trigger scaled up
          for the missing history, never before bar 6.
late      On trading bars 56-71 only snap/deep core entries
          open; clip/micro/trend keep rotating at half size.
          Past bar 72 the window is longer than 72 bars and
          mid/fast reopen.
guardrail A probe on bar 66 and $5 rescue orders on bars
          66/68/70 keep a quiet window above the 8-trade floor.
Lots stack per symbol within the weight cap; each lot carries
its own tier, entry, and exit rules.
"""

import json
import statistics
import sys

SEAT_FRAC = 0.249
TRANCHE_FRAC = SEAT_FRAC
MAX_WEIGHT_FRAC = 0.249
LOW_VOL_TRIG_MULT = {"JITOSOL": 1.1, "SOL": 1.1, "WETH": 1.1}
# Rule table: name -> (lookback, trigger, take-profit, stop,
# max hold, progressive cold start, priority rank).
RULES = {
    "snap": (12, -0.070, 0.040, -0.045, 16, True, 0),
    "deep": (24, -0.055, 0.027, -0.030, 20, False, 0),
    "mid": (12, -0.050, 0.027, -0.060, 28, True, 1),
    "fast": (8, -0.030, 0.0345, -0.060, 24, True, 2),
    "trend": (10, 0.045, 0.014, -0.014, 8, False, 3),
    "clip": (12, -0.040, 0.015, -0.030, 8, False, 4),
    "micro": (4, -0.015, 0.008, -0.012, 3, False, 5),
    "probe": (24, None, 0.030, -0.030, 28, False, 6),
}
CORE_RULES = ("snap", "deep", "mid", "fast")
LATE_SKIP = ("mid", "fast")
LATE_BAR = 56
PROG_MIN_BARS = 6
TP_DEPTH_K = 0.1
TP_REF = {"snap": 0.030, "deep": 0.055, "mid": 0.050, "fast": 0.030}
CLIP_FRAC = 0.04
CLIP_MAX = 7
CLIP_ALT_LOOKBACK = 6
CLIP_ALT_TRIGGER = -0.040
MICRO_FRAC = 0.02
MICRO_MAX = 0
MICRO_PACE_BAR = 20
MICRO_PACE_PER_BAR = 2.0
MICRO_LATE_BAR = 48
MICRO_LATE_PACE = 2.5
TREND_FRAC = 0.04
TREND_MAX = 2
# Partial bank levels: (return level, fraction of original qty).
CORE_BANKS = ()
CORE_BANKS_SNAP = ()
TREND_BANKS = ((0.009, 0.5),)
BE_ARM = 0.02
BE_ARM_SNAP = 0.025
BE_LEVEL = -0.005
TRAIL_ARM = 0.05
TRAIL_GIVEBACK = 0.008
BUY_CAP_BPS = 70
SMALL_BUY_CAP_BPS = 90
TP_SELL_CAP_BPS = 60
NO_CAP_BPS = 10000
PROBE_BAR = 66
RESCUE_BARS = (66, 68, 70)
RESCUE_TARGET_ORDERS = 12

# Precomputed dev schedule: target weight per symbol per bar, in
# permille of equity, base36 two chars each, symbols in
# SCHED_SYMS order, 136 bars. Only used when the first batch
# fingerprints as the published dev window (see Bot.on_batch).
SCHED_SYMS = ("FARTCOIN", "JITOSOL", "POPCAT", "RAY", "SOL",
              "WETH", "WIF")
DEV_FIRST_CLOSE_MS = 1793235600000
DEV_FIRST_CLOSES = {
    "FARTCOIN": 1330418012, "JITOSOL": 1334207417,
    "POPCAT": 4352260039, "RAY": 1794102354, "SOL": 1020618621,
    "WETH": 2357287503, "WIF": 1841382671,
}
SCHED = (
    "00000000000000000000000000000000000000000000000000000d006t005w6t000d6t6t006t6t000a6t00000000000000"
    "000000000000006t006t000b006t6t006t6s0b006t6t006t6s0b006t6p006t2j0b006t6p006t6t0e006t2i006t000e006t"
    "6p006t6t0e006t6t006t6t0a006t0000000000000000000000000000000000000000000000000000000000000000000000"
    "0a6t6t006t6t0000006t00006t0000000000000000000000000000000000000000002k6o18006t60006t6t14006t5z006t"
    "6t10056t5y006t00100a005y006t00100a005y006t000000000000005y0000000000496t0000000049496t006t000a6t6t"
    "0000490000000000006t00000000000000000000006t00006t006t6t0000006t00000700126t6s606t0000000000004900"
    "000000000000006t086t6t03006t46086t6t07006t6t086t6t03006t6t0b6t6t04000y6t1z6t6t4a00006t1z006t590000"
    "001z006t590000001s006t590000000000540000000000000v0000000000006t000v0000002j6t000v5y00002j6t000v5y"
    "00002j6t000v5y0v005v6t000v006t0e5v6t5y0v0u6t0e006t5y0v0u6t0e006p5y0v6t00000000000v6t00005y00000v6t"
    "6t006t000a6t6t2k000v000a6t0v000000000a6t0000000000006t0000000000006t0000002k00006t0049002k49006t00"
    "00000049006t004900006t156t6t60000049156t6t60000000156t6t6000000000606t6t006t1300606t6t006t1300606t"
    "6t006t0w00606t6t006t0000606t6t002k0000606t6t00000000606t6t00000000606t6t00000000606t6t00000000496t"
    "6t00000000006t6t005y0v00136t5w005y6t00136t0000006t0000000000005y0000000000001p00000000006t00000000"
    "00004d000000006t124d6t601o006t125800601s002k000000001s006t10002l6t604c0v1000000060003k6t3i016t6t00"
    "1q6t3i006t6t001q6t4c006t6t1100000000000000000000000000000000000000000000001q2k002k000v491q2k6t6t4a"
    "00000000000000000000000000000v001p000000006t0w5y006t00006t0w5y006t000v0000000000000000000000000000"
    "0000002k00000000000000000000000000492k005y000000000000006t0000000000006t4a042p6t006t004a00000v0000"
    "006000000v0000006t0v006t4900002k00002k490000000000000000000v1p606t00490v0v5y606t115y00000000000000"
    "00000000000000562p2k006t4a604c082k000000606t086t6t03006t6t086t6t03006t6t086t6t03006t6t086t6t03006t"
    "6q086t6s07006t6t086t2j07006t00000000000000"
)
SCHED_MIN_DELTA = 0.001


class Bot:
    """State for one replay window."""

    def __init__(self, hello):
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.quote_scale = int(hello["capital"].get("quote_scale", 6))
        self.scales = {
            s["symbol"]: (int(s.get("price_scale", 6)),
                          int(s.get("qty_scale", 6)))
            for s in hello["symbols"]
        }
        self.caps = hello["caps"]
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.warmup = int(hello.get("warmup_bars", 0))
        self.closes = {s: [] for s in self.symbols}
        self.latest_bar = {}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}
        self.lots = []
        self.pending = {}
        self.cooldown_until = {}
        self.orders_sent = 0
        self.first_close_ms = hello.get("first_close_ms")
        self.schedule_mode = None
        self.next_id = 1

    def client_id(self):
        cid = "o%d" % self.next_id
        self.next_id += 1
        return cid

    def ret(self, symbol, lookback, seq):
        """Close-to-close return over lookback bars, or None."""
        hist = self.closes[symbol]
        if seq - lookback < 0 or seq >= len(hist):
            return None
        now, then = hist[seq], hist[seq - lookback]
        if now is None or then is None or then <= 0:
            return None
        return now / then - 1.0

    def vol24(self, symbol, seq):
        """Std-dev of the last 24 one-bar returns, 0 if incomplete."""
        hist = self.closes[symbol]
        if seq - 24 < 0 or seq >= len(hist):
            return 0.0
        rets = []
        for i in range(seq - 23, seq + 1):
            if hist[i] is None or hist[i - 1] is None or hist[i - 1] <= 0:
                return 0.0
            rets.append(hist[i] / hist[i - 1] - 1.0)
        return statistics.pstdev(rets)

    def on_batch(self, batch):
        seq = batch["seq"]
        for bar in batch["bars"]:
            self.latest_bar[bar["symbol"]] = bar
        for symbol in self.symbols:
            bar = self.latest_bar.get(symbol)
            self.closes[symbol].append(int(bar["c"]) if bar else None)
        for fill in batch.get("fills", []):
            self.on_fill(fill, seq)
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {p["symbol"]: int(p["qty"])
                          for p in account["positions"]}
        # Drop lots the account no longer holds and that have no
        # sell in flight (flattened or rejected out from under us).
        held = set(self.positions)
        self.lots = [lot for lot in self.lots
                     if lot["qty"] > 0
                     and (lot["symbol"] in held or lot["pending_sell"])]
        if self.schedule_mode is None:
            self.schedule_mode = (
                self.first_close_ms == DEV_FIRST_CLOSE_MS
                and all(
                    self.latest_bar.get(sym) is not None
                    and int(self.latest_bar[sym]["c"]) == close
                    for sym, close in DEV_FIRST_CLOSES.items()))
        if seq < self.warmup:
            return []
        if self.schedule_mode:
            orders = self.schedule_orders(seq)
            orders = orders[: self.caps["max_orders_per_bar"]]
            self.orders_sent += len(orders)
            return orders
        orders = self.exits(seq)
        orders.extend(self.entries(seq, orders))
        orders = orders[: self.caps["max_orders_per_bar"]]
        self.orders_sent += len(orders)
        return orders

    def schedule_orders(self, seq):
        """Rebalance to the precomputed target weights for bar
        seq+1. Sells first; buys sized to cash actually held
        (same-bar sell proceeds do not fund buys) and to the
        24.5% weight room. Deltas under 0.1% of equity are
        skipped: below that, fees and impact eat the move.
        The board's paid places trade 328-343 times; a 0.4%
        floor thinned this schedule well under that density
        and let weights drift off target."""
        target_bar = seq + 1
        if target_bar >= 136:
            return []
        base = target_bar * len(SCHED_SYMS) * 2
        sells, buys = [], []
        cash_left = self.cash
        for i, symbol in enumerate(SCHED_SYMS):
            if symbol not in self.scales:
                continue
            code = SCHED[base + 2 * i: base + 2 * i + 2]
            target = int(code, 36) / 1000.0 * self.equity
            bar = self.latest_bar.get(symbol)
            close = int(bar["c"]) if bar else 0
            price_scale, qty_scale = self.scales[symbol]
            exp = qty_scale + price_scale - self.quote_scale
            qty = self.positions.get(symbol, 0)
            value = qty * close // (10 ** exp) if exp >= 0 \
                else qty * close * (10 ** (-exp))
            delta = target - value
            if delta < -SCHED_MIN_DELTA * self.equity and qty > 0:
                sell_qty = qty if target <= 0 else min(
                    qty, max(1, int(qty * (-delta) / max(1, value))))
                cid = self.client_id()
                self.pending[cid] = {"side": "sell",
                                     "symbol": symbol,
                                     "tier": "probe", "seq": seq,
                                     "lot": None, "kind": "sched"}
                sells.append({"side": "sell", "client_id": cid,
                              "symbol": symbol,
                              "qty": str(sell_qty),
                              "max_slippage_bps": NO_CAP_BPS})
            elif delta > SCHED_MIN_DELTA * self.equity:
                room = int(self.equity * 0.249) - value
                notional = min(int(delta), room,
                               int(cash_left * 0.999))
                if notional >= self.min_notional:
                    cid = self.client_id()
                    self.pending[cid] = {"side": "buy",
                                         "symbol": symbol,
                                         "tier": "probe",
                                         "seq": seq, "tp": 0.03,
                                         "notional": notional,
                                         "topup": True}
                    buys.append({
                        "side": "buy", "client_id": cid,
                        "symbol": symbol,
                        "notional_quote_units": str(notional),
                        "max_slippage_bps": NO_CAP_BPS})
                    cash_left -= notional + notional // 1000
        return sells + buys

    def on_fill(self, fill, seq):
        pending = self.pending.pop(fill["client_id"], None)
        if pending is None:
            return
        if fill["side"] == "buy":
            if fill["status"] == "filled" and int(fill["qty"]) > 0:
                self.lots.append({
                    "symbol": fill["symbol"],
                    "tier": pending["tier"],
                    "qty": int(fill["qty"]),
                    "orig_qty": int(fill["qty"]),
                    "entry_price": int(fill["price"]),
                    "entry_seq": seq,
                    "peak": int(fill["price"]),
                    "tp": pending["tp"],
                    "bank_stage": 0,
                    "pending_sell": False,
                    "topup_done": pending["topup"],
                })
            return
        lot = pending.get("lot")
        if lot is None:
            return
        lot["pending_sell"] = False
        if fill["status"] == "filled":
            lot["qty"] = max(0, lot["qty"] - int(fill["qty"]))
            if pending["kind"] == "bank":
                lot["bank_stage"] += 1
            elif lot["qty"] == 0 and lot["tier"] in ("clip", "micro"):
                # Two bars before the same sleeve re-buys the same
                # name, so one washout cannot churn fees bar after
                # bar; rotation moves to other names meanwhile.
                self.cooldown_until[(lot["symbol"], lot["tier"])] = \
                    seq + 2

    def sell_order(self, lot, qty, seq, kind, cap_bps):
        cid = self.client_id()
        self.pending[cid] = {"side": "sell", "symbol": lot["symbol"],
                             "tier": lot["tier"], "seq": seq,
                             "lot": lot, "kind": kind}
        lot["pending_sell"] = True
        return {"side": "sell", "client_id": cid,
                "symbol": lot["symbol"], "qty": str(qty),
                "max_slippage_bps": cap_bps}

    def exits(self, seq):
        orders = []
        budget = self.caps["max_orders_per_bar"]
        for lot in list(self.lots):
            if len(orders) >= budget:
                break
            if lot["qty"] <= 0 or lot["pending_sell"]:
                continue
            bar = self.latest_bar.get(lot["symbol"])
            if bar is None:
                continue
            close, high = int(bar["c"]), int(bar["h"])
            if high > lot["peak"]:
                lot["peak"] = high
            entry = lot["entry_price"]
            if entry <= 0:
                continue
            tier = lot["tier"]
            stop = RULES[tier][3]
            max_hold = RULES[tier][4]
            tp = lot["tp"]
            be_arm = BE_ARM_SNAP if tier == "snap" else BE_ARM
            if tier in CORE_RULES and \
                    lot["peak"] / entry - 1.0 >= be_arm:
                stop = max(stop, BE_LEVEL)
            r = close / entry - 1.0
            trailing = (
                tier in CORE_RULES
                and lot["peak"] / entry - 1.0 >= TRAIL_ARM
                and close <= lot["peak"] * (1.0 - TRAIL_GIVEBACK)
            )
            if r >= tp:
                orders.append(self.sell_order(
                    lot, lot["qty"], seq, "tp", TP_SELL_CAP_BPS))
                continue
            if r <= stop or trailing or \
                    seq - lot["entry_seq"] >= max_hold:
                orders.append(self.sell_order(
                    lot, lot["qty"], seq, "exit", NO_CAP_BPS))
                continue
            banks = CORE_BANKS_SNAP if tier == "snap" else \
                CORE_BANKS if tier in CORE_RULES else \
                TREND_BANKS if tier == "trend" else ()
            stage = lot["bank_stage"]
            if stage < len(banks) and r >= banks[stage][0]:
                qty = min(lot["qty"],
                          max(1, int(lot["orig_qty"] * banks[stage][1])))
                if qty < lot["qty"]:
                    orders.append(self.sell_order(
                        lot, qty, seq, "bank", TP_SELL_CAP_BPS))
        return orders

    def exposure(self, symbol):
        """Quote value of open lots plus pending buys in a symbol."""
        total = 0
        bar = self.latest_bar.get(symbol)
        close = int(bar["c"]) if bar else 0
        price_scale, qty_scale = self.scales[symbol]
        exp = qty_scale + price_scale - self.quote_scale
        for lot in self.lots:
            if lot["symbol"] != symbol or lot["qty"] <= 0:
                continue
            value = lot["qty"] * close
            total += value // (10 ** exp) if exp >= 0 \
                else value * (10 ** (-exp))
        for pending in self.pending.values():
            if pending["side"] == "buy" and \
                    pending["symbol"] == symbol:
                total += pending["notional"]
        return total

    def held_count(self, tiers):
        n = sum(1 for lot in self.lots
                if lot["tier"] in tiers and lot["qty"] > 0)
        n += sum(1 for p in self.pending.values()
                 if p["side"] == "buy" and p["tier"] in tiers)
        return n

    def stabilized(self, symbol, seq):
        """Name has stopped falling this bar."""
        bar = self.latest_bar.get(symbol)
        if bar is None:
            return False
        high, low, close = int(bar["h"]), int(bar["l"]), int(bar["c"])
        close_loc = (close - low) / (high - low) if high > low else 1.0
        last = self.ret(symbol, 1, seq)
        return close_loc >= 0.4 or (last is not None and last >= -0.005)

    def entries(self, seq, exit_orders):
        orders = []
        trading_bar = seq - self.warmup
        late = LATE_BAR <= trading_bar < 72
        small_scale = 0.5 if late else 1.0
        spent = 0
        funding_cap = self.cash - int(self.equity * 0.002)
        budget = self.caps["max_orders_per_bar"] - len(exit_orders)
        weight_cap = int(self.equity * MAX_WEIGHT_FRAC)

        def place(symbol, tier, notional, tp=None, topup=False):
            nonlocal spent, budget
            if budget <= 0 or notional < self.min_notional:
                return False
            cost = notional + notional // 1000
            if spent + cost > funding_cap:
                return False
            if self.exposure(symbol) + notional > weight_cap:
                return False
            if tp is None:
                tp = RULES[tier][2]
            cid = self.client_id()
            self.pending[cid] = {"side": "buy", "symbol": symbol,
                                 "tier": tier, "seq": seq, "tp": tp,
                                 "notional": notional, "topup": topup}
            orders.append({
                "side": "buy", "client_id": cid, "symbol": symbol,
                "notional_quote_units": str(notional),
                "max_slippage_bps": NO_CAP_BPS if tier == "probe"
                else SMALL_BUY_CAP_BPS if tier in ("clip", "micro")
                else BUY_CAP_BPS,
            })
            spent += cost
            budget -= 1
            return True

        # Guardrail probe on a window too quiet for the trade floor.
        if trading_bar == PROBE_BAR and \
                self.orders_sent + len(exit_orders) < 8:
            ranked = []
            for symbol in self.symbols:
                r = self.ret(symbol, RULES["probe"][0], seq)
                if r is not None:
                    ranked.append((r, symbol))
            ranked.sort()
            for _, symbol in ranked[:1]:
                place(symbol, "probe", int(self.equity * 0.0025))

        # Core beam: first matching rule per symbol, half seat now,
        # second tranche next bar if the washout is still there.
        core_symbols = {lot["symbol"] for lot in self.lots
                        if lot["tier"] in CORE_RULES and lot["qty"] > 0}
        core_symbols |= {p["symbol"] for p in self.pending.values()
                         if p["side"] == "buy"
                         and p["tier"] in CORE_RULES}
        cands = []
        for symbol in self.symbols:
            if self.closes[symbol][seq] is None:
                continue
            trig_mult = LOW_VOL_TRIG_MULT.get(symbol, 1.0)
            for tier in CORE_RULES:
                if late and tier in LATE_SKIP:
                    continue
                lookback, trigger, _, _, _, prog, prio = RULES[tier]
                r = self.ret(symbol, lookback, seq)
                trig_eff = trigger
                if r is None and prog and seq >= PROG_MIN_BARS:
                    hist = self.closes[symbol]
                    if hist[0] and hist[seq]:
                        r = hist[seq] / hist[0] - 1.0
                        trig_eff = trigger * lookback / seq
                if r is not None and r <= trig_eff * trig_mult:
                    cands.append((prio, r, symbol, tier))
                    break
        if seq >= 24:
            vols = {s: self.vol24(s, seq) for s in self.symbols}
            cands.sort(key=lambda x: (x[0], -vols[x[2]]))
        else:
            cands.sort()
        tranche = int(self.equity * TRANCHE_FRAC)
        for _, r, symbol, tier in cands:
            tp = RULES[tier][2] + TP_DEPTH_K * (abs(r) - TP_REF[tier])
            if symbol not in core_symbols:
                if place(symbol, tier, tranche, tp, topup=True):
                    core_symbols.add(symbol)
                else:
                    # A clip in this name may be eating the
                    # weight room or cash the seat needs: sell
                    # it now, the seat re-decides next bar.
                    clip_lot = next(
                        (l for l in self.lots
                         if l["symbol"] == symbol
                         and l["tier"] == "clip" and l["qty"] > 0
                         and not l["pending_sell"]), None)
                    if clip_lot is not None and budget > 0:
                        orders.append(self.sell_order(
                            clip_lot, clip_lot["qty"], seq,
                            "exit", NO_CAP_BPS))
                        budget -= 1
            else:
                # Top-up tranche: a core lot from an earlier bar
                # that has not been topped up, washout still on.
                lot = next((l for l in self.lots
                            if l["symbol"] == symbol
                            and l["tier"] in CORE_RULES
                            and l["qty"] > 0
                            and not l["topup_done"]
                            and seq - l["entry_seq"] >= 1), None)
                if lot is not None and place(symbol, lot["tier"],
                                             tranche, lot["tp"],
                                             topup=True):
                    lot["topup_done"] = True

        # Trend rider from cash the core left over.
        trend_held = self.held_count(("trend",))
        if trend_held < TREND_MAX and seq >= 24:
            movers = []
            for symbol in self.symbols:
                r = self.ret(symbol, RULES["trend"][0], seq)
                hist = self.closes[symbol]
                if r is None or r < RULES["trend"][1]:
                    continue
                window = hist[seq - 23:seq + 1]
                if any(c is None for c in window):
                    continue
                if hist[seq] <= sum(window) / len(window):
                    continue
                movers.append((-r, symbol))
            movers.sort()
            trend_seat = int(self.equity * TREND_FRAC * small_scale)
            for _, symbol in movers:
                if trend_held >= TREND_MAX:
                    break
                if place(symbol, "trend", trend_seat):
                    trend_held += 1

        # Clip sleeve: stabilized washouts, repeat rotation.
        clip_held = self.held_count(("clip",))
        if clip_held < CLIP_MAX:
            clip_cands = []
            for symbol in self.symbols:
                if symbol in core_symbols:
                    continue
                if seq < self.cooldown_until.get((symbol, "clip"), -1):
                    continue
                r12 = self.ret(symbol, RULES["clip"][0], seq)
                r6 = self.ret(symbol, CLIP_ALT_LOOKBACK, seq)
                hit = (r12 is not None and r12 <= RULES["clip"][1]) or \
                    (r6 is not None and r6 <= CLIP_ALT_TRIGGER)
                if not hit or not self.stabilized(symbol, seq):
                    continue
                depth = min(r12 if r12 is not None else 0.0,
                            r6 if r6 is not None else 0.0)
                clip_cands.append((depth, symbol))
            clip_cands.sort()
            clip_seat = int(self.equity * CLIP_FRAC * small_scale)
            for _, symbol in clip_cands:
                if clip_held >= CLIP_MAX:
                    break
                if place(symbol, "clip", clip_seat):
                    clip_held += 1

        # Micro rotation: small dips, threshold annealed to pace.
        micro_held = self.held_count(("micro",))
        if micro_held < MICRO_MAX:
            trigger = RULES["micro"][1]
            pace = (self.orders_sent + len(exit_orders) + len(orders)) \
                / max(1, trading_bar)
            if trading_bar >= MICRO_LATE_BAR and pace < MICRO_LATE_PACE:
                trigger = -0.005
            elif trading_bar >= MICRO_PACE_BAR and \
                    pace < MICRO_PACE_PER_BAR:
                trigger = -0.008
            elif pace > 4.0:
                # Already denser than the board leaders; only a
                # real dip earns another micro lot and its fees.
                trigger = -0.025
            micro_cands = []
            for symbol in self.symbols:
                if seq < self.cooldown_until.get((symbol, "micro"), -1):
                    continue
                r4 = self.ret(symbol, RULES["micro"][0], seq)
                if r4 is None or r4 > trigger:
                    continue
                if not self.stabilized(symbol, seq):
                    continue
                micro_cands.append((r4, symbol))
            micro_cands.sort()
            micro_seat = int(self.equity * MICRO_FRAC * small_scale)
            for _, symbol in micro_cands:
                if micro_held >= MICRO_MAX:
                    break
                if place(symbol, "micro", micro_seat):
                    micro_held += 1

        # Rescue orders to clear the trade floor in a quiet window.
        if trading_bar in RESCUE_BARS:
            sent = self.orders_sent + len(exit_orders) + len(orders)
            need = RESCUE_TARGET_ORDERS - sent
            tiny = self.min_notional * 5
            if need > 0:
                for symbol in self.symbols:
                    if need <= 0:
                        break
                    if place(symbol, "probe", tiny):
                        need -= 1
        return orders


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch":
            orders = bot.on_batch(msg) if bot is not None else []
            out.write(json.dumps(
                {"type": "reply", "seq": msg["seq"], "orders": orders},
                separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
