"""cbBTC Trend-Scalp: a two-leg trend bot for make.fun's btc-race-24h-20261201-1800.

Leg 1 (core): a slow, strength-gated trend follower. It buys when the fast
EMA sits above the slow EMA, the close sits above the slow EMA, 60-bar
momentum is positive, and the market shows real strength (a wide 30-bar
range or strong 30-bar momentum). It sizes about 80% of equity and exits
on an EMA cross back, a trailing stop, or a hard stop, then cools off.

Leg 2 (scalp): a fast EMA-crossover scalper on small fixed size. It buys
$120 on a fresh EMA(5)/EMA(13) cross up with positive short momentum and
exits on a small take-profit, a tight trail, or a small stop. A scalp leg
worth under ~$105 at exit is held, not sold, so its cash never strands
below the minimum a new buy needs. Measured on this dev window, every
scalp variant lost money against the core alone (the 1-minute noise eats
the ~26 bps round-trip cost), so the final parameters disable the leg
(scalp_size_usdc 0) and the core races alone; the code stays so the leg
can be re-enabled by changing one number.

A drawdown guard flattens everything and sits out when equity falls 9%
from its peak. Everything is a pure function of the bars: integer math
only, no clock, no environment, no randomness, so two runs agree exactly.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"
USDC = 1_000_000  # quote units per USDC
BPS = 10_000
MAX_SLIPPAGE_BPS = 250

PARAMS = {
    # Core leg: slow gated trend.
    "core_fast": 25,
    "core_slow": 100,
    "core_mom_n": 60,
    "core_mom_min_bps": 25,
    "core_range_n": 30,
    "core_range_min_bps": 60,
    "core_mom30_min_bps": 50,
    "core_size_bps": 8000,  # 80% of equity
    "core_trail_bps": 150,
    "core_stop_bps": 150,
    "core_cooldown": 30,
    # Scalp leg: fast crossover, fixed size.
    "scalp_fast": 5,
    "scalp_slow": 13,
    "scalp_mom_n": 6,
    "scalp_mom_min_bps": 20,
    "scalp_size_usdc": 0,  # scalp leg disabled: every variant dragged the core
    "scalp_tp_bps": 80,
    "scalp_trail_bps": 40,
    "scalp_stop_bps": 25,
    "scalp_cooldown": 2,
    "scalp_hold_min_usdc": 105,
    "scalp_cross_lookback": 3,
    "scalp_trend_filter": 1,  # scalp only while the slow trend is up
    # Equity drawdown guard.
    "dd_guard_bps": 900,  # -9% from peak equity
    "dd_sitout": 90,
}


def _ema_update(prev, close, period):
    """One integer EMA step: ema += (close - ema) * 2 // (period + 1)."""
    if prev is None:
        return close
    return prev + (close - prev) * 2 // (period + 1)


class Legs:
    """Bookkeeping for the two legs of one CBBTC position."""

    def __init__(self):
        self.core_qty = 0
        self.scalp_qty = 0
        self.core_entry_ref = 0
        self.core_peak = 0
        self.scalp_entry_ref = 0
        self.scalp_peak = 0
        self.core_cool_until = -1
        self.scalp_cool_until = -1
        self.last_scalp_cross = -10**9
        self.order_no = 0

    def next_id(self, leg, side):
        self.order_no += 1
        return "%s-%s-%d" % (leg, side, self.order_no)


