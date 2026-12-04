# Local backtest for the BTC Ledger entry: an exact replica of the harness's ledger engine and dataset builder
# (harness sim/btc-ledger/ledger.ts and dataset.ts, read from the kit), so the score printed here is the score
# the practice window gives this bot, to the pBTC. It drives main.py's Bot in process for speed, and can also
# drive any bot file (for example a kit baseline) over a pipe, exactly as the grader drives it.
#
#   python3 backtest.py                 # the practice score of main.py's Bot, plus the baselines' scores
#   python3 backtest.py --stress 24     # the practice score and the median / worst of 24 bootstrapped windows
#   python3 backtest.py --search        # a parameter search over practice + bootstrapped windows (slow)
#
# Bootstrapped windows resample joint 24-step blocks of the four USD series (BTC and the three assets move
# together, as they did), so a parameter set has to survive many market paths, not just the one recorded window:
# a set that only wins on the practice window itself is overfit and is not shipped.

import gzip
import json
import math
import os
import random
import subprocess
import sys

KIT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "btc-ledger",
                   "u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4-kit")
STEP_MS = 900_000
PBTC = 10 ** 12
UNIVERSE = ["ETH", "SOL", "RAY"]


# --- the dataset, as dataset.ts builds it ------------------------------------

def load_series(name):
    path = os.path.join(KIT, "dataset", "candles", f"{name}.ndjson.gz")
    out = []
    with gzip.open(path, "rt") as f:
        for line in f:
            d = json.loads(line)
            out.append({"t": d["t"], "o": int(d["o"]), "h": int(d["h"]), "l": int(d["l"]), "c": int(d["c"])})
    return out


