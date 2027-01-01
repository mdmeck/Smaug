"""Break-and-retest settings test: entry window, level merging, confluence.

Read-only. Pulls 1-minute bars from Alpaca, replays `midday_review.py`'s own
detector over history and writes a report. Never touches Supabase and never
places an order. Questions, pass rules and results are in README.md.

    python -m research.break_retest.backtest --period discovery --out out
    python -m research.break_retest.backtest --selftest      # no network

Periods come from the spec's guardrails (docs/strategy-break-retest.md). The
sealed holdout (2026-02-25 to 2026-11-10) isn't offered and is refused in code.
"""
import argparse
import math
import os
import sys
import time as clock
from datetime import date, time
from multiprocessing import Pool

import numpy as np
import pandas as pd

import midday_review as mr

NY = mr.NY
PERIODS = {
    # Daily bars start in 2016, so the first two months only warm up the trend.
    "discovery": (date(2016, 3, 1), date(2023, 12, 31)),
    # The last year of the develop period. Every look counts: see README.md.
    "confirm": (date(2025, 2, 25), date(2026, 2, 24)),
}
HOLDOUT = (date(2026, 2, 25), date(2026, 11, 10))
OLD_END = time(11, 30)
WIDE_DAILY_ATR = 0.25         # the merge default before 2026-12-14
NEAR_DAILY_ATR = 0.05         # "close together" for the confluence setting
COST_BPS = 2.0                # round trip, shares; a floor, options cost more
UNTRADABLE = {"stop_too_tight", "stop_too_wide", "quad_witching"}
TRIES = 10                    # 5 settings x (tradable, passed); sets the pass bar
BOOT = 4000


def last_atr(df):
    if len(df) < 15:
        return 0.0
    return mr.atr_series(*(df[k].to_numpy(float) for k in ("high", "low", "close")))[-1]


def run_day(m1, daily, sessions, symbols=None):
    """One session, both merge settings. The last session is the one tested."""
    today = sessions[-1]
    data_end = today["close"]
    flat_by = min(pd.Timestamp.combine(today["date"], mr.FLAT_BY).tz_localize(NY),
                  today["close"] - pd.Timedelta(minutes=15))
    flags = mr.day_flags_for(today["date"], False)
    q = mr.build(m1.get(mr.REFERENCE), daily.get(mr.REFERENCE), sessions, data_end)["rth"]
    out = []
    if q.empty:
        return out
    for sym in symbols or mr.SYMBOLS:
        if m1.get(sym) is None or m1[sym].empty:
            continue
        v = mr.build(m1[sym], daily.get(sym), sessions, data_end)
        if len(v["rth"]) < 6 or not v["prior"] or len(v["prev_rth"][-1]) < 15:
            continue
        da = last_atr(v["d1"])
        wide = WIDE_DAILY_ATR * da
        tight = mr.MERGE_ATR1 * last_atr(v["prev_rth"][-1])
        named = mr.named_levels(v)
        v["sides"] = {1: mr.side_view(v, 1), -1: mr.side_view(v, -1)}
        for merge, tol in (("wide", wide), ("tight", tight)):
            levels = mr.merge(named, tol)
            for sgn in (1, -1):
                lv = [{**x, "price": sgn * x["price"]} for x in levels]
                for s in mr.find_setups(v["sides"][sgn], lv, today["open"]):
                    r = mr.evaluate(sym, v, sgn, s, q, flags, data_end, flat_by)
                    price = sgn * s[0]
                    ci = s[4]
                    entry = v["sides"][sgn]["m1"]["c"][ci]
                    R = entry - min(v["sides"][sgn]["m1"]["l"][s[3]],
                                    s[0] - mr.BUFFER_ATR * v["sides"][sgn]["m1"]["atr"][s[2]])
                    own = mr.simulate(v["sides"][sgn], ci, entry, entry - R, data_end, flat_by)["r"]
                    # Same symbol, minute, stop distance and exits, other way.
                    opp = mr.simulate(v["sides"][-sgn], ci, -entry, -entry - R, data_end, flat_by)["r"]
                    t_entry = v["sides"][sgn]["m1"]["t"][ci] + pd.Timedelta(minutes=1)
                    # Only levels already known at entry can count as nearby.
                    near = sum(abs(p - price) <= max(NEAR_DAILY_ATR * da, tight)
                               for p, _, frm in named if frm <= t_entry) + ("HOD" in s[1])
                    out.append({
                        "day": today["date"], "ticker": sym, "side": r["side"], "merge": merge,
                        "level": price, "tags": "+".join(r["level_tags"]), "entry_at": r["entry_at"],
                        "late": t_entry.time() > OLD_END, "near": near,
                        "passed": r["passed"], "failed": "+".join(r["failed"]),
                        "tradable": not (UNTRADABLE & set(r["failed"])),
                        "r": own, "edge": (own - opp) / 2,
                        "net": own - COST_BPS / 1e4 * abs(entry) / R,
                    })
    return out


