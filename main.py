# BTC Ledger bot: slow EMA trend follower with trailing stops, exact equity mirror
# and a portfolio drawdown brake. Standard library only, fully deterministic.
#
# Protocol (agent-fun/btc-ledger/v1): one JSON candle line in on stdin, one JSON
# decision out on stdout, per line, until EOF. Prices are integer strings in
# pBTC per whole unit. See STRATEGY.md for how decisions are made.
#
# The bot mirrors the replay engine's integer arithmetic exactly (same fills at
# the next candle's open, same 0.3% fee, same floor divisions), so the equity
# it tracks equals the engine's equity at every decision. No floats touch money;
# floats are used only for log-price EMA signals, which are deterministic.
import json
import math
import sys

STEP_MS = 15 * 60_000
PBTC = 10 ** 12
START_PBTC = PBTC

# --- strategy parameters (tuned on the practice window, checked on both halves
# and on a time-reversed stress window; see STRATEGY.md) ---
FAST_SPAN = 12          # fast EMA span, in candles (3h)
SLOW_SPAN = 24          # slow EMA span, in candles (6h)
MIN_EDGE_PM = 6         # enter only when fast-slow log separation >= 6 per-mille
STOP_PM = 60            # trailing stop: exit when price falls 60 per-mille below peak since entry
BUY_PCT = 34            # target buy size, % of total holdings (capped by affordable BTC)
SELL_PCT = 100          # exits always close the whole position
COOLDOWN = 4            # candles to wait after an exit before re-entering an asset
BRAKE_PM = 30           # portfolio brake: exit everything when equity falls 30 per-mille below peak
BRAKE_REARM_PM = 15     # after a brake trip, re-arm only 15 per-mille below the trip level

HOLD = {"action": "hold"}


def after_fee(x):
    return (x * 9970) // 10000


def value(qty, price):
    return (qty * price) // PBTC


class AssetState:
    __slots__ = ("qty", "latest", "pend", "fast", "slow", "peak", "cool", "held")

    def __init__(self):
        self.qty = 0            # position, 1e-12 units
        self.latest = 0         # latest close, pBTC
        self.pend = None        # (side, amount, t) amount: spend pBTC for buy, qty for sell
        self.fast = None        # fast EMA of log close
        self.slow = None        # slow EMA of log close
        self.peak = 0.0         # highest log close since entry
        self.cool = 0           # cooldown candles remaining
        self.held = False       # position held (after pending resolves)


class Bot:
    def __init__(self):
        self.btc = START_PBTC
        self.assets = {}
        # brake_armed_at: the equity peak the brake trails. The brake trips when
        # equity falls BRAKE_PM below it; on a trip it is reset just above the
        # trip level so a later re-entry trips again only after a further
        # BRAKE_REARM_PM fall.
        self.brake_armed_at = START_PBTC
        self.brake_tripped = False
        self.af = 2.0 / (FAST_SPAN + 1)
        self.as_ = 2.0 / (SLOW_SPAN + 1)

    def equity(self):
        e = self.btc
        for st in self.assets.values():
            if st.qty > 0:
                e += value(st.qty, st.latest)
        return e

    def _resolve_pending(self, st, cd):
        """A pending order fills at this candle's open if this is the very next
        step after it was decided; otherwise it was rejected (no candle)."""
        if st.pend is None:
            return
        side, amount, t0 = st.pend
        st.pend = None
        if cd["t"] != t0 + STEP_MS:
            return  # rejected: no_candle
        if side == "buy":
            q = (after_fee(amount) * PBTC) // cd["o"]
            if q == 0:
                return  # rejected: zero_qty
            self.btc -= amount
            st.qty += q
            st.held = True
            st.peak = math.log(cd["o"])
        else:
            gross = value(amount, cd["o"])
            self.btc += after_fee(gross)
            st.qty -= amount
            if st.qty <= 0:
                st.qty = 0
                st.held = False

    def decide(self, line):
        try:
            c = json.loads(line)
        except (ValueError, RecursionError):
            return HOLD
        if not isinstance(c, dict):
            return HOLD
        asset, t = c.get("asset"), c.get("t")
        o, cl = c.get("open"), c.get("close")
        if not isinstance(asset, str) or type(t) is not int:
            return HOLD
        if not (isinstance(o, str) and o.isascii() and o.isdigit()
                and isinstance(cl, str) and cl.isascii() and cl.isdigit()):
            return HOLD
        if len(o) > 20 or len(cl) > 20:
            return HOLD
        st = self.assets.setdefault(asset, AssetState())
        oi, ci = int(o), int(cl)
        if oi <= 0 or ci <= 0:
            return HOLD
        self._resolve_pending(st, {"t": t, "o": oi})
        st.latest = ci

        # --- signal update (log-price EMAs) ---
        lp = math.log(ci)
        if st.fast is None:
            st.fast = st.slow = lp
        else:
            st.fast += self.af * (lp - st.fast)
            st.slow += self.as_ * (lp - st.slow)
        if st.held and lp > st.peak:
            st.peak = lp
        if st.cool > 0:
            st.cool -= 1
        edge_pm = (st.fast - st.slow) * 1000.0

        # --- portfolio drawdown brake ---
        eq = self.equity()
        if eq > self.brake_armed_at:
            self.brake_armed_at = eq
        brake_level = (self.brake_armed_at * (1000 - BRAKE_PM)) // 1000
        if eq <= brake_level and not self.brake_tripped:
            self.brake_tripped = True
            # re-arm lower so a later re-entry cannot trip again immediately
            self.brake_armed_at = (eq * 1000) // (1000 - BRAKE_REARM_PM)
        if self.brake_tripped:
            # exit every held position (one order per line, as lines arrive)
            if st.held and st.pend is None:
                st.pend = ("sell", st.qty, t)
                st.cool = COOLDOWN
                return {"action": "sell", "pct": SELL_PCT}
            if not any(s.held or s.pend is not None for s in self.assets.values()):
                self.brake_tripped = False  # fully flat: trading may resume
            return HOLD

        # --- exits ---
        if st.held and st.pend is None:
            if (st.peak - lp) * 1000.0 >= STOP_PM or edge_pm <= -MIN_EDGE_PM:
                st.pend = ("sell", st.qty, t)
                st.cool = COOLDOWN
                return {"action": "sell", "pct": SELL_PCT}
            return HOLD

        # --- entries ---
        if st.held or st.pend is not None or st.cool > 0:
            return HOLD
        if edge_pm < MIN_EDGE_PM:
            return HOLD
        # size: target BUY_PCT of equity, capped by BTC actually available
        # (balance less spends of buys still waiting to fill)
        waiting = sum(s.pend[1] for s in self.assets.values()
                      if s.pend is not None and s.pend[0] == "buy")
        afford_pct = ((self.btc - waiting) * 100) // eq if eq > 0 else 0
        pct = min(BUY_PCT, afford_pct)
        if pct < 20:
            return HOLD
        spend = (eq * pct) // 100
        st.pend = ("buy", spend, t)
        return {"action": "buy", "pct": int(pct)}


def main():
    bot = Bot()
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(json.dumps(bot.decide(line), separators=(",", ":")) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