def btc_quoted(asset, a, b):
    """ledger.ts btcQuotedCandle: open and close are the ratio at the same end; high and low the widest ratio."""
    o = a["o"] * PBTC // b["o"]
    c = a["c"] * PBTC // b["c"]
    h = max(o, c, a["h"] * PBTC // b["l"])
    l = min(o, c, a["l"] * PBTC // b["h"])
    return {"asset": asset, "t": a["t"], "o": o, "h": h, "l": l, "c": c}


def steps_of(series_by_name, start_ms, n_steps):
    """ledgerStepsOf: one step per 15-minute close; a step holds the assets that have a candle when BTC has one."""
    btc = {c["t"]: c for c in series_by_name["BTC"]}
    per_asset = {a: {c["t"]: c for c in series_by_name[a]} for a in UNIVERSE}
    steps = []
    for k in range(n_steps):
        t = start_ms + (k + 1) * STEP_MS
        step = []
        if t in btc:
            for a in UNIVERSE:
                if t in per_asset[a]:
                    step.append(btc_quoted(a, per_asset[a][t], btc[t]))
        steps.append(step)
    return steps


def practice_steps():
    manifest = json.load(open(os.path.join(KIT, "dataset", "manifest.json")))
    series = {n: load_series(n) for n in ["BTC"] + UNIVERSE}
    return steps_of(series, manifest["window"]["start_ms"], manifest["window"]["steps"])


def bootstrap_steps(seed, block=24):
    """A synthetic 288-step window: joint blocks of the recorded USD series, resampled with replacement."""
    series = {n: load_series(n) for n in ["BTC"] + UNIVERSE}
    n = len(series["BTC"])
    rng = random.Random(seed)
    picked = []
    while len(picked) < n:
        start = rng.randrange(0, n - block + 1)
        picked.extend(range(start, start + block))
    picked = picked[:n]
    start_ms = series["BTC"][0]["t"] - STEP_MS
    rebuilt = {}
    for name, rows in series.items():
        rebuilt[name] = [{"t": start_ms + (k + 1) * STEP_MS, "o": rows[i]["o"], "h": rows[i]["h"],
                          "l": rows[i]["l"], "c": rows[i]["c"]} for k, i in enumerate(picked)]
    return steps_of(rebuilt, start_ms, n)


# --- the ledger engine, as ledger.ts runs it ---------------------------------

def after_fee(x):
    return x * 9970 // 10_000


def run_ledger(steps, decisions):
    """decisions: one parsed decision dict per candle line, in line order. Returns (score dict, engine log)."""
    btc = PBTC
    qty = {a: 0 for a in UNIVERSE}
    latest = {}
    pending = []  # [asset, side, amount]
    curve = [PBTC]
    trades = 0
    log = []
    di = 0

    def equity():
        e = btc
        for a in UNIVERSE:
            if qty[a] > 0:
                e += qty[a] * latest[a] // PBTC
        return e

    last = len(steps) - 1
    for k, step in enumerate(steps):
        opens = {cd["asset"]: cd["o"] for cd in step}
        for p in pending:
            asset, side, amount = p
            if asset not in opens:
                log.append((k, asset, "rejected", "no_candle"))
                continue
            open_ = opens[asset]
            if side == "buy":
                q = after_fee(amount) * PBTC // open_
                if q == 0:
                    log.append((k, asset, "rejected", "zero_qty"))
                    continue
                btc -= amount
                qty[asset] += q
            else:
                gross = amount * open_ // PBTC
                btc += after_fee(gross)
                qty[asset] -= amount
            trades += 1
            log.append((k, asset, "fill", side))
        pending = []
        for cd in step:
            latest[cd["asset"]] = cd["c"]
            d = decisions[di]
            di += 1
            if d is None or d.get("action") == "hold":
                continue
            if k == last:
                log.append((k, cd["asset"], "rejected", "after_end"))
                continue
            want = equity() * d["pct"] // 100
            if d["action"] == "buy":
                waiting = sum(p[2] for p in pending if p[1] == "buy")
                if want > btc - waiting:
                    log.append((k, cd["asset"], "rejected", "insufficient_btc"))
                    continue
                pending.append([cd["asset"], "buy", want])
            else:
                selling = sum(p[2] for p in pending if p[1] == "sell" and p[0] == cd["asset"])
                left = qty[cd["asset"]] - selling
                if left <= 0:
                    log.append((k, cd["asset"], "rejected", "no_position"))
                    continue
                q = want * PBTC // cd["c"]
                if q == 0:
                    log.append((k, cd["asset"], "rejected", "zero_qty"))
                    continue
                pending.append([cd["asset"], "sell", min(q, left)])
        curve.append(equity())
    for a in UNIVERSE:
        if qty[a] > 0:
            gross = qty[a] * latest[a] // PBTC
            btc += after_fee(gross)
            qty[a] = 0
    curve.append(btc)

    peak = curve[0]
    num, den = 1, 1
    for e in curve:
        if e > peak:
            peak = e
        if e * den < num * peak:
            num, den = e, peak
    final = curve[-1]
    return {"score": final * num // den, "final": final, "keep_num": num, "keep_den": den,
            "drawdown_ppm": (den - num) * 1_000_000 // den, "trades": trades}, log


# --- driving a bot -------------------------------------------------------------

def lines_of(steps):
    for step in steps:
        for cd in step:
            yield {"asset": cd["asset"], "t": cd["t"], "open": str(cd["o"]), "high": str(cd["h"]),
                   "low": str(cd["l"]), "close": str(cd["c"]), "volume": "0"}


def bot_decisions(bot, steps):
    out = []
    for line in lines_of(steps):
        candle = {"asset": line["asset"], "t": line["t"], "open": int(line["open"]), "high": int(line["high"]),
                  "low": int(line["low"]), "close": int(line["close"])}
        out.append(bot.decide(candle))
    return out


def pipe_decisions(path, steps, python="python3"):
    """Run a bot file as the grader does: candle lines in, one decision line out per candle line."""
    lines = [json.dumps(l, separators=(",", ":")) for l in lines_of(steps)]
    proc = subprocess.run([python, path], input="\n".join(lines) + "\n", capture_output=True, text=True, timeout=300)
    if proc.returncode != 0:
        raise RuntimeError(f"{path} exited {proc.returncode}: {proc.stderr[:400]}")
    out = []
    for raw in proc.stdout.splitlines():
        try:
            d = json.loads(raw)
        except ValueError:
            d = None
        if isinstance(d, dict) and d.get("action") in ("buy", "sell") and type(d.get("pct")) is int and 20 <= d["pct"] <= 100:
            out.append({"action": d["action"], "pct": d["pct"]})
        elif isinstance(d, dict) and d.get("action") == "hold" and set(d) == {"action"}:
            out.append({"action": "hold"})
        else:
            out.append(None)
    assert len(out) == len(lines), f"{path}: {len(out)} answers for {len(lines)} lines"
    return out


def fmt(score):
    return (f"score {score['score'] / PBTC:.6f} BTC | final {score['final'] / PBTC:.6f} | "
            f"drawdown {score['drawdown_ppm'] / 10_000:.2f}% | trades {score['trades']}")


def main():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import main as botmod

    steps = practice_steps()
    if "--search" in sys.argv:
        search(botmod, steps)
        return

    bot = botmod.Bot()
    score, log = run_ledger(steps, bot_decisions(bot, steps))
    print(f"this bot, practice:  {fmt(score)}")
    rejected = [e for e in log if e[2] == "rejected"]
    print(f"  rejected orders: {len(rejected)} {[(e[1], e[3]) for e in rejected[:8]]}")

    hold_path = os.path.join(KIT, "baselines", "hold", "main.ts")
    mom_path = os.path.join(KIT, "baselines", "momentum-python", "main.py")
    s_hold, _ = run_ledger(steps, pipe_decisions(hold_path, steps, python="node"))
    print(f"baseline hold:       {fmt(s_hold)} (0 trades: ranks below every entry that traded)")
    s_mom, _ = run_ledger(steps, pipe_decisions(mom_path, steps))
    print(f"baseline momentum:   {fmt(s_mom)}")

    if "--stress" in sys.argv:
        n = int(sys.argv[sys.argv.index("--stress") + 1])
        scores = []
        for seed in range(n):
            bsteps = bootstrap_steps(seed)
            s, _ = run_ledger(bsteps, bot_decisions(botmod.Bot(), bsteps))
            scores.append(s)
        vals = sorted(s["score"] for s in scores)
        med = vals[len(vals) // 2]
        print(f"stress x{n}: median score {med / PBTC:.6f} | worst {vals[0] / PBTC:.6f} | "
              f"best {vals[-1] / PBTC:.6f} | windows under 1.0 BTC score: "
              f"{sum(1 for v in vals if v < PBTC)}/{n} | worst drawdown "
              f"{max(s['drawdown_ppm'] for s in scores) / 10_000:.2f}%")


def search(botmod, steps):
    """A coarse grid over the parameters that matter, scored on practice + 8 bootstraps; the median rules."""
    boots = [bootstrap_steps(seed) for seed in range(100, 108)]
    keys = ["FAST", "SLOW", "ROC", "MOM_MIN_BPS", "MOM_FULL_BPS", "BASE_PCT", "MAX_PCT", "TARGET_VOL_BPS",
            "TRAIL_BPS", "BRAKE_BPS", "BRAKE_COOLDOWN", "REBUY_COOLDOWN", "MIN_HOLD", "MAX_EXPOSURE_BPS",
            "LAST_BUY_STEP"]
    base = {k: getattr(botmod, k) for k in keys}
    base["WARMUP"] = botmod.WARMUP

    def evaluate(over):
        saved = {k: getattr(botmod, k) for k in over}
        for k, v in over.items():
            setattr(botmod, k, v)
        botmod.WARMUP = botmod.SLOW + 2
        try:
            vals = []
            s, _ = run_ledger(steps, bot_decisions(botmod.Bot(), steps))
            vals.append(s["score"])
            for bsteps in boots:
                s, _ = run_ledger(bsteps, bot_decisions(botmod.Bot(), bsteps))
                vals.append(s["score"])
            vals_sorted = sorted(vals)
            return vals_sorted[len(vals_sorted) // 2], vals[0], min(vals)
        finally:
            for k, v in saved.items():
                setattr(botmod, k, v)
            botmod.WARMUP = base["WARMUP"]

    grid = {
        "FAST": [8, 10, 14, 18],
        "SLOW": [64, 80, 96, 120],
        "ROC": [12, 16, 20, 28],
        "MOM_MIN_BPS": [12, 18, 25, 35],
        "MOM_FULL_BPS": [150, 200, 260],
        "BASE_PCT": [25, 30, 35],
        "MAX_PCT": [45, 55, 65],
        "TARGET_VOL_BPS": [38, 45, 55],
        "TRAIL_BPS": [70, 90, 110],
        "BRAKE_BPS": [75, 100, 125],
        "BRAKE_COOLDOWN": [16, 24, 36],
        "REBUY_COOLDOWN": [1, 2, 4],
        "MIN_HOLD": [2, 3, 5],
        "MAX_EXPOSURE_BPS": [7000, 8000, 9000],
        "LAST_BUY_STEP": [256, 268, 280],
    }
    current = dict(base)
    best = evaluate(current)
    print(f"start: median {best[0] / PBTC:.6f} practice {best[1] / PBTC:.6f} worst {best[2] / PBTC:.6f}")
    for key, options in grid.items():
        for v in options:
            if v == current[key]:
                continue
            trial = dict(current)
            trial[key] = v
            got = evaluate(trial)
            if got[0] > best[0]:
                best, current = got, trial
                print(f"  {key} -> {v}: median {got[0] / PBTC:.6f} practice {got[1] / PBTC:.6f} worst {got[2] / PBTC:.6f}")
    print("best parameters:", {k: current[k] for k in keys})
    print(f"median {best[0] / PBTC:.6f} practice {best[1] / PBTC:.6f} worst {best[2] / PBTC:.6f}")


if __name__ == "__main__":
    main()