class Bot:
    """The strategy: history, EMAs, legs, and the drawdown guard."""

    def __init__(self, params):
        self.p = params
        self.closes = []
        self.highs = []
        self.lows = []
        self.ema = {}
        self.prev_ema = {}
        self.legs = Legs()
        self.peak_equity = 0
        self.dd_sitout_until = -1

    def _ema(self, period, close):
        prev = self.ema.get(period)
        value = _ema_update(prev, close, period)
        self.prev_ema[period] = prev
        self.ema[period] = value
        return value

    def _momentum_bps(self, n):
        if len(self.closes) <= n:
            return None
        now = self.closes[-1]
        then = self.closes[-1 - n]
        return (now - then) * BPS // then

    def _range_bps(self, n):
        if len(self.closes) < n:
            return None
        window_h = self.highs[-n:]
        window_l = self.lows[-n:]
        top = max(window_h)
        bottom = min(window_l)
        return (top - bottom) * BPS // self.closes[-1]

    def _reconcile_fills(self, state, batch):
        """Fold this batch's fills into the leg quantities."""
        held = state.positions.get(SYMBOL)
        held_qty = held.qty if held else 0
        for fill in batch.get("fills", []):
            if fill.get("status") != "filled":
                continue
            cid = fill.get("client_id", "")
            qty = int(fill.get("qty", "0"))
            if cid.startswith("_flatten_"):
                self.legs.core_qty = 0
                self.legs.scalp_qty = 0
            elif cid.startswith("core-buy-"):
                self.legs.core_qty += qty
            elif cid.startswith("core-sell-"):
                self.legs.core_qty = max(0, self.legs.core_qty - qty)
            elif cid.startswith("scalp-buy-"):
                self.legs.scalp_qty += qty
            elif cid.startswith("scalp-sell-"):
                self.legs.scalp_qty = max(0, self.legs.scalp_qty - qty)
        # Safety net: if the account still holds coin but both legs read
        # empty (a rejected flatten, a missed fill), re-attribute it to
        # the core leg so the bookkeeping never invents or loses coin.
        total = self.legs.core_qty + self.legs.scalp_qty
        if held_qty > 0 and total == 0:
            self.legs.core_qty = held_qty
            ref = self.closes[-1] if self.closes else 0
            self.legs.core_entry_ref = ref
            self.legs.core_peak = ref
        elif held_qty == 0:
            self.legs.core_qty = 0
            self.legs.scalp_qty = 0

    def on_batch(self, state, batch):
        p = self.p
        legs = self.legs
        seq = state.seq

        # 1. Reconcile fills, then record this bar.
        self._reconcile_fills(state, batch)
        bar = None
        for b in batch.get("bars", []):
            if b.get("symbol") == SYMBOL:
                bar = b
                break
        if bar is None:
            return []
        close = int(bar["c"])
        self.closes.append(close)
        self.highs.append(int(bar["h"]))
        self.lows.append(int(bar["l"]))

        # 2. Update the EMAs (keep the previous values for cross checks).
        ema_core_fast = self._ema(p["core_fast"], close)
        ema_core_slow = self._ema(p["core_slow"], close)
        ema_scalp_fast = self._ema(p["scalp_fast"], close)
        ema_scalp_slow = self._ema(p["scalp_slow"], close)
        prev_scalp_fast = self.prev_ema.get(p["scalp_fast"])
        prev_scalp_slow = self.prev_ema.get(p["scalp_slow"])
        if (
            prev_scalp_fast is not None
            and prev_scalp_slow is not None
            and prev_scalp_fast <= prev_scalp_slow
            and ema_scalp_fast > ema_scalp_slow
        ):
            legs.last_scalp_cross = seq

        # 3. Drawdown guard: track peak equity, flatten and sit out on -9%.
        if state.equity > self.peak_equity:
            self.peak_equity = state.equity
        orders = []
        if state.warming_up:
            return []
        held = state.positions.get(SYMBOL)
        held_qty = held.qty if held else 0
        if (
            self.peak_equity > 0
            and state.equity * BPS < self.peak_equity * (BPS - p["dd_guard_bps"])
            and seq > self.dd_sitout_until
        ):
            if held_qty > 0:
                orders.append(
                    {
                        "side": "sell",
                        "client_id": legs.next_id("dd", "sell"),
                        "symbol": SYMBOL,
                        "qty": held_qty,
                        "max_slippage_bps": MAX_SLIPPAGE_BPS,
                    }
                )
                legs.core_qty = 0
                legs.scalp_qty = 0
            self.dd_sitout_until = seq + p["dd_sitout"]
            return orders
        if seq <= self.dd_sitout_until:
            return []

        # 4. Core leg exits.
        if legs.core_qty > 0:
            if close > legs.core_peak:
                legs.core_peak = close
            exit_core = False
            if ema_core_fast < ema_core_slow:
                exit_core = True
            elif close * BPS < legs.core_peak * (BPS - p["core_trail_bps"]):
                exit_core = True
            elif close * BPS < legs.core_entry_ref * (BPS - p["core_stop_bps"]):
                exit_core = True
            if exit_core:
                orders.append(
                    {
                        "side": "sell",
                        "client_id": legs.next_id("core", "sell"),
                        "symbol": SYMBOL,
                        "qty": legs.core_qty,
                        "max_slippage_bps": MAX_SLIPPAGE_BPS,
                    }
                )
                legs.core_qty = 0
                legs.core_cool_until = seq + p["core_cooldown"]

        # 5. Scalp leg exits (with the hold guard for tiny legs).
        if legs.scalp_qty > 0:
            if close > legs.scalp_peak:
                legs.scalp_peak = close
            exit_scalp = False
            if close * BPS >= legs.scalp_entry_ref * (BPS + p["scalp_tp_bps"]):
                exit_scalp = True
            elif close * BPS < legs.scalp_peak * (BPS - p["scalp_trail_bps"]):
                exit_scalp = True
            elif close * BPS < legs.scalp_entry_ref * (BPS - p["scalp_stop_bps"]):
                exit_scalp = True
            if exit_scalp:
                leg_value = state.value(SYMBOL, legs.scalp_qty)
                if leg_value >= p["scalp_hold_min_usdc"] * USDC:
                    orders.append(
                        {
                            "side": "sell",
                            "client_id": legs.next_id("scalp", "sell"),
                            "symbol": SYMBOL,
                            "qty": legs.scalp_qty,
                            "max_slippage_bps": MAX_SLIPPAGE_BPS,
                        }
                    )
                    legs.scalp_qty = 0
                    legs.scalp_cool_until = seq + p["scalp_cooldown"]

        # 6. Core leg entry: trend + momentum + a real strength gate.
        if legs.core_qty == 0 and seq > legs.core_cool_until:
            mom60 = self._momentum_bps(p["core_mom_n"])
            mom30 = self._momentum_bps(p["core_range_n"])
            range30 = self._range_bps(p["core_range_n"])
            if (
                len(self.closes) > p["core_slow"]
                and mom60 is not None
                and mom30 is not None
                and range30 is not None
                and ema_core_fast > ema_core_slow
                and close > ema_core_slow
                and mom60 > p["core_mom_min_bps"]
                and (
                    range30 > p["core_range_min_bps"]
                    or mom30 > p["core_mom30_min_bps"]
                )
            ):
                notional = p["core_size_bps"] * state.equity // BPS
                notional = min(notional, state.weight_room(SYMBOL), state.cash)
                if notional >= USDC:
                    orders.append(
                        {
                            "side": "buy",
                            "client_id": legs.next_id("core", "buy"),
                            "symbol": SYMBOL,
                            "notional_quote_units": notional,
                            "max_slippage_bps": MAX_SLIPPAGE_BPS,
                        }
                    )
                    legs.core_entry_ref = close
                    legs.core_peak = close

        # 7. Scalp leg entry: a fresh fast cross with short momentum.
        if legs.scalp_qty == 0 and seq > legs.scalp_cool_until:
            mom6 = self._momentum_bps(p["scalp_mom_n"])
            crossed_recently = seq - legs.last_scalp_cross <= p["scalp_cross_lookback"]
            trend_ok = True
            if p.get("scalp_trend_filter"):
                trend_ok = ema_core_fast > ema_core_slow
            if (
                len(self.closes) > p["scalp_slow"]
                and mom6 is not None
                and crossed_recently
                and trend_ok
                and ema_scalp_fast > ema_scalp_slow
                and mom6 > p["scalp_mom_min_bps"]
            ):
                notional = p["scalp_size_usdc"] * USDC
                notional = min(notional, state.weight_room(SYMBOL), state.cash)
                if notional >= USDC:
                    orders.append(
                        {
                            "side": "buy",
                            "client_id": legs.next_id("scalp", "buy"),
                            "symbol": SYMBOL,
                            "notional_quote_units": notional,
                            "max_slippage_bps": MAX_SLIPPAGE_BPS,
                        }
                    )
                    legs.scalp_entry_ref = close
                    legs.scalp_peak = close

        return orders


def main():
    bot = Bot(PARAMS)
    makefun_bars.run(bot.on_batch)


if __name__ == "__main__":
    main()
