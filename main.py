# BTC Ledger bot (agent-fun/btc-ledger/v1): a drawdown-first trend follower for ETH, SOL and RAY quoted in BTC.
#
# The protocol, one JSON object per line each way, nothing else on either stream:
#   - In: one closed 15-minute candle per line, quoted in BTC:
#       {"asset":"ETH","t":<close, ms since the epoch>,"open":"...","high":"...","low":"...","close":"...","volume":"0"}
#     Prices are decimal integer strings in pBTC (10^-12 BTC) per whole unit; volume is always "0". Each step sends
#     one line per asset in the order ETH, SOL, RAY (an asset with no candle at a step gets no line then).
#   - Out: exactly one decision per candle line, for that line's asset, written and flushed before the next line:
#       {"action":"hold"}  |  {"action":"buy","pct":N}  |  {"action":"sell","pct":N}   (N a whole number 20 to 100)
#     pct is a percent of total holdings (the BTC balance plus every position at its latest close). Any other
#     answer counts as a hold. An order fills at the open of the asset's next candle and pays a 0.3% fee; an order
#     decided on the last step never fills. At the end every position is sold at its latest close, fee included.
#
# The score is the final BTC times one minus the worst drawdown of the equity curve, so this bot is built
# drawdown-first: it only buys an asset whose candle trend is up, sizes each buy by momentum strength and recent
# volatility, leaves on a trend break or a trailing stop, and a portfolio brake flattens everything when the
# equity curve sags too far below its peak. Every number below is an exact integer; no float touches a price, a
# pct or a balance, so two runs of this file on the same candles give the same decision on every line.
#
# How it decides, per asset (the full write-up is STRATEGY.md; the tuning record is TUNING.md):
#   - Trend: the close must sit above its slow simple moving average and the fast average above the slow one.
#   - Momentum: the close must beat the close ROC candles ago by at least MOM_MIN_BPS basis points.
#   - Size: pct grows with momentum from BASE_PCT toward MAX_PCT, is scaled down when the asset's recent
#     volatility runs hot, and is capped by the BTC actually free and by a cap on total exposure.
#   - Exit: sell 100 (the whole position) on a trend break, on a trailing stop under the position's peak close,
#     or when the portfolio brake fires; a sell is never sent while a buy for that asset still waits to fill.
#   - Discipline: a minimum hold before a trend exit, a cooldown before rebuying a sold asset, no fresh buy late
#     in the window, and at most one order per asset waiting at a time.
#
# The bot keeps its own ledger replica (BTC balance, quantities, orders waiting to fill, latest closes) so it
# knows what it holds and what a buy would spend; the replica applies a waiting order when the asset's next
# candle line arrives, at that candle's open, exactly as the replay fills it, and drops the order when the next
# candle is more than one step later (the replay rejects it: no candle at the next step).
#
# Laid out like an entrant's repository: the grader runs `python3 -P -s /bot/main.py` with this directory at /bot.

import json
import sys
from collections import deque

STEP_MS = 15 * 60_000
PBTC = 10 ** 12
FEE_NUM = 9970  # a fill keeps 9970 / 10000 of the amount: the 0.3% fee
FEE_DEN = 10_000
HOLD = {"action": "hold"}

# --- Tuned parameters (TUNING.md says how each was chosen; every pct is a percent of total holdings) ---
FAST = 10             # fast moving-average window, in candles
SLOW = 96            # slow moving-average window, in candles: the trend line a buy must clear
ROC = 12             # momentum lookback, in candles (3 hours)
VOLW = 24            # volatility window, in candles (6 hours)
MOM_MIN_BPS = 12     # a buy needs momentum of at least this many basis points over the ROC window
MOM_FULL_BPS = 150   # momentum at or above this earns the largest buy pct
BASE_PCT = 35        # the smallest momentum-scaled buy pct, before the volatility and cash caps
MAX_PCT = 65         # the largest buy pct one order may ask for
TARGET_VOL_BPS = 45  # per-candle volatility (basis points) a full-size buy tolerates; hotter scales the buy down
MAX_EXPOSURE_BPS = 8000  # positions together may not pass this share of total holdings, in basis points
TRAIL_BPS = 90       # trailing stop: sell when the close falls this far under the position's peak close
BRAKE_BPS = 100      # portfolio brake: at this drawdown from the equity peak, sell everything and hold BTC
                     # for the rest of the window (a one-shot brake: see the decide() comment for why)
REBUY_COOLDOWN = 2  # candles before a sold asset may be bought again
MIN_HOLD = 3         # candles a position is held before a plain trend break may sell it (brake and stop exempt)
LAST_BUY_STEP = 268  # no fresh buy is decided on a step this late in the 288-step window
WARMUP = SLOW + 2    # candles an asset must show before its first buy


class AssetState:
    """One asset's view: its candle closes, its moving sums, the quantity held, and the order waiting to fill."""

    __slots__ = ("closes", "sum_fast", "sum_slow", "qty", "pending", "entry_step", "peak_close", "last_sell_step")

    def __init__(self):
        self.closes = deque()
        self.sum_fast = 0
        self.sum_slow = 0
        self.qty = 0                # in 10^-12 units of the asset, as the ledger counts a quantity
        self.pending = None         # None or [side, amount, decided_t]: a buy's spend in pBTC, a sell's quantity
        self.entry_step = -1        # the step the held position's buy filled on
        self.peak_close = 0         # the highest close since the position was opened: the trailing stop's anchor
        self.last_sell_step = -10 ** 9