# ------------------------------------------------------------------- data

def month_chunks(start, end):
    for p in pd.period_range(start, end, freq="M"):
        yield max(start, p.start_time.date()), min(end, p.end_time.date())


def run_chunk(args):
    """One month, with its own warm-up. Retries: a dropped connection
    shouldn't cost the whole run."""
    a, b = args
    for attempt in range(4):
        try:
            return _run_chunk(a, b)
        except Exception as e:  # noqa: BLE001
            print(f"{a}: attempt {attempt + 1} failed: {type(e).__name__}: {str(e)[:200]}", flush=True)
            if attempt == 3:
                raise
            clock.sleep(30 * (attempt + 1))


def _run_chunk(a, b):
    from lab import alpaca
    cal = alpaca.calendar(a - pd.Timedelta(days=25), b)
    sess = [{"date": pd.Timestamp(c["date"]).date(),
             "open": pd.Timestamp(f"{c['date']} {c['open']}").tz_localize(NY),
             "close": pd.Timestamp(f"{c['date']} {c['close']}").tz_localize(NY)} for c in cal]
    symbols = mr.SYMBOLS + [mr.REFERENCE]

    def bars(tf, start, end):
        rows = alpaca._paged_bars("/v2/stocks/bars", {
            "symbols": ",".join(symbols), "timeframe": tf, "start": alpaca._iso(start),
            "end": alpaca._iso(end), "feed": "sip", "adjustment": "split"})
        # No entry for a symbol that wasn't listed yet (PLTR before 2020-09).
        return {s: alpaca._to_frame(rows[s]) for s in symbols if rows.get(s)}

    m1 = bars("1Min", sess[0]["open"].normalize(), sess[-1]["close"])
    daily = bars("1Day", a - pd.Timedelta(days=mr.DAILY_LOOKBACK_DAYS), b)
    for d in daily.values():
        d.index = pd.DatetimeIndex([pd.Timestamp(x.date()).tz_localize(NY) for x in d.index])
    out = []
    for k, s in enumerate(sess):
        if s["date"] < a or k < mr.PRIOR_SESSIONS:
            continue
        S = sess[k - mr.PRIOR_SESSIONS:k + 1]
        mm = {x: df[(df.index >= S[0]["open"].normalize()) & (df.index < s["close"])] for x, df in m1.items()}
        out += run_day(mm, daily, S)
    print(f"{a:%Y-%m}: {len(out)} rows", flush=True)
    return out


# ----------------------------------------------------------------- report

def settings(t):
    """The five settings. 11:30 is the 13:00 run cut short: the detector takes
    a level's first in-window retest, so ending earlier only drops later rows."""
    w, g, early = t["merge"] == "wide", t["merge"] == "tight", ~t["late"]
    return {"old (11:30, wide merge)": w & early,
            "1 PM window only": w,
            "tight merge only": g & early,
            "both (live)": g,
            "both + confluence": g & (t["near"] >= 2)}


class Boot:
    """Day-clustered bootstrap. One set of resampled days is shared by every
    statistic, so differences between settings are paired."""

    def __init__(self, days):
        self.ix = {d: i for i, d in enumerate(days)}
        n = len(days)
        self.w = np.random.default_rng(7).multinomial(n, np.full(n, 1 / n), size=BOOT).astype(np.float32)

    def means(self, f, col):
        i = f["day"].map(self.ix).to_numpy()
        n = len(self.ix)
        s, c = np.bincount(i, f[col].to_numpy(float), n), np.bincount(i, minlength=n)
        with np.errstate(divide="ignore", invalid="ignore"):
            return (self.w @ s) / (self.w @ c)


