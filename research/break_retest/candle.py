"""Retest candle test: does accepting a strong-bodied close, not only a wick
rejection, help the break-and-retest scanner? Plan and pass rules: CANDLE.md.

Read-only, like backtest.py, whose data loading and periods it reuses.

    python -m research.break_retest.candle --years 2016 2017 --out out
    python -m research.break_retest.candle --report out
    python -m research.break_retest.candle --selftest     # no network
"""
import argparse
import glob
import os
import sys
from datetime import date
from multiprocessing import Pool

import numpy as np
import pandas as pd

import midday_review as mr
from research.break_retest import backtest as bt

BODY_MIN = 0.5         # body at least this share of the candle's range
TRIES = 13             # 10 in README.md, 1 in the S/R flip test, 2 here
live_track = mr.track


def close_ok(m1, k):
    rng = m1["h"][k] - m1["l"][k]
    return rng > 0 and (m1["c"][k] - m1["l"][k]) / rng >= 2 / 3


def wick(m1, k):
    o, c = m1["o"][k], m1["c"][k]
    return close_ok(m1, k) and min(o, c) - m1["l"][k] >= abs(c - o)


def body(m1, k):
    """Long space: a green bar closing in its top third, at least half body."""
    o, c = m1["o"][k], m1["c"][k]
    return close_ok(m1, k) and c - o >= BODY_MIN * (m1["h"][k] - m1["l"][k])


def make_track(strong):
    """mr.track() with the candle rule swapped; the rest is line for line."""
    def track(m1, b, L):
        n = len(m1["c"])
        c, l = m1["c"], m1["l"]
        buf, tol = mr.BUFFER_ATR * m1["atr"], mr.RETEST_ATR * m1["atr"]
        i = b + 1
        while i < n and i <= b + mr.RETEST_BARS + 1:
            if c[i] < L - buf[i]:
                return ("cancel", i)
            if i <= b + mr.RETEST_BARS and abs(l[i] - L) <= tol[i]:
                if c[i] > L and strong(m1, i):
                    return ("entry", i, i)
                if i + 1 < n and c[i + 1] > L and strong(m1, i + 1) and abs(l[i + 1] - L) > tol[i + 1]:
                    return ("entry", i, i + 1)
            i += 1
        return ("expire", i)
    return track


RULES = {"live": live_track, "loose": make_track(lambda m, k: wick(m, k) or body(m, k))}


def run_day(m1, daily, sessions, symbols=None):
    """bt.run_day() on the live merge and window only, once per candle rule."""
    today = sessions[-1]
    end = today["close"]
    flat_by = min(pd.Timestamp.combine(today["date"], mr.FLAT_BY).tz_localize(mr.NY), end - pd.Timedelta(minutes=15))
    flags = mr.day_flags_for(today["date"], False)
    q = mr.build(m1.get(mr.REFERENCE), daily.get(mr.REFERENCE), sessions, end)["rth"]
    out = []
    if q.empty:
        return out
    for sym in symbols or mr.SYMBOLS:
        if m1.get(sym) is None or m1[sym].empty:
            continue
        v = mr.build(m1[sym], daily.get(sym), sessions, end)
        if len(v["rth"]) < 6 or not v["prior"] or len(v["prev_rth"][-1]) < 15:
            continue
        levels = mr.merge(mr.named_levels(v), mr.MERGE_ATR1 * bt.last_atr(v["prev_rth"][-1]))
        v["sides"] = {1: mr.side_view(v, 1), -1: mr.side_view(v, -1)}
        for rule, tr in RULES.items():
            mr.track = tr
            try:
                for sgn in (1, -1):
                    sv, opp = v["sides"][sgn], v["sides"][-sgn]
                    b = sv["m1"]
                    for s in mr.find_setups(sv, [{**x, "price": sgn * x["price"]} for x in levels], today["open"]):
                        r = mr.evaluate(sym, v, sgn, s, q, flags, end, flat_by)
                        ci, entry = s[4], b["c"][s[4]]
                        R = entry - min(b["l"][s[3]], s[0] - mr.BUFFER_ATR * b["atr"][s[2]])
                        own = mr.simulate(sv, ci, entry, entry - R, end, flat_by)["r"]
                        other = mr.simulate(opp, ci, -entry, -entry - R, end, flat_by)["r"]
                        out.append({"day": today["date"], "ticker": sym, "side": r["side"], "rule": rule,
                                    "kind": "wick" if wick(b, ci) else "body", "level": sgn * s[0],
                                    "tags": "+".join(r["level_tags"]), "entry_at": r["entry_at"], "passed": r["passed"],
                                    "tradable": not (bt.UNTRADABLE & set(r["failed"])), "r": own,
                                    "edge": (own - other) / 2, "net": own - bt.COST_BPS / 1e4 * abs(entry) / R})
            finally:
                mr.track = live_track
    return out


plain = bt.run_day        # the original, for the selftest
bt.run_day = run_day      # bt.run_chunk() then fetches the data and calls this


