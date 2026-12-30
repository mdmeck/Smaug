"""Support-turned-resistance (and the mirror) retest test on SPY.

Read-only: pulls 1-minute bars from Alpaca, writes a report, never touches
Supabase and never places an order. The rule, settings and pass bar are fixed in
README.md, written before any multi-year result.

    python -m research.sr_flip.backtest --out out
    python -m research.sr_flip.backtest --selftest      # no network
"""
import argparse
import os
import sys
import time as clock
from datetime import date
from multiprocessing import Pool

import numpy as np
import pandas as pd

import smaug_pipeline as sp

NY = "America/New_York"
START, END = date(2016, 1, 4), date(2023, 12, 31)   # discovery; nothing else is offered
REF_PRICE = 736.0      # dollar thresholds were set at this SPY price; older days are scaled to it
SWING = 5              # bars each side of a swing point, also its confirmation delay
ZONE = 0.15            # swing points this close share a zone
MIN_TOUCHES = 2        # swing lows (support), and swing highs (former resistance)
STOP_PAD = 0.05        # stop sits this far past the zone or the retest's high
MIN_RISK = 0.10
WINDOWS = (15, 30, 60)
TARGETS = (2, 3)
MAIN = ("flip", 30, 3)
COSTS_BPS = (0.6, 2.0)  # about a 1c option spread plus commission at 0.5 delta; the share figure
TRIES = 11             # 10 from research/break_retest plus this one
BOOT = 4000
# Pinned so a later retune of the live indicator can't change this test.
sp.RETEST_MARGIN, sp.RETEST_DIST, sp.RETEST_RECENT = 0.10, 0.10, 3


def flip(g):
    """Mirror prices, so longs run through the short code."""
    return pd.DataFrame({"open": -g["open"], "high": -g["low"], "low": -g["high"], "close": -g["close"]},
                        index=g.index)


def swings(g):
    h, l = g["high"].to_numpy(), g["low"].to_numpy()
    H, L = [], []
    for i in range(SWING, len(g) - SWING):
        if h[i] == h[i - SWING:i + SWING + 1].max() and h[i] > h[i - 1]:
            H.append((i, h[i]))
        if l[i] == l[i - SWING:i + SWING + 1].min() and l[i] < l[i - 1]:
            L.append((i, l[i]))
    return H, L


def zones(prev, cur):
    """[(first usable bar, price, swing lows, swing highs)]. Today's swings count
    only from the bar that confirms them."""
    (PH, PL), (CH, CL) = swings(prev), swings(cur)
    # Prior-day swings are all known at the open (negative bars), but keep their
    # order: the highs must come before the low that completes the support.
    H = [(i - 1000, p) for i, p in PH] + [(i + SWING, p) for i, p in CH]
    L = [(i - 1000, p) for i, p in PL] + [(i + SWING, p) for i, p in CL]
    out, used = [], []
    for k, (t, p) in enumerate(L):
        near = [x for u, x in L[:k + 1] if abs(x - p) <= ZONE]
        if len(near) < MIN_TOUCHES or any(abs(p - z) <= ZONE for z in used):
            continue
        used.append(p)
        z = float(np.mean(near))
        out.append((max(t, 0), z, len(near), sum(1 for u, x in H if u <= t and abs(x - z) <= ZONE)))
    return out


def edges(s):
    return np.flatnonzero(s & ~np.r_[False, s[:-1]])


def signals(prev, cur, window):
    """{(rule, bar): stop base} for shorts on this frame."""
    sp.RETEST_WINDOW = window
    h, l, c = (cur[k].to_numpy() for k in ("high", "low", "close"))
    n, out = len(cur), {}
    at = np.arange(n)
    for t, z, _, nh in zones(prev, cur):
        for i in edges(sp._retest_short(c, h, np.where(at >= t, z, np.nan))):
            out.setdefault(("support only", int(i)), z + ZONE)
            if nh >= MIN_TOUCHES:
                out.setdefault(("flip", int(i)), z + ZONE)
    lo = l[:15].min()
    for i in edges(sp._retest_short(c, h, np.where(at >= 15, lo, np.nan))):
        out.setdefault(("OR15 retest", int(i)), lo + 0.05)
    m = np.flatnonzero((c <= lo - 0.10) & (at >= 15))
    if len(m):
        out[("OR15 breakout", int(m[0]))] = lo + 0.15
    return out