def report(t, label):
    b = Boot(sorted(t["day"].unique()))
    lo_q = 100 * 0.10 / TRIES
    L = [f"# {label}: {t['day'].min()} to {t['day'].max()}", "",
         f"{t['day'].nunique()} sessions with a setup, {t['ticker'].nunique()} symbols. R on the underlying.",
         f"Edge = R minus the average of going long and short at the same minute. "
         f"Floor = one-sided {100 - lo_q:.0f}% lower bound (0.10 / {TRIES} tries), days resampled.", ""]
    head = "| Setting | n | Win % | Avg R | Avg R, 10R cap | Net of 2 bp | Edge | Floor | Years edge > 0 |"
    S = settings(t)
    for title, mask in (("Tradable setups (stop not too tight or wide)", t["tradable"]),
                        ("Passed every filter", t["passed"])):
        L += [f"## {title}", "", head, "|---|---|---|---|---|---|---|---|---|"]
        for name, m in S.items():
            f = t[m & mask]
            if f.empty:
                L.append(f"| {name} | 0 | | | | | | | |")
                continue
            y = f.groupby(pd.to_datetime(f["day"]).dt.year)["edge"].mean()
            L.append(f"| {name} | {len(f)} | {100 * (f.r > 0).mean():.1f} | {f.r.mean():+.3f} | "
                     f"{f.r.clip(upper=10).mean():+.3f} | {f.net.mean():+.3f} | {f.edge.mean():+.3f} | "
                     f"{np.nanpercentile(b.means(f, 'edge'), lo_q):+.3f} | {(y > 0).sum()}/{len(y)} |")
        L.append("")
    T = t[t["tradable"]]
    g, w = T[T["merge"] == "tight"], T[T["merge"] == "wide"]
    L += ["## Differences in average edge (tradable setups)", "", "| Question | Difference | 95% CI |", "|---|---|---|"]
    for name, x, y in (("Tight minus wide merge (1 PM window)", g, w),
                       ("11:30-13:00 minus earlier entries (tight)", g[g.late], g[~g.late]),
                       ("Confluent minus lone levels (tight)", g[g.near >= 2], g[g.near < 2]),
                       ("Passed minus failed a filter (tight)", g[g.passed], g[~g.passed])):
        if x.empty or y.empty:
            continue
        d = b.means(x, "edge") - b.means(y, "edge")
        L.append(f"| {name} | {x.edge.mean() - y.edge.mean():+.3f} | "
                 f"{np.nanpercentile(d, 2.5):+.3f} to {np.nanpercentile(d, 97.5):+.3f} |")
    L.append("")
    return "\n".join(L)


def selftest():
    """run_day must reproduce midday_review.scan() on its own settings, so the
    backtest can't drift from the live detector."""
    rng = np.random.default_rng(3)
    days = pd.bdate_range("2023-03-01", periods=11)
    sess = [{"date": d.date(), "open": pd.Timestamp(f"{d.date()} 09:30").tz_localize(NY),
             "close": pd.Timestamp(f"{d.date()} 16:00").tz_localize(NY)} for d in days]
    m1, daily = {}, {}
    syms = mr.SYMBOLS[:6] + [mr.REFERENCE]
    for s in syms:
        idx = pd.DatetimeIndex(np.concatenate([pd.date_range(x["open"] - pd.Timedelta(minutes=90), x["close"],
                                                             freq="1min", inclusive="left") for x in sess]))
        idx = idx.tz_localize("UTC").tz_convert(NY) if idx.tz is None else idx.tz_convert(NY)
        c = 100 + np.cumsum(rng.normal(0, 0.05, len(idx)))
        o = np.concatenate([[100.0], c[:-1]])
        m1[s] = pd.DataFrame({"open": o, "high": np.maximum(o, c) + rng.exponential(0.03, len(c)),
                              "low": np.minimum(o, c) - rng.exponential(0.03, len(c)), "close": c, "volume": 1000.0}, index=idx)
        di = pd.DatetimeIndex([d.tz_localize(NY) for d in pd.bdate_range(end=days[-1], periods=60)])
        dc = 100 + np.cumsum(rng.normal(0, 1, 60))
        daily[s] = pd.DataFrame({"open": dc, "high": dc + 1, "low": dc - 1, "close": dc, "volume": 1e6}, index=di)
    mine = [r for r in run_day(m1, daily, sess, syms[:-1]) if r["merge"] == "tight"]
    live, _ = mr.scan(m1, daily, sess, sess[-1]["close"], mr.day_flags_for(sess[-1]["date"], False))

    def key(sym, side, at, tags, r, passed):
        return (at, sym, side, tags, round(r, 2), passed)
    a = sorted(key(r["ticker"], r["side"], r["entry_at"], r["tags"], r["r"], r["passed"]) for r in mine)
    b = sorted(key(r["ticker"], r["side"], r["entry_at"], "+".join(r["level_tags"]), r["r_multiple"], r["passed"]) for r in live)
    assert len(a) > 5 and len(a) == len(b), (len(a), len(b))
    for x, y in zip(a, b):
        assert x[:4] == y[:4] and x[5] == y[5] and math.isclose(x[4], y[4], abs_tol=0.011), (x, y)
    print(f"selftest ok ({len(a)} setups match the live detector)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--period", choices=PERIODS, default="discovery")
    ap.add_argument("--out", default="out")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    start, end = PERIODS[a.period]
    assert end < HOLDOUT[0] or start > HOLDOUT[1], "that range touches the sealed holdout"
    os.makedirs(a.out, exist_ok=True)
    with Pool(a.workers) as pool:
        rows = [r for part in pool.imap(run_chunk, list(month_chunks(start, end))) for r in part]
    t = pd.DataFrame(rows)
    t.to_csv(f"{a.out}/trades_{a.period}.csv.gz", index=False)
    md = report(t, a.period.capitalize())
    with open(f"{a.out}/report_{a.period}.md", "w") as f:
        f.write(md)
    print(md)


if __name__ == "__main__":
    sys.exit(main())