def report(t):
    b = bt.Boot(sorted(t["day"].unique()))
    q = 100 * 0.10 / TRIES
    live, loose = t[t.rule == "live"], t[t.rule == "loose"]
    head = ["| Setups | n | Win % | Avg R | Net of 2 bp | Edge | 95% CI | Floor | Years edge > 0 |", "|" + "---|" * 9]

    def row(name, f):
        if f.empty:
            return f"| {name} | 0 | | | | | | | |"
        bs = b.means(f, "edge")
        y = f.groupby(pd.to_datetime(f["day"]).dt.year)["edge"].mean()
        return (f"| {name} | {len(f)} | {100 * (f.r > 0).mean():.1f} | {f.r.mean():+.3f} | {f.net.mean():+.3f} | "
                f"{f.edge.mean():+.3f} | {np.nanpercentile(bs, 2.5):+.3f} to {np.nanpercentile(bs, 97.5):+.3f} | "
                f"{np.nanpercentile(bs, q):+.3f} | {(y > 0).sum()}/{len(y)} |")

    L = [f"# Retest candle test: {t['day'].min()} to {t['day'].max()}", "",
         f"{t['day'].nunique()} sessions, {t['ticker'].nunique()} symbols. Edge = R minus the average of going long and "
         f"short at the same minute. Floor = one-sided {100 - q:.1f}% lower bound (0.10 / {TRIES} tries), days resampled.", ""]
    for title, col in (("Tradable setups", "tradable"), ("Passed every filter", "passed")):
        a, z = live[live[col]], loose[loose[col]]
        L += [f"## {title}", "", *head, row("Live rule (wick)", a), row("Loose rule (wick or body)", z),
              row("...of those, confirmed by a wick", z[z.kind == "wick"]), row("...of those, confirmed by a body", z[z.kind == "body"])]
        d = b.means(z[z.kind == "body"], "edge") - b.means(z[z.kind == "wick"], "edge")
        L += ["", f"Body minus wick edge: {z[z.kind == 'body'].edge.mean() - z[z.kind == 'wick'].edge.mean():+.3f}, "
              f"95% CI {np.nanpercentile(d, 2.5):+.3f} to {np.nanpercentile(d, 97.5):+.3f}", ""]
    L += ["## SPY only, tradable (description only)", "", *head]
    for name, f in (("Live rule", live), ("Loose rule", loose), ("Loose, body only", loose[loose.kind == "body"]),
                    ("Loose, body only, shorts", loose[(loose.kind == "body") & (loose.side == "Short")])):
        L.append(row(name, f[f.tradable & (f.ticker == "SPY")]))
    return "\n".join(L) + "\n"


def selftest():
    # 1. on the live rule this must equal backtest.py, which must equal the live scanner
    orig = bt.run_day
    calls = {}

    def both(m1, daily, sess, symbols=None):
        calls["args"] = (m1, daily, sess, symbols)
        return plain(m1, daily, sess, symbols)
    bt.run_day = both
    try:
        bt.selftest()
    finally:
        bt.run_day = orig
    m1, daily, sess, syms = calls["args"]
    key = lambda r: (r["ticker"], r["side"], str(r["entry_at"]), r["tags"], round(r["r"], 6), round(r["edge"], 6), r["passed"])  # noqa: E731
    mine = run_day(m1, daily, sess, syms)
    want = sorted(key(r) for r in plain(m1, daily, sess, syms) if r["merge"] == "tight")
    assert sorted(key(r) for r in mine if r["rule"] == "live") == want and want
    # 2. the rebuilt track() with the wick rule is the live one
    RULES["rebuilt"] = make_track(wick)
    x = [key(r) for r in run_day(m1, daily, sess, syms) if r["rule"] == "rebuilt"]
    del RULES["rebuilt"]
    assert sorted(x) == want
    assert all(r["kind"] == "wick" for r in mine if r["rule"] == "live")
    # 3. SPY's 10:28 candle on 2026-12-30, mirrored to long space
    k = {"o": [-735.71], "h": [-735.435], "l": [-735.7791], "c": [-735.47]}
    assert body(k, 0) and not wick(k, 0)
    print(f"candle selftest ok ({len(want)} live setups, {sum(r['rule'] == 'loose' for r in mine)} loose)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--years", type=int, nargs="+")
    ap.add_argument("--out", default="out")
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--report")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    if a.report:
        files = sorted(glob.glob(f"{a.report}/**/candle_*.csv.gz", recursive=True))
        t = pd.concat([pd.read_csv(f, parse_dates=["day"]) for f in files])
        t["day"] = t["day"].dt.date
        years = sorted({d.year for d in t["day"]})
        assert years == list(range(2016, 2024)), f"missing years: {years}"
        md = report(t)
        with open(f"{a.report}/report.md", "w") as f:
            f.write(md)
        print(md)
        return None
    start, end = bt.PERIODS["discovery"]
    chunks = [c for y in a.years for c in bt.month_chunks(max(start, date(y, 1, 1)), min(end, date(y, 12, 31)))]
    os.makedirs(a.out, exist_ok=True)
    with Pool(a.workers) as pool:
        rows = [r for part in pool.imap(bt.run_chunk, chunks) for r in part]
    pd.DataFrame(rows).to_csv(f"{a.out}/candle_{min(a.years)}.csv.gz", index=False)
    return None


if __name__ == "__main__":
    sys.exit(main())