class Bot:
    """The decision maker: feed it one candle line at a time with decide(), get back the decision for that line."""

    def __init__(self):
        self.assets = {}
        self.btc = PBTC             # the BTC balance in pBTC, as the ledger replica tracks it
        self.latest = {}            # asset -> its latest close in pBTC per unit
        self.t0 = None              # the close time of the first candle line: step 0 closes then
        self.equity_peak = PBTC     # the highest total holdings the replica has marked
        self.brake_latched = False  # the one-shot portfolio brake: once it fires, no buy is decided again

    # -- the ledger replica -------------------------------------------------

    def equity(self):
        """Total holdings: the BTC balance plus every position at its latest close, no fee."""
        e = self.btc
        for asset, st in self.assets.items():
            if st.qty > 0:
                e += st.qty * self.latest[asset] // PBTC
        return e

    def apply_fill(self, st, candle):
        """Settle the asset's waiting order at this candle's open, as the replay does before the step's lines."""
        side, amount, decided_t = st.pending
        st.pending = None
        open_ = candle["open"]
        if side == "buy":
            qty = (amount * FEE_NUM // FEE_DEN) * PBTC // open_
            if qty > 0:
                self.btc -= amount
                st.qty += qty
                st.entry_step = candle["step"]
                st.peak_close = candle["close"]
        else:
            gross = amount * open_ // PBTC
            self.btc += gross * FEE_NUM // FEE_DEN
            st.qty -= amount
            if st.qty <= 0:
                st.qty = 0
                st.entry_step = -1
                st.peak_close = 0

    # -- the signals ----------------------------------------------------------

    def trend_up(self, st, close):
        """The candle trend is up: the close above the slow average and the fast average above the slow one."""
        return close * SLOW > st.sum_slow and st.sum_fast * SLOW > st.sum_slow * FAST

    def trend_down(self, st, close):
        """The candle trend is broken: the close under the slow average or the fast average under the slow one."""
        return close * SLOW < st.sum_slow or st.sum_fast * SLOW < st.sum_slow * FAST

    def momentum_bps(self, st, close):
        """The close's gain over the close ROC candles ago, in basis points (an exact integer, floored)."""
        past = st.closes[-1 - ROC]
        return (close - past) * 10_000 // past

    def volatility_bps(self, st):
        """The mean absolute one-candle move over the volatility window, in basis points of the earlier close."""
        closes = st.closes
        total = 0
        n = 0
        for i in range(len(closes) - VOLW, len(closes)):
            prev, cur = closes[i - 1], closes[i]
            total += abs(cur - prev) * 10_000 // prev
            n += 1
        return total // n if n else 0

    # -- the decision ---------------------------------------------------------

    def decide(self, candle):
        """The decision for one candle line: a buy, a sell or a hold for that line's asset, per STRATEGY.md."""
        asset = candle["asset"]
        t = candle["t"]
        close = candle["close"]
        if self.t0 is None:
            self.t0 = t
        step = (t - self.t0) // STEP_MS
        candle["step"] = step
        st = self.assets.setdefault(asset, AssetState())

        # A waiting order fills at this candle's open when this is the very next step; a later candle means the
        # replay rejected it (no candle at the next step), so it is dropped and nothing changed.
        if st.pending is not None:
            if t == st.pending[2] + STEP_MS:
                self.apply_fill(st, candle)
            elif t > st.pending[2] + STEP_MS:
                st.pending = None
        self.latest[asset] = close

        # The candle joins the asset's history: closes, and the fast and slow moving sums over them.
        closes = st.closes
        closes.append(close)
        st.sum_fast += close
        st.sum_slow += close
        if len(closes) > FAST:
            st.sum_fast -= closes[-1 - FAST]
        if len(closes) > SLOW:
            st.sum_slow -= closes[-1 - SLOW]
        if len(closes) > SLOW + ROC + 2:
            closes.popleft()
            # The sums cover only the newest FAST / SLOW closes, both already inside the kept tail.
        if st.qty > 0 and close > st.peak_close:
            st.peak_close = close

        equity = self.equity()
        if equity > self.equity_peak:
            self.equity_peak = equity

        # The portfolio brake: one-shot. The first time total holdings sag BRAKE_BPS under their peak, the bot
        # sells every position (each as its line arrives) and holds BTC for the rest of the window: no buy is
        # decided again. The tuning record (TUNING.md) is why it never re-arms: across the practice window and
        # bootstrapped, time-reversed and shuffled resamples of it, every re-entry rule tried after a
        # portfolio-level sag — a fixed sit-out, an escalating one — finished below the one-shot brake in
        # every regime. Once this system's equity has sagged 1% from its peak, the market in front of it has
        # been hostile to its entries, and the (1 - drawdown) factor is worth more than another attempt.
        if self.brake_latched or (
            self.equity_peak > 0 and (self.equity_peak - equity) * 10_000 >= self.equity_peak * BRAKE_BPS
        ):
            self.brake_latched = True
            if st.qty > 0 and st.pending is None:
                return self.sell(st, t, equity)
            return HOLD

        # One order at a time per asset: while one waits to fill, hold.
        if st.pending is not None:
            return HOLD

        if st.qty > 0:
            return self.decide_exit(st, step, close)
        return self.decide_entry(st, step, close, equity)

    def decide_exit(self, st, step, close):
        """Holding the asset: sell the whole position on a trailing stop or a trend break, else hold."""
        # The trailing stop has no minimum hold: a position collapsing under its peak close leaves at once.
        if st.peak_close > 0 and close * 10_000 <= st.peak_close * (10_000 - TRAIL_BPS):
            return self.sell(st, self.t_of(step), self.equity())
        if step - st.entry_step >= MIN_HOLD and len(st.closes) >= SLOW and self.trend_down(st, close):
            return self.sell(st, self.t_of(step), self.equity())
        return HOLD

    def decide_entry(self, st, step, close, equity):
        """Flat in the asset: buy when the candle trend and momentum agree, sized by strength and volatility."""
        if self.brake_latched or step > LAST_BUY_STEP:
            return HOLD
        if step - st.last_sell_step < REBUY_COOLDOWN:
            return HOLD
        if len(st.closes) < WARMUP:
            return HOLD
        if not self.trend_up(st, close):
            return HOLD
        mom = self.momentum_bps(st, close)
        if mom < MOM_MIN_BPS:
            return HOLD
        # The buy pct: momentum strength first, from BASE_PCT up to MAX_PCT.
        strength = min(mom, MOM_FULL_BPS)
        pct = BASE_PCT + (strength - MOM_MIN_BPS) * (MAX_PCT - BASE_PCT) // max(1, MOM_FULL_BPS - MOM_MIN_BPS)
        # Volatility next: an asset moving more than TARGET_VOL_BPS a candle gets a smaller buy.
        vol = self.volatility_bps(st)
        if vol > TARGET_VOL_BPS:
            pct = pct * TARGET_VOL_BPS // vol
        # The exposure cap: all positions together stay under MAX_EXPOSURE_BPS of total holdings, counting the
        # buys already waiting to fill (their BTC is still in the balance, but it is spoken for).
        waiting = sum(s.pending[1] for s in self.assets.values() if s.pending is not None and s.pending[0] == "buy")
        exposure = equity - self.btc + waiting
        room = equity * MAX_EXPOSURE_BPS // 10_000 - exposure
        if room <= 0:
            return HOLD
        pct = min(pct, room * 100 // equity)
        # The cash cap: the spend may not pass the BTC free (the balance less waiting buys, less a safety slice),
        # or the replay rejects the buy for insufficient BTC and the signal is wasted.
        free = (self.btc - waiting) * 97 // 100
        if free <= 0:
            return HOLD
        pct = min(pct, free * 100 // equity)
        if pct < 20:
            return HOLD
        st.pending = ["buy", equity * pct // 100, self.t_of(step)]
        return {"action": "buy", "pct": pct}

    def sell(self, st, t, equity):
        """Sell the whole position: pct 100 asks for all of total holdings, which the replay caps at the position."""
        want = equity  # floor(E x 100 / 100)
        close = self.latest_of(st)
        qty = want * PBTC // close
        if qty > st.qty:
            qty = st.qty
        if qty <= 0:
            return HOLD
        st.pending = ["sell", qty, t]
        st.last_sell_step = (t - self.t0) // STEP_MS
        return {"action": "sell", "pct": 100}

    # -- small helpers --------------------------------------------------------

    def t_of(self, step):
        return self.t0 + step * STEP_MS

    def latest_of(self, st):
        for asset, state in self.assets.items():
            if state is st:
                return self.latest[asset]
        return 0


def parse_line(line):
    """One candle line as a dict of exact integers, or None when the line is not a candle this bot can read.
    A line it cannot read (never sent by the replay) is answered with a hold, so it stays in lockstep."""
    try:
        c = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(c, dict):
        return None
    asset, t = c.get("asset"), c.get("t")
    if not isinstance(asset, str) or type(t) is not int:
        return None
    out = {"asset": asset, "t": t}
    for key in ("open", "high", "low", "close"):
        v = c.get(key)
        if not (isinstance(v, str) and v.isascii() and v.isdigit()) or len(v) > 20:
            return None
        out[key] = int(v)
    # A zero open or close is no price this bot can divide by or fill at: the replay never sends one (its own
    # candle builder refuses it), so the line counts as unreadable and is answered with a hold.
    if out["open"] <= 0 or out["close"] <= 0:
        return None
    return out


def main():
    """Answer every candle line on stdin with one decision line on stdout, flushed at once, until end of input."""
    bot = Bot()
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        candle = parse_line(raw.decode("utf-8", errors="replace").rstrip("\r\n"))
        decision = bot.decide(candle) if candle is not None else HOLD
        out.write(json.dumps(decision, separators=(",", ":")) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