def outcome(o, h, l, c, i, risk, target):
    """R of a short filled at the next open. A bar spanning both is a stop."""
    e = o[i + 1]
    s, t = h[i + 1:] >= e + risk, l[i + 1:] <= e - target * risk
    a = s.argmax() if s.any() else len(o)
    b = t.argmax() if t.any() else len(o)
    if a == b == len(o):
        return (e - c[-1]) / risk
    return -1.0 if a <= b else float(target)


def run_day(day, prev, cur, scale=None):
    k = REF_PRICE / prev["close"].iloc[-1] if scale is None else scale
    cols = ["open", "high", "low", "close"]
    prev, cur = prev[cols] * k, cur[cols] * k
    out = []
    for side, p, g in (("Short", prev, cur), ("Long", flip(prev), flip(cur))):
        o, h, l, c = (g[x].to_numpy() for x in cols)
        for w in WINDOWS:
            for (rule, i), base in signals(p, g, w).items():
                if i + 1 >= len(g) - 5:
                    continue
                risk = max(base, h[max(0, i - 2):i + 1].max()) + STOP_PAD - o[i + 1]
                if risk < MIN_RISK:
                    continue
                for t in TARGETS:
                    r = outcome(o, h, l, c, i, risk, t)
                    # same minute, stop distance and exits, other direction
                    opp = outcome(-o, -l, -h, -c, i, risk, t)
                    out.append({"day": day, "at": g.index[i].strftime("%H:%M"), "side": side, "rule": rule,
                                "window": w, "target": t, "risk": risk, "r": r, "edge": (r - opp) / 2,
                                "bp_r": abs(o[i + 1]) / 1e4 / risk})
    return out


def run_month(p):
    for attempt in range(4):
        try:
            return _run_month(p)
        except Exception as e:  # noqa: BLE001
            print(f"{p}: attempt {attempt + 1} failed: {type(e).__name__}: {str(e)[:200]}", flush=True)
            if attempt == 3:
                raise
            clock.sleep(15 * (attempt + 1))


def _run_month(p):
    from lab import alpaca
    a, b = max(START, p.start_time.date()), min(END, p.end_time.date())
    sess = [(pd.Timestamp(c["date"]).date(), pd.Timestamp(f"{c['date']} {c['open']}").tz_localize(NY),
             pd.Timestamp(f"{c['date']} {c['close']}").tz_localize(NY))
            for c in alpaca.calendar(a - pd.Timedelta(days=8), b)]
    m1 = alpaca.stock_bars("SPY", sess[0][1], sess[-1][2])
    days = [(d, m1[(m1.index >= o) & (m1.index < c)]) for d, o, c in sess]
    out, used, skipped = [], 0, 0
    for (_, prev), (d, cur) in zip(days, days[1:]):
        if d < a:
            continue
        if len(prev) < 180 or len(cur) < 180:
            skipped += 1
            continue
        used += 1
        out += run_day(d, prev, cur)
    print(f"{p}: {used} sessions, {skipped} skipped, {len(out)} rows", flush=True)
    return out, used, skipped


def report(t, used, skipped):
    days = sorted(t["day"].unique())
    ix = {d: i for i, d in enumerate(days)}
    w = np.random.default_rng(7).multinomial(len(days), np.full(len(days), 1 / len(days)), size=BOOT)
    q = 100 * 0.10 / TRIES

    def boot(f, v):
        i = f["day"].map(ix).to_numpy()
        with np.errstate(divide="ignore", invalid="ignore"):
            return (w @ np.bincount(i, v, len(days))) / (w @ np.bincount(i, minlength=len(days)))

    head = ["| Rule | Window | Target | n | Win % | Avg R | Edge | 95% CI | Floor | Net 0.6 bp | Net 2 bp | Years edge > 0 |",
            "|" + "---|" * 12]

    def row(name, win, tgt, f):
        e, bs = f["edge"].to_numpy(), boot(f, f["edge"].to_numpy())
        y = f.groupby(pd.to_datetime(f["day"]).dt.year)["edge"].mean()
        net = [(f["r"] - b * f["bp_r"]).mean() for b in COSTS_BPS]
        return (f"| {name} | {win} | {tgt}R | {len(f)} | {100 * (f.r > 0).mean():.1f} | {f.r.mean():+.3f} | {e.mean():+.3f} | "
                f"{np.nanpercentile(bs, 2.5):+.3f} to {np.nanpercentile(bs, 97.5):+.3f} | {np.nanpercentile(bs, q):+.3f} | "
                f"{net[0]:+.3f} | {net[1]:+.3f} | {(y > 0).sum()}/{len(y)} |")

    pick = lambda r, win, tgt: t[(t.rule == r) & (t.window == win) & (t.target == tgt)]  # noqa: E731
    m = pick(*MAIN)
    floor = np.nanpercentile(boot(m, m["edge"].to_numpy()), q)
    net = (m["r"] - COSTS_BPS[0] * m["bp_r"]).mean()
    L = [f"# SPY support/resistance flip: {days[0]} to {days[-1]}", "",
         f"{used} sessions tested, {skipped} skipped for missing bars. R on the underlying; days resampled {BOOT} times.",
         f"Floor = one-sided {100 - q:.1f}% lower bound on edge (0.10 / {TRIES} tries).", "",
         f"## Verdict: {'PASS' if floor > 0 and net > 0 else 'FAIL'}", "",
         f"Edge floor {floor:+.3f} (needs > 0); average R after {COSTS_BPS[0]} bp {net:+.3f} (needs > 0).", "",
         *head, row(*MAIN, m), "", "By side:", "", *head]
    L += [row(f"flip {s}", MAIN[1], MAIN[2], m[m.side == s]) for s in ("Short", "Long")]
    L += ["", "By year:", "", "| Year | n | Avg R | Edge |", "|---|---|---|---|"]
    L += [f"| {y} | {len(f)} | {f.r.mean():+.3f} | {f.edge.mean():+.3f} |"
          for y, f in m.groupby(pd.to_datetime(m["day"]).dt.year)]
    L += ["", "## Neighbours and comparisons (description only, can't pass)", "", *head]
    for r in ("flip", "support only", "OR15 retest", "OR15 breakout"):
        for win in WINDOWS if r != "OR15 breakout" else (MAIN[1],):
            L += [row(r, win, x, pick(r, win, x)) for x in TARGETS]
    return "\n".join(L) + "\n"


def selftest():
    rng = np.random.default_rng(3)

    def fake(d):
        c = 736 + np.cumsum(rng.normal(0, 0.12, 390))
        o = np.r_[736.0, c[:-1]]
        return pd.DataFrame({"open": o, "high": np.maximum(o, c) + rng.exponential(0.05, 390),
                             "low": np.minimum(o, c) - rng.exponential(0.05, 390), "close": c},
                            index=pd.date_range(f"{d} 09:30", periods=390, freq="1min", tz=NY))
    n = 0
    for _ in range(4):
        a, b = fake("2023-03-01"), fake("2023-03-02")
        for p, g in ((a, b), (flip(a), flip(b))):
            full = signals(p, g, 30)
            n += len(full)
            # no lookahead: cutting the day at any bar gives the same signals so far
            for cut in range(20, 391, 10):
                assert signals(p, g.iloc[:cut], 30) == {k: v for k, v in full.items() if k[1] < cut}, cut
        # a day and its mirror give the same trades with the sides swapped
        x = run_day("d", a, b, 1.0)
        y = run_day("d", flip(a), flip(b), 1.0)
        key = lambda r, s: (r["at"], s, r["rule"], r["window"], r["target"], round(r["r"], 6), round(r["edge"], 6))  # noqa: E731
        other = {"Short": "Long", "Long": "Short"}
        assert sorted(key(r, r["side"]) for r in x) == sorted(key(r, other[r["side"]]) for r in y)
    assert n > 50, n
    o = np.array([10., 10, 10, 10]); h = np.array([10., 10.5, 11.2, 10]); l = np.array([10., 9.5, 6.5, 9])
    assert outcome(o, h, l, o, 0, 1.0, 3) == -1.0          # both touched in one bar: stop
    assert outcome(o, h - 1, l, o, 0, 1.0, 3) == 3.0
    print(f"selftest ok ({n} signals, causal and symmetric)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="out")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    os.makedirs(a.out, exist_ok=True)
    with Pool(a.workers) as pool:
        parts = list(pool.imap(run_month, list(pd.period_range(START, END, freq="M"))))
    t = pd.DataFrame([r for p in parts for r in p[0]])
    t.to_csv(f"{a.out}/trades.csv.gz", index=False)
    md = report(t, sum(p[1] for p in parts), sum(p[2] for p in parts))
    with open(f"{a.out}/report.md", "w") as f:
        f.write(md)
    print(md)


if __name__ == "__main__":
    sys.exit(main())
