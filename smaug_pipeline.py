"""
Smaug daily regression pipeline for SPY 1-minute data.

Run once per day after the close (scheduled). Each run:
  1. Pulls recent SPY 1-min bars from yfinance and upserts into Supabase
     (yfinance serves ~7-8 days of 1-min history, so daily runs never miss).
  2. Computes indicator features per bar and upserts them alongside the
     bars (full retained window, every run, so the stored features
     self-heal if this file's feature formulas ever change).
  2b. Replays the newest entry_models rules over the latest session and
     grades each L/S signal Good/Bad by its dollar path, inserting the
     clear-cut ones into training_examples as strategy 'Auto'.
  3. Builds forward-move targets at several horizons.
  4. Runs correlation, OLS regression (time-based train/test split),
     and decile analysis, and inserts the result as a new row in
     analysis_runs.
  5. Also writes local smaug_results.json/smaug_bars.json/smaug_report.txt
     for local debugging — these are gitignored, not committed.

Requires SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY in the environment.
The service-role key bypasses Row Level Security, so it must only ever
be used here (server-side) — never in the browser-facing webapp.

Usage:
  python smaug_pipeline.py              # normal daily run
  python smaug_pipeline.py --no-fetch   # re-run analysis on stored data only
  python smaug_pipeline.py --synthetic  # smoke-test with fake data
"""

import argparse
import json
import os
import sys
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import requests

RESULTS_JSON = "smaug_results.json"
REPORT_TXT = "smaug_report.txt"
BARS_JSON = "smaug_bars.json"
TICKER = "SPY"
HORIZONS = [5, 10, 15]          # minutes ahead for forward return targets
EXCURSION_HORIZON = 10          # minutes for the forward max/min excursion targets
# Triple-barrier labelling. A forward return says where price ended up; it says
# nothing about the path taken to get there, so an entry that bled 8 bps against
# you before running 20 bps in your favour scores identically to one that ran
# straight there. The second one is tradeable and the first one stops you out.
# The barrier labels fix that by asking which of a profit target, a stop, or a
# time limit is touched *first*. Widths are ATR-scaled rather than fixed bps so
# a label means the same thing in a quiet tape as in a fast one, which matches
# the trader's own ATR-based stops.
BARRIER_HORIZON = 10            # minutes before the time barrier closes the trade
BARRIER_TARGET_ATR = 3.0        # profit target, in ATR multiples
BARRIER_STOP_ATR = 1.5          # stop distance, in ATR multiples (2:1 reward:risk)
ATR_LEN = 14                    # Wilder ATR period used to scale the barriers
# The stop multiple has a floor that is not obvious. ATR here is the average
# range of a *single* 1-minute bar (~4-5 bps on SPY), so a stop under about
# 1x ATR sits inside one bar's own noise and is touched by essentially every
# bar: at 1.0/0.5 the labels resolve 99.9% of the time and the win rate reads
# ~0.40 against a 0.33 breakeven purely from intrabar granularity, which looks
# like edge and is not. By 3.0/1.5 the win rate converges on the driftless
# 1/(1+RR) value, which is the sign the labels are measuring the tape rather
# than the bar size. These defaults are ~13 bps target / ~6.7 bps stop, close
# to the trader's own scale, and leave ~25% of bars unresolved at the time
# barrier. Widen them together to keep the 2:1 ratio the expectancy assumes.
RTH_ONLY = True                 # keep regular trading hours only (9:30-16:00 ET)
TEST_FRACTION = 0.25            # most recent 25% of data held out for testing
MIN_ROWS = 500                  # refuse to run analysis on less than this
MIN_PATTERN_HITS = 30           # don't report a candlestick pattern that fired less often
RETENTION_DAYS = 365            # prune bars older than this so the table stays bounded
AUTO_RETENTION_DAYS = 60        # Auto-graded training examples expire much sooner — see prune_old_auto_examples_supabase()
# Swing-pivot window for the market-structure features. A pivot must be the
# extreme of a (LEFT + RIGHT + 1) bar window, and is only *knowable* RIGHT bars
# after it forms — that lag is load-bearing, see compute_features(). At 5/5 on
# 1-minute bars a swing is the extreme of 11 minutes, confirmed 5 minutes late,
# which registers a ~5-minute pullback but not a 2-minute wiggle. Raising these
# means fewer, cleaner swings confirmed later; lowering them approaches noise.
SWING_LEFT = 5
SWING_RIGHT = 5
# Break-and-retest, short side — see _retest_short(). A committed break is a
# close RETEST_MARGIN past the level; the retest is a high back within
# RETEST_DIST of it, inside RETEST_WINDOW bars of the break, at most
# RETEST_RECENT bars ago, with this bar closing past the level again. Chosen
# with the trader 2026-10-25; the walk-forward test that justified the feature
# used exactly these, so retune them only with a fresh out-of-sample check.
RETEST_MARGIN = 0.10            # SPY dollars
RETEST_DIST = 0.10              # SPY dollars
RETEST_WINDOW = 15              # bars
RETEST_RECENT = 3               # bars, including this one
# Auto-grading of the indicator's own L/S signals, in SPY dollars from the
# entry fill. A signal is Bad when price goes AUTO_BAD_STOP against it before
# AUTO_BAD_TARGET in its favour, and Good when it goes AUTO_GOOD_TARGET in its
# favour before AUTO_GOOD_STOP against it. The two are mutually exclusive (a
# Good path reaches +$1 on its way to +$1.50 without touching -$0.50), and
# the gap between them is left unlabeled on purpose — only clear-cut signals
# become training examples.
#
# Good is 1:3 risk:reward. It was +$2 before -$0.25 at first, but a 1-minute
# RTH bar's full range averages ~$0.25, so that stop sat inside one candle's
# noise: ~11% of random entries passed, and a 3-round walk-forward search
# (2026-10-04) found no rule set that beat random out of sample. At $0.50 the
# stop clears ordinary bar noise and a random entry passes ~25% of the time.
AUTO_BAD_STOP = 0.50
AUTO_BAD_TARGET = 1.00
AUTO_GOOD_STOP = 0.50
AUTO_GOOD_TARGET = 1.50
# `strategy` value on auto-graded rows. Load-bearing: it's how pruning tells
# these apart from the trader's hand labels, which pin their sessions forever
# while auto rows expire after AUTO_RETENTION_DAYS — see
# prune_old_auto_examples_supabase().
AUTO_STRATEGY = "Auto"

# Yahoo's fake volume prints: see despike_volume()
VOL_SPIKE_X = 8
VOL_SPIKE_BARS = 20
VOL_SPIKE_DAY_SHARE = 0.5
# training_examples is owner-only and user_id is NOT NULL DEFAULT auth.uid(),
# which is NULL under the service-role key — so it must be passed explicitly.
OWNER_USER_ID = "c0b48756-5f94-4862-886a-8ecdb7099ef6"
SUPABASE_PAGE_SIZE = 1000       # PostgREST's default max rows per request
SUPABASE_BATCH_SIZE = 500       # rows per upsert request

SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_SERVICE_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")


# ----------------------------------------------------------------------
# Data layer (Supabase — bars + analysis_runs, both public-read,
# service-role-write only; see webapp/supabase/schema.sql)
# ----------------------------------------------------------------------
def _supabase_headers(prefer=None):
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        raise RuntimeError(
            "SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set in the environment."
        )
    headers = {
        "apikey": SUPABASE_SERVICE_KEY,
        "Authorization": f"Bearer {SUPABASE_SERVICE_KEY}",
        "Content-Type": "application/json",
    }
    if prefer:
        headers["Prefer"] = prefer
    return headers


def _raise_for_status(resp):
    """requests' raise_for_status() drops the response body, which is
    exactly where PostgREST puts the useful error (bad column, failed
    constraint, etc) — surface it instead of a bare '400 Client Error'."""
    if resp.status_code >= 400:
        raise requests.exceptions.HTTPError(
            f"{resp.status_code} {resp.reason} for {resp.url}: {resp.text}"
        )


def _json_safe(v):
    """None for NaN/inf so json.dumps never emits a bare `NaN` token —
    that's invalid JSON and PostgREST rejects the whole batch on it."""
    if v is None:
        return None
    if isinstance(v, float) and not np.isfinite(v):
        return None
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    return v


def upsert_bars_supabase(df):
    """Upsert raw OHLCV only. merge-duplicates only touches columns present
    in the request body, so this never clobbers an existing row's features
    (set separately by upsert_features_supabase)."""
    rows = [
        {
            "ts": ts.isoformat(),
            "ticker": TICKER,
            "open": float(r.open), "high": float(r.high),
            "low": float(r.low), "close": float(r.close),
            "volume": int(r.volume),
        }
        for ts, r in df.iterrows()
        if not (np.isnan(r.open) or np.isnan(r.close))
    ]
    headers = _supabase_headers(prefer="resolution=merge-duplicates,return=minimal")
    for i in range(0, len(rows), SUPABASE_BATCH_SIZE):
        batch = rows[i:i + SUPABASE_BATCH_SIZE]
        resp = requests.post(
            f"{SUPABASE_URL}/rest/v1/bars", headers=headers, json=batch,
            params={"on_conflict": "ts"}, timeout=30,
        )
        _raise_for_status(resp)
    return len(rows)


def upsert_features_supabase(bars, feats):
    """Rewrites bars + features for the *entire* retained window every run
    (not just new bars) — deliberately, so stored features self-heal if
    compute_features() ever changes, rather than accumulating drift.

    Must include open/high/low/close/volume here even though
    upsert_bars_supabase already wrote them: Postgres validates a full
    candidate row against NOT NULL constraints before it even checks
    ON CONFLICT, so a features-only payload fails that check immediately —
    even when the row already exists and this would just be an update."""
    rows = []
    for ts, r in bars.iterrows():
        if ts not in feats.index or np.isnan(r.open) or np.isnan(r.close):
            continue
        rows.append({
            "ts": ts.isoformat(),
            "ticker": TICKER,
            "open": float(r.open), "high": float(r.high),
            "low": float(r.low), "close": float(r.close),
            "volume": int(r.volume),
            "features": {k: _json_safe(v) for k, v in feats.loc[ts].items()},
        })
    headers = _supabase_headers(prefer="resolution=merge-duplicates,return=minimal")
    for i in range(0, len(rows), SUPABASE_BATCH_SIZE):
        batch = rows[i:i + SUPABASE_BATCH_SIZE]
        resp = requests.post(
            f"{SUPABASE_URL}/rest/v1/bars", headers=headers, json=batch,
            params={"on_conflict": "ts"}, timeout=30,
        )
        _raise_for_status(resp)
    return len(rows)


def _protected_session_dates():
    """ET dates referenced by any training_examples row (entry or exit).

    Those sessions are exempt from pruning: the routine joins each labeled
    example to the `bars` row at its timestamp to recover the feature snapshot,
    so dropping the bars silently makes the example useless. The trader's hand
    labels are the scarcest data here and can't be regenerated, unlike bars.

    Auto-graded rows don't pin: they land on nearly every session, so letting
    them pin would stop pruning altogether. They expire on their own, shorter
    clock instead (prune_old_auto_examples_supabase), well before their bars.
    `neq` alone would also drop rows whose strategy is NULL, hence the `or`.

    Read with the service-role key, which bypasses the RLS on this table."""
    resp = requests.get(
        f"{SUPABASE_URL}/rest/v1/training_examples",
        headers=_supabase_headers(),
        params={
            "select": "entry_at,exit_at",
            "or": f"(strategy.is.null,strategy.neq.{AUTO_STRATEGY})",
        },
        timeout=30,
    )
    _raise_for_status(resp)
    dates = set()
    for row in resp.json():
        for key in ("entry_at", "exit_at"):
            if row.get(key):
                dates.add(pd.Timestamp(row[key]).tz_convert("America/New_York").date())
    return dates


def prune_old_bars_supabase(days=RETENTION_DAYS):
    """Drop bars older than `days`, except whole sessions pinned by a training
    example. Deletes a day at a time rather than one `ts < cutoff` sweep, since
    the protected dates punch holes in the range that a single filter can't
    express. In steady state only one day ages out per run."""
    cutoff = (pd.Timestamp.now(tz="America/New_York") - pd.Timedelta(days=days))
    protected = _protected_session_dates()
    headers = _supabase_headers()

    stale_dates = set()
    offset = 0
    while True:
        resp = requests.get(
            f"{SUPABASE_URL}/rest/v1/bars",
            headers=headers,
            params={
                "select": "ts",
                "ts": f"lt.{cutoff.isoformat()}",
                "order": "ts.asc",
                "limit": SUPABASE_PAGE_SIZE,
                "offset": offset,
            },
            timeout=30,
        )
        _raise_for_status(resp)
        page = resp.json()
        for row in page:
            stale_dates.add(
                pd.Timestamp(row["ts"]).tz_convert("America/New_York").date()
            )
        if len(page) < SUPABASE_PAGE_SIZE:
            break
        offset += SUPABASE_PAGE_SIZE

    for d in sorted(stale_dates - protected):
        start = pd.Timestamp(d, tz="America/New_York")
        end = start + pd.Timedelta(days=1)
        resp = requests.delete(
            f"{SUPABASE_URL}/rest/v1/bars",
            headers=headers,
            params={"ts": [f"gte.{start.isoformat()}", f"lt.{end.isoformat()}"]},
            timeout=30,
        )
        _raise_for_status(resp)

    return len(stale_dates - protected), len(stale_dates & protected)


def prune_old_auto_examples_supabase(days=AUTO_RETENTION_DAYS):
    """Drop Auto-graded training examples older than `days`. On a much shorter
    clock than the bars: the routine reads every training example each run,
    and a year of Auto rows (5-15 a session) would bury the hand labels and
    bloat its context. Recent signals are also the relevant ones — the rules
    that produced an old Auto row have usually been retuned since."""
    cutoff = pd.Timestamp.now(tz="America/New_York") - pd.Timedelta(days=days)
    resp = requests.delete(
        f"{SUPABASE_URL}/rest/v1/training_examples",
        headers=_supabase_headers(prefer="return=representation"),
        params={
            "strategy": f"eq.{AUTO_STRATEGY}",
            "entry_at": f"lt.{cutoff.isoformat()}",
            "select": "id",
        },
        timeout=30,
    )
    _raise_for_status(resp)
    return len(resp.json())


def load_all_bars_supabase():
    headers = _supabase_headers()
    all_rows = []
    offset = 0
    while True:
        resp = requests.get(
            f"{SUPABASE_URL}/rest/v1/bars",
            headers=headers,
            params={
                "select": "ts,open,high,low,close,volume",
                "order": "ts.asc",
                "limit": SUPABASE_PAGE_SIZE,
                "offset": offset,
            },
            timeout=30,
        )
        _raise_for_status(resp)
        page = resp.json()
        all_rows.extend(page)
        if len(page) < SUPABASE_PAGE_SIZE:
            break
        offset += SUPABASE_PAGE_SIZE

    if not all_rows:
        return pd.DataFrame(
            columns=["open", "high", "low", "close", "volume"],
            index=pd.DatetimeIndex([], tz="America/New_York"),
        )
    df = pd.DataFrame(all_rows)
    df["ts"] = pd.to_datetime(df["ts"], utc=True).dt.tz_convert("America/New_York")
    return df.set_index("ts").sort_index()[["open", "high", "low", "close", "volume"]]


def insert_analysis_run_supabase(results):
    headers = _supabase_headers(prefer="return=minimal")
    payload = {
        "generated_at": results["generated_at"],
        "ticker": results["ticker"],
        "bars_analyzed": results["bars_analyzed"],
        "date_range": results["date_range"],
        "targets": results["targets"],
        "notes": results["notes"],
    }
    resp = requests.post(
        f"{SUPABASE_URL}/rest/v1/analysis_runs", headers=headers, json=payload, timeout=30
    )
    _raise_for_status(resp)


def fetch_recent_bars(retries=3, wait=45):
    """Pull ~7 days of 1-min bars from yfinance, with retries —
    Yahoo sometimes rate-limits cloud/datacenter IPs (e.g. GitHub
    Actions runners), and a pause usually clears it."""
    import time
    import yfinance as yf

    last_err = None
    for attempt in range(retries):
        try:
            df = yf.download(
                TICKER, period="7d", interval="1m",
                auto_adjust=False, progress=False, prepost=True,
            )
            if not df.empty:
                break
            last_err = RuntimeError("yfinance returned no data")
        except Exception as e:  # noqa: BLE001
            last_err = e
        if attempt < retries - 1:
            time.sleep(wait)
    else:
        raise last_err
    # yfinance may return multi-level columns for single tickers
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df.rename(
        columns={
            "Open": "open", "High": "high", "Low": "low",
            "Close": "close", "Volume": "volume",
        }
    )[["open", "high", "low", "close", "volume"]]
    df.index = df.index.tz_convert("America/New_York")
    # prepost=True also pulls post-market bars, which nothing here uses —
    # drop them so the retained window only covers what the pipeline
    # actually needs: premarket through the RTH close.
    minute_of_day = df.index.hour * 60 + df.index.minute
    df = df[minute_of_day < 16 * 60]
    return df


def synthetic_bars(days=6):
    """Fake SPY-like 1-min data for smoke testing (no network)."""
    rng = np.random.default_rng(42)
    frames = []
    price = 620.0
    # Walk a business-day cursor. Offsetting a fixed base by `d` days and then
    # nudging weekends forward collided instead: with a Friday base, Saturday
    # and the following Monday both landed on that Monday, so the frame carried
    # duplicate timestamps and anything doing an index reindex (the swing-pivot
    # helper in compute_features) raised rather than ran.
    day_start = pd.Timestamp("2026-06-26 09:30", tz="America/New_York")
    for _ in range(days):
        while day_start.weekday() >= 5:
            day_start += pd.Timedelta(days=1)
        idx = pd.date_range(day_start, periods=390, freq="1min")
        rets = rng.normal(0, 0.0004, 390)
        # plant a weak, learnable effect: mild mean reversion
        for i in range(5, 390):
            rets[i] -= 0.05 * rets[i - 5:i].sum() / 5
        closes = price * np.exp(np.cumsum(rets))
        price = closes[-1]
        opens = np.concatenate([[closes[0]], closes[:-1]])
        spread = np.abs(rng.normal(0, 0.05, 390))
        df = pd.DataFrame(
            {
                "open": opens,
                "high": np.maximum(opens, closes) + spread,
                "low": np.minimum(opens, closes) - spread,
                "close": closes,
                "volume": rng.integers(50_000, 500_000, 390),
            },
            index=idx,
        )
        frames.append(df)
        day_start += pd.Timedelta(days=1)
    return pd.concat(frames)


# ----------------------------------------------------------------------
# Features
# ----------------------------------------------------------------------
def rsi(series, length=14):
    delta = series.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / length, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / length, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    return 100 - 100 / (1 + rs)


def atr(df, length=ATR_LEN):
    """Wilder's ATR in price units, used to scale the barrier widths.

    True range normally reaches back to the previous close, which across a
    session boundary is the overnight gap rather than anything the intraday
    tape did — that would inflate ATR for the first `length` bars of every
    session, exactly the window the trader is most active in. So the previous
    close is dropped on each session's first bar and TR falls back to
    high - low there.

    Known limitation: premarket bars still feed the average, and they are
    quieter than RTH, so the ATR at 9:30 runs a little tight and the barriers
    with it. It washes out within `length` bars of the open.
    """
    h, l = df["high"], df["low"]
    sess = pd.Series(df.index.date, index=df.index)
    prev_close = df["close"].shift(1).where(sess.eq(sess.shift(1)))
    tr = pd.concat(
        [h - l, (h - prev_close).abs(), (l - prev_close).abs()], axis=1
    ).max(axis=1)
    out = tr.ewm(alpha=1 / length, adjust=False).mean()
    out.iloc[:length] = np.nan          # ewm emits values before it is warm
    return out


def _first_touch(df, horizon, up_bps, dn_bps, tie):
    """Which of two barriers is touched first within `horizon` bars.

    `up_bps` / `dn_bps` are per-bar positive distances in bps above and below
    the current close. Returns +1 when the upper barrier is touched first, -1
    when the lower one is, 0 when neither is touched inside the window (the
    time barrier), and NaN when the window would cross a session boundary or a
    barrier width is unknown.

    `tie` names which side wins when a single bar's range spans both barriers.
    OHLC cannot say which came first inside that bar, so the caller passes the
    side that makes the label pessimistic for the trade being modelled — the
    stop. Resolving ties the other way would quietly inflate every win rate
    this pipeline reports.
    """
    n = len(df)
    c = df["close"].to_numpy(dtype=float)
    hi = df["high"].to_numpy(dtype=float)
    lo = df["low"].to_numpy(dtype=float)
    up_lvl = c * (1.0 + np.asarray(up_bps, dtype=float) / 10_000.0)
    dn_lvl = c * (1.0 - np.asarray(dn_bps, dtype=float) / 10_000.0)

    up_hit = np.zeros((n, horizon), dtype=bool)
    dn_hit = np.zeros((n, horizon), dtype=bool)
    for k in range(1, horizon + 1):
        fh = np.full(n, np.nan)
        fl = np.full(n, np.nan)
        fh[: n - k] = hi[k:]
        fl[: n - k] = lo[k:]
        with np.errstate(invalid="ignore"):
            up_hit[:, k - 1] = fh >= up_lvl      # NaN compares False, as wanted
            dn_hit[:, k - 1] = fl <= dn_lvl

    first = np.argmax(up_hit | dn_hit, axis=1)
    rows = np.arange(n)
    u, d = up_hit[rows, first], dn_hit[rows, first]
    if tie == "down":
        lab = np.where(d, -1.0, np.where(u, 1.0, 0.0))
    else:
        lab = np.where(u, 1.0, np.where(d, -1.0, 0.0))

    day = pd.Series(df.index.date, index=df.index)
    valid = (
        (day.shift(-horizon) == day).to_numpy()
        & np.isfinite(up_lvl)
        & np.isfinite(dn_lvl)
    )
    return np.where(valid, lab, np.nan)


def _retest_short(c, h, level):
    """One session's RTH bars -> bool array: a bearish break-and-retest of
    `level` (an array, NaN where unknown) completed on this bar.

    Mirrors pinescript/retest.pine bar for bar, which is why it's a loop with
    explicit state rather than vectorised. Breaks are kept as a list because
    the level can be broken, reclaimed by less than the margin, and broken
    again, and the earliest break still inside the window is the one with the
    widest retest span. A close back above level + margin cancels them all."""
    n = len(c)
    out = np.zeros(n, bool)
    breaks, last_touch = [], -1
    for t in range(1, n):
        lv, lp = level[t], level[t - 1]
        if not (np.isfinite(lv) and np.isfinite(lp)):
            continue
        if c[t] > lv + RETEST_MARGIN:
            breaks = []
        if h[t] >= lv - RETEST_DIST:
            last_touch = t
        if c[t] <= lv - RETEST_MARGIN and c[t - 1] > lp - RETEST_MARGIN:
            breaks.append(t)
        breaks = [j for j in breaks if t - j <= RETEST_WINDOW]
        first = next((j for j in breaks if j < t), None)
        out[t] = (first is not None and last_touch > first
                  and t - last_touch < RETEST_RECENT
                  and c[t] <= lv - RETEST_MARGIN)
    return out


def despike_volume(v, rth_mask, day):
    """Volume with Yahoo's fake prints replaced by the recent median.

    Yahoo sometimes drops roughly the day's running volume into one minute
    (SPY 13:41 on 2026-12-15: 31.0M against Alpaca's 144K), which drags VWAP
    to that price and wrecks vol_z for that minute on every stored day. A fake
    is both over VOL_SPIKE_X times the median of the VOL_SPIKE_BARS regular
    bars before it and over VOL_SPIKE_DAY_SHARE of the session's volume so
    far. The second test is what keeps real surges: checked against Alpaca on
    14 tickers (Dec 2026), fakes ran 0.7-1.4x the running total and real
    surges under about 0.25x, so it caught 349 of 350 and flattened none.

    The 9:30 bar has no running total and is left alone: Yahoo reads high
    there every day, which may be the opening auction rather than a fault.
    Causal: only earlier bars are used. Stored volume stays raw."""
    rv = v[rth_mask].astype(float)
    med = rv.where(rv > 0).shift(1).rolling(VOL_SPIKE_BARS, min_periods=5).median()
    high = rv > VOL_SPIKE_X * med
    # running total with every suspect bar damped, so one fake can't hide the next
    damped = rv.where(~high, med)
    so_far = damped.groupby(day[rth_mask]).cumsum() - damped
    fake = high & (so_far > 0) & (rv > VOL_SPIKE_DAY_SHARE * so_far)
    out = v.astype(float).copy()
    out.loc[fake.index[fake]] = med[fake]
    return out


def compute_features(df):
    """All features are stationary-ish (returns, spreads, ratios) —
    raw price/EMA levels are deliberately excluded as regressors."""
    out = pd.DataFrame(index=df.index)
    c, h, l, v = df["close"], df["high"], df["low"], df["volume"]

    ema9 = c.ewm(span=9, adjust=False).mean()
    ema21 = c.ewm(span=21, adjust=False).mean()

    out["rsi14"] = rsi(c, 14)
    out["ema_spread_bps"] = (ema9 - ema21) / c * 10_000
    out["dist_ema9_bps"] = (c - ema9) / c * 10_000
    out["dist_ema21_bps"] = (c - ema21) / c * 10_000
    out["ret_1m_bps"] = c.pct_change() * 10_000
    out["ret_5m_bps"] = c.pct_change(5) * 10_000
    out["range_bps"] = (h - l) / c * 10_000
    body = (c - df["open"]).abs()
    out["body_ratio"] = (body / (h - l).replace(0, np.nan)).clip(0, 1)

    # volume vs. same-minute-of-day average (captures the U-shape)
    grp = df.groupby([df.index.date])
    out["vol_z"] = np.nan
    minute_of_day = df.index.hour * 60 + df.index.minute
    v = despike_volume(
        v, (minute_of_day >= 9 * 60 + 30) & (minute_of_day < 16 * 60),
        pd.Series(df.index.date, index=df.index),
    )
    vol_mean = v.groupby(minute_of_day).transform("mean")
    vol_std = v.groupby(minute_of_day).transform("std").replace(0, np.nan)
    out["vol_z"] = (v - vol_mean) / vol_std

    out["min_since_open"] = (minute_of_day - (9 * 60 + 30)).astype(float)

    # --- reference levels: prev-day RTH H/L, today's premarket H/L, and
    # 5/15-min opening range H/L, all expressed as bps distance from close
    # so they stay stationary like the rest of the feature set. Each is
    # computed causally (no lookahead): prev-day and premarket levels are
    # fully known once RTH starts; the opening-range levels use a running
    # high/low while the window is still forming, then hold the finalized
    # value for the rest of the session.
    rth_open_min, rth_close_min = 9 * 60 + 30, 16 * 60
    day = pd.Series(df.index.date, index=df.index)
    rth_mask = (minute_of_day >= rth_open_min) & (minute_of_day < rth_close_min)
    premkt_mask = minute_of_day < rth_open_min

    by_date_high = h[rth_mask].groupby(day[rth_mask]).max()
    by_date_low = l[rth_mask].groupby(day[rth_mask]).min()
    prev_high = day.map(by_date_high.shift(1))
    prev_low = day.map(by_date_low.shift(1))
    out["dist_prev_day_high_bps"] = (c - prev_high) / c * 10_000
    out["dist_prev_day_low_bps"] = (c - prev_low) / c * 10_000

    premkt_high = day.map(h[premkt_mask].groupby(day[premkt_mask]).max())
    premkt_low = day.map(l[premkt_mask].groupby(day[premkt_mask]).min())
    out["dist_premkt_high_bps"] = (c - premkt_high) / c * 10_000
    out["dist_premkt_low_bps"] = (c - premkt_low) / c * 10_000

    rth_min_since_open = (minute_of_day - rth_open_min).where(rth_mask)
    run_high = h.where(rth_mask).groupby(day).cummax()
    run_low = l.where(rth_mask).groupby(day).cummin()
    for window, tag in ((5, "or5"), (15, "or15")):
        forming = rth_min_since_open < window
        final_high = h.where(rth_mask & forming).groupby(day).transform("max")
        final_low = l.where(rth_mask & forming).groupby(day).transform("min")
        or_high = np.where(forming, run_high, final_high)
        or_low = np.where(forming, run_low, final_low)
        out[f"dist_{tag}_high_bps"] = (c - or_high) / c * 10_000
        out[f"dist_{tag}_low_bps"] = (c - or_low) / c * 10_000

    # session VWAP, anchored at the RTH open and reset each day. Cumulative
    # through the current bar only, so it's causal like everything else; the
    # premarket bars are masked out first, which both keeps the anchor at 9:30
    # and leaves those rows NaN (cumsum skips them without breaking the total).
    typical = (h + l + c) / 3
    cum_pv = (typical * v).where(rth_mask).groupby(day).cumsum()
    cum_v = v.where(rth_mask).groupby(day).cumsum().replace(0, np.nan)
    out["dist_vwap_bps"] = (c - cum_pv / cum_v) / c * 10_000

    # --- market structure: swing pivots, break of structure, change of
    # character. Everything above measures distance to a level that is fixed
    # once set (opening range, prev day, premarket) or to a running average.
    # These measure distance to a level that *moves* as new swings form, which
    # is what "broke the prior swing high" actually requires.
    #
    # CAUSALITY, and the whole reason this is fiddly: a pivot is not knowable
    # until SWING_RIGHT bars after it forms — you cannot tell a bar was the
    # local high until enough bars after it have failed to exceed it. The
    # .shift(SWING_RIGHT) below is what enforces that; without it every
    # structure feature silently sees the future.
    rth_h = h.where(rth_mask)
    rth_l = l.where(rth_mask)

    def _confirmed_pivots(series, is_high):
        back = pd.concat(
            [series.shift(k) for k in range(1, SWING_LEFT + 1)], axis=1
        ).agg("max" if is_high else "min", axis=1)
        fwd = pd.concat(
            [series.shift(-k) for k in range(1, SWING_RIGHT + 1)], axis=1
        ).agg("max" if is_high else "min", axis=1)
        # strict against the past, non-strict against the future, so a flat
        # double top confirms on the first of the two rather than neither
        is_piv = (series > back) & (series >= fwd) if is_high else (
            (series < back) & (series <= fwd)
        )
        # value becomes available SWING_RIGHT bars later, then carries forward
        # — but only within the session, so yesterday's swings never leak in
        conf = series.where(is_piv).shift(SWING_RIGHT)
        last = conf.groupby(day).ffill()
        # the previous *distinct* pivot: shifting by bar would just re-read the
        # same one, so drop to the pivot-only series first and shift there
        prev = conf.dropna().shift(1).reindex(conf.index).groupby(day).ffill()
        return last, prev

    last_ph, prev_ph = _confirmed_pivots(rth_h, is_high=True)
    last_pl, prev_pl = _confirmed_pivots(rth_l, is_high=False)

    out["dist_swing_high_bps"] = (c - last_ph) / c * 10_000
    out["dist_swing_low_bps"] = (c - last_pl) / c * 10_000

    # trend by classic structure: higher highs AND higher lows, or lower both.
    # Anything else (HH with LL, or a pivot still unknown) is 0 = no read.
    higher_h, higher_l = last_ph > prev_ph, last_pl > prev_pl
    lower_h, lower_l = last_ph < prev_ph, last_pl < prev_pl
    known = last_ph.notna() & last_pl.notna() & prev_ph.notna() & prev_pl.notna()
    structure_dir = pd.Series(
        np.where(higher_h & higher_l, 1.0, np.where(lower_h & lower_l, -1.0, 0.0)),
        index=df.index,
    ).where(known)
    out["structure_dir"] = structure_dir

    # A break is the same event either way; what separates BOS from CHoCH is
    # whether it goes *with* the established trend (continuation) or *against*
    # it (reversal). Ternary rather than two binaries so one feature carries
    # direction and rules can say `choch >= 1` / `choch <= -1`.
    # Latched, not instantaneous: structure that has been broken stays broken
    # until a *new* pivot forms. Testing `close > last_ph` bar by bar instead
    # made `bos` flicker 0/1 every time price oscillated around the level —
    # 15-25 transitions a session, which is the over-signalling problem again.
    # Latching by pivot level gives one break per level, which is also how a
    # trader reads it: structure doesn't un-break on a pullback.
    ph_id = last_ph.ne(last_ph.shift()).cumsum()
    pl_id = last_pl.ne(last_pl.shift()).cumsum()
    broke_up = last_ph.notna() & (c > last_ph).groupby(ph_id).cummax().astype(bool)
    broke_down = last_pl.notna() & (c < last_pl).groupby(pl_id).cummax().astype(bool)
    sd = structure_dir.fillna(0)
    out["bos"] = pd.Series(
        np.where(broke_up & (sd >= 0), 1.0, np.where(broke_down & (sd <= 0), -1.0, 0.0)),
        index=df.index,
    ).where(last_ph.notna() | last_pl.notna())
    out["choch"] = pd.Series(
        np.where(broke_up & (sd < 0), 1.0, np.where(broke_down & (sd > 0), -1.0, 0.0)),
        index=df.index,
    ).where(last_ph.notna() | last_pl.notna())

    # opening-range width — day-type context for the ORB rules. A break out of
    # a 3 bps range is a different event from a break out of a 30 bps range.
    or15_forming = rth_min_since_open < 15
    or15_h = h.where(rth_mask & or15_forming).groupby(day).transform("max")
    or15_l = l.where(rth_mask & or15_forming).groupby(day).transform("min")
    out["or15_width_bps"] = (or15_h - or15_l) / c * 10_000

    # break-and-retest, short side: price closes below the OR15 high or the
    # prior-day low, pops back up to it, and fails. Picked on 55 sessions
    # (2026-10-25: ~35% Good at 1:3 vs ~24% random on held-out folds), but a
    # decade test on 2016-2026 Alpaca bars put it at 26.3% vs 25.4% random —
    # no edge. Kept as a readable chart setup, not a proven signal; see
    # "No rule has a proven edge" in the project doc. One OR'd feature
    # because rules can only AND.
    # The OR15 high only counts once the range is final — a retest of a
    # still-forming high is just price making the high.
    or15_final_h = or15_h.where(rth_min_since_open >= 15)
    prev_low_rth = prev_low.where(rth_mask)
    retest = np.zeros(len(df), bool)
    rth_pos = np.flatnonzero(rth_mask)
    rth_day = day.to_numpy()[rth_pos]
    cv, hv = c.to_numpy(), h.to_numpy()
    or15v, prevlv = or15_final_h.to_numpy(), prev_low_rth.to_numpy()
    for d in np.unique(rth_day):
        pos = rth_pos[rth_day == d]
        retest[pos] = (_retest_short(cv[pos], hv[pos], or15v[pos])
                       | _retest_short(cv[pos], hv[pos], prevlv[pos]))
    out["retest_short"] = retest.astype(float)

    # --- candlestick patterns, as binary 0/1 event features.
    #
    # These are the one place the Python and the Pine have to agree character
    # for character: every formula below is transcribed from
    # pinescript/candles_1.pine / _2 / _3, which is what the indicator actually
    # fires on. If the two definitions drift, the analysis scores an edge the
    # chart never draws. Change one, change both.
    #
    # Kept as independent booleans rather than one categorical code: the
    # if/else chain in the Pine only decides which *label* gets drawn when
    # several match, and that precedence is a display concern. The underlying
    # conditions are independent, and rules reference them one at a time.
    #
    # Multi-candle patterns are masked where the lookback would cross a session
    # boundary — c[1] at 9:30 is yesterday's 15:59 close, and an "engulfing"
    # built across the overnight gap is not a pattern, it is an artifact.
    o = df["open"]
    bar_range = h - l
    up_wick = h - pd.concat([c, o], axis=1).max(axis=1)
    dn_wick = pd.concat([c, o], axis=1).min(axis=1) - l
    body_hi = pd.concat([o, c], axis=1).max(axis=1)
    body_lo = pd.concat([o, c], axis=1).min(axis=1)
    bull, bear = c > o, c < o
    same_1 = day == day.shift(1)
    same_2 = same_1 & (day == day.shift(2))

    def _pat(cond, mask=None):
        """Binary feature: 1.0 fired, 0.0 didn't, NaN unknowable (the lookback
        crosses a session boundary). NaN rather than 0 so 'no prior bar' never
        reads as 'checked and absent' in the correlations."""
        v = cond.astype(float)
        return v if mask is None else v.where(mask)

    # 1-candle
    out["pat_doji"] = _pat((bar_range > 0) & (body <= bar_range * 0.1))
    out["pat_marubozu_bull"] = _pat(
        bull & (up_wick <= body * 0.05) & (dn_wick <= body * 0.05)
    )
    out["pat_marubozu_bear"] = _pat(
        bear & (up_wick <= body * 0.05) & (dn_wick <= body * 0.05)
    )
    out["pat_hammer"] = _pat(
        (bar_range > 0) & (dn_wick >= body * 2) & (up_wick <= body * 0.5)
        & (body <= bar_range * 0.4)
    )
    out["pat_shooting_star"] = _pat(
        (bar_range > 0) & (up_wick >= body * 2) & (dn_wick <= body * 0.5)
        & (body <= bar_range * 0.4)
    )

    # 2-candle
    bull_1 = bull.shift(1, fill_value=False)
    bear_1 = bear.shift(1, fill_value=False)
    body_hi_1, body_lo_1 = body_hi.shift(1), body_lo.shift(1)
    engulfs = (body_lo <= body_lo_1) & (body_hi >= body_hi_1)
    inside = (body_hi <= body_hi_1) & (body_lo >= body_lo_1)
    out["pat_bull_engulf"] = _pat(bear_1 & bull & engulfs, same_1)
    out["pat_bear_engulf"] = _pat(bull_1 & bear & engulfs, same_1)
    out["pat_bull_harami"] = _pat(bear_1 & bull & inside, same_1)
    out["pat_bear_harami"] = _pat(bull_1 & bear & inside, same_1)

    # 3-candle. The star patterns are the gap-free approximation the Pine
    # fragment uses — classic morning/evening stars need an overnight gap
    # between candles, which a continuous 1-minute RTH chart never produces.
    body_1, body_2 = body.shift(1), body.shift(2)
    bull_2 = bull.shift(2, fill_value=False)
    bear_2 = bear.shift(2, fill_value=False)
    mid_2 = (o.shift(2) + c.shift(2)) / 2
    out["pat_morning_star"] = _pat(
        bear_2 & (body_1 <= body_2 * 0.4) & bull & (body > body_1) & (c > mid_2),
        same_2,
    )
    out["pat_evening_star"] = _pat(
        bull_2 & (body_1 <= body_2 * 0.4) & bear & (body > body_1) & (c < mid_2),
        same_2,
    )
    out["pat_three_soldiers"] = _pat(
        bull_2 & bull_1 & bull
        & (c > c.shift(1)) & (c.shift(1) > c.shift(2))
        & (o > o.shift(1)) & (o.shift(1) > o.shift(2))
        & (o <= c.shift(1)) & (o.shift(1) <= c.shift(2)),
        same_2,
    )
    out["pat_three_crows"] = _pat(
        bear_2 & bear_1 & bear
        & (c < c.shift(1)) & (c.shift(1) < c.shift(2))
        & (o < o.shift(1)) & (o.shift(1) < o.shift(2))
        & (o >= c.shift(1)) & (o.shift(1) >= c.shift(2)),
        same_2,
    )

    # only meaningful during RTH — blank these out for pre/post-market bars
    out.loc[~rth_mask, [
        "dist_prev_day_high_bps", "dist_prev_day_low_bps",
        "dist_premkt_high_bps", "dist_premkt_low_bps",
        "dist_or5_high_bps", "dist_or5_low_bps",
        "dist_or15_high_bps", "dist_or15_low_bps",
        "dist_vwap_bps",
        "dist_swing_high_bps", "dist_swing_low_bps",
        "structure_dir", "bos", "choch", "or15_width_bps", "retest_short",
    ]] = np.nan

    return out


# Targets are either a signed move in bps or a categorical first-touch label.
# The two want different summaries — a mean bps figure is meaningless for a
# label, and a win rate is meaningless for a move — so each target declares
# which it is and run_analysis()/write_report() branch on it.
TARGET_KIND_BPS = "bps"
TARGET_KIND_LABEL = "label"


def target_kind(tcol):
    return TARGET_KIND_LABEL if tcol.startswith("barrier_") else TARGET_KIND_BPS


def compute_targets(df):
    """Forward outcomes. Only valid within the same session — rows whose
    horizon crosses a day boundary are NaN and get dropped later.

    Three families, in increasing order of how much they resemble a trade:

    - `fwd_*_bps`      where price ended up N minutes later. Path-blind.
    - `fwd_max/min_*`  the best and worst it got to along the way. Direction
                       neutral on purpose: for a long the max is the favourable
                       excursion and the min is the adverse one, and for a short
                       they swap, so one pair of columns serves both sides.
    - `barrier_*`      which of a profit target, a stop, or the time limit was
                       touched first. This is the only one that knows a trade
                       can be stopped out before it is right.
    """
    out = pd.DataFrame(index=df.index)
    c, h, l = df["close"], df["high"], df["low"]
    day = pd.Series(df.index.date, index=df.index)

    for hz in HORIZONS:
        fwd = c.shift(-hz) / c - 1
        same_day = day.shift(-hz) == day
        out[f"fwd_{hz}m_bps"] = np.where(same_day, fwd * 10_000, np.nan)

    # Forward excursion envelope. `fwd_max` is the old mfe_10m_bps under a name
    # that does not presume a direction; `fwd_min` is its missing counterpart,
    # and is what tells you an entry was underwater before it worked.
    hz = EXCURSION_HORIZON
    same_day = day.shift(-hz) == day
    fwd_max = h.rolling(hz).max().shift(-hz)
    fwd_min = l.rolling(hz).min().shift(-hz)
    out[f"fwd_max_{hz}m_bps"] = np.where(
        same_day, (fwd_max / c - 1) * 10_000, np.nan
    )
    out[f"fwd_min_{hz}m_bps"] = np.where(
        same_day, (fwd_min / c - 1) * 10_000, np.nan
    )

    # Triple-barrier labels, +1 the target was hit first, -1 the stop was,
    # 0 neither inside the window. Widths are ATR-scaled, so `tgt_bps`/`stp_bps`
    # vary bar to bar with realised volatility.
    atr_bps = (atr(df) / c) * 10_000
    tgt_bps = atr_bps * BARRIER_TARGET_ATR
    stp_bps = atr_bps * BARRIER_STOP_ATR
    hz = BARRIER_HORIZON
    # A long targets the upside and is stopped on the downside; a short is the
    # mirror image. Ties inside one bar go to the stop in both cases, which is
    # the `tie` side below, and the short label is negated so that +1 always
    # means "this trade won" rather than "price went up".
    out[f"barrier_long_{hz}m"] = _first_touch(
        df, hz, up_bps=tgt_bps, dn_bps=stp_bps, tie="down"
    )
    out[f"barrier_short_{hz}m"] = -_first_touch(
        df, hz, up_bps=stp_bps, dn_bps=tgt_bps, tie="up"
    )
    return out


# ----------------------------------------------------------------------
# Analysis
# ----------------------------------------------------------------------
def ols(X, y):
    """OLS via lstsq. Returns coefficients (incl. intercept) and R^2 fn."""
    Xd = np.column_stack([np.ones(len(X)), X])
    coef, *_ = np.linalg.lstsq(Xd, y, rcond=None)

    def r2(Xe, ye):
        Xe = np.column_stack([np.ones(len(Xe)), Xe])
        pred = Xe @ coef
        ss_res = np.sum((ye - pred) ** 2)
        ss_tot = np.sum((ye - ye.mean()) ** 2)
        return 1 - ss_res / ss_tot if ss_tot > 0 else np.nan

    return coef, r2


def outcome_summary(y):
    """Win/loss/timeout breakdown for a first-touch label target.

    `win_rate` deliberately excludes timeouts — it answers "when this resolved,
    how often was it right", which is the number a stop/target pair is chosen
    against. `resolved_rate` is reported alongside it so a flattering win rate
    on a handful of resolved bars cannot pass unnoticed.

    `expectancy_r` is the average outcome in units of the stop: a win pays the
    reward:risk ratio, a loss costs 1, a timeout is scored flat. It ignores
    commissions, slippage, and the option-premium path, so treat it as a
    ranking statistic between setups rather than as a P&L forecast.
    """
    wins = int((y > 0).sum())
    losses = int((y < 0).sum())
    timeouts = int((y == 0).sum())
    resolved = wins + losses
    rr = BARRIER_TARGET_ATR / BARRIER_STOP_ATR
    return {
        "wins": wins,
        "losses": losses,
        "timeouts": timeouts,
        "reward_risk": round(rr, 3),
        "win_rate": round(wins / resolved, 4) if resolved else None,
        "resolved_rate": round(resolved / len(y), 4) if len(y) else None,
        "expectancy_r": round((wins * rr - losses) / len(y), 4) if len(y) else None,
        "breakeven_win_rate": round(1 / (1 + rr), 4),
    }


def decile_table(feature, target, n=10):
    q = pd.qcut(feature, n, labels=False, duplicates="drop")
    tbl = target.groupby(q).agg(["mean", "count"])
    return [
        {"decile": int(d) + 1,
         "avg_move_bps": round(float(row["mean"]), 2),
         "n": int(row["count"])}
        for d, row in tbl.iterrows()
    ]


PATTERN_PREFIX = "pat_"


def pattern_features(cols):
    return [c for c in cols if c.startswith(PATTERN_PREFIX)]


def pattern_stats(sub, y, tcol):
    """Per-pattern hit rates. Binary event features need their own summary:
    `decile_table` can't split a mostly-zero column (qcut collapses it to one
    or two buckets), and a correlation over a pattern that fires on 0.3% of
    bars is noise with a decimal point. What reads instead is the thing a
    trader would ask — how often did it fire, and what happened when it did
    versus every other bar.

    Patterns that fired fewer than MIN_PATTERN_HITS times are dropped rather
    than reported with a wide error bar, since the routine treats whatever
    appears here as evidence.
    """
    is_label = target_kind(tcol) == TARGET_KIND_LABEL
    stats = {}
    for f in pattern_features(sub.columns):
        fired = sub[f] == 1
        n = int(fired.sum())
        if n < MIN_PATTERN_HITS:
            continue
        hit, rest = y[fired], y[~fired]
        entry = {
            "n": n,
            "base_rate": round(n / len(sub), 5),
        }
        if is_label:
            entry["outcome"] = outcome_summary(hit)
            entry["baseline"] = outcome_summary(rest)
        else:
            # _json_safe for the same reason safe_corr() exists: an all-NaN
            # slice would otherwise put a bare `NaN` token in the payload
            entry["avg_move_bps"] = _json_safe(round(float(hit.mean()), 2))
            entry["baseline_bps"] = _json_safe(round(float(rest.mean()), 2))
            entry["edge_bps"] = _json_safe(
                round(float(hit.mean() - rest.mean()), 2)
            )
        stats[f] = entry
    return stats


def run_analysis(bars):
    feats = compute_features(bars)
    targs = compute_targets(bars)
    if RTH_ONLY:
        mod = feats.index.hour * 60 + feats.index.minute
        mask = (mod >= 9 * 60 + 30) & (mod < 16 * 60)
        feats, targs = feats[mask], targs[mask]

    feature_cols = list(feats.columns)
    target_cols = list(targs.columns)
    data = pd.concat([feats, targs], axis=1).replace(
        [np.inf, -np.inf], np.nan
    )

    results = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "ticker": TICKER,
        "bars_analyzed": 0,
        "date_range": None,
        "targets": {},
        "notes": [],
    }

    for tcol in target_cols:
        # only require the target to be present — some features (e.g. the
        # premarket-based ones) are NaN until enough days have accumulated
        # post-market-hours data, and requiring every feature to be non-null
        # would silently shrink the usable window to just those days.
        # Missing feature values are zero-imputed after standardization below.
        sub = data[feature_cols + [tcol]].dropna(subset=[tcol])
        if len(sub) < MIN_ROWS:
            results["notes"].append(
                f"{tcol}: only {len(sub)} rows — skipped (min {MIN_ROWS})."
            )
            continue
        results["bars_analyzed"] = max(results["bars_analyzed"], len(sub))
        results["date_range"] = [
            str(sub.index.min().date()), str(sub.index.max().date())
        ]

        y = sub[tcol]
        # correlations — NaN (e.g. a feature that's still all-missing, like
        # premarket levels before enough days have accumulated) becomes
        # None rather than a bare NaN, since Python's json module emits
        # non-standard `NaN` tokens that JS's JSON.parse can't read.
        def safe_corr(f):
            r = sub[f].corr(y)
            return round(float(r), 4) if pd.notna(r) else None

        corrs = {f: safe_corr(f) for f in feature_cols}
        ranked = sorted(
            corrs.items(), key=lambda kv: -abs(kv[1]) if kv[1] is not None else 0
        )

        # time-based train/test split (never shuffle time series)
        split = int(len(sub) * (1 - TEST_FRACTION))
        train, test = sub.iloc[:split], sub.iloc[split:]

        # standardize on train stats so coefficients are comparable
        mu, sd = train[feature_cols].mean(), train[feature_cols].std()
        sd = sd.replace(0, np.nan)
        Xtr = ((train[feature_cols] - mu) / sd).fillna(0).values
        Xte = ((test[feature_cols] - mu) / sd).fillna(0).values

        coef, r2fn = ols(Xtr, train[tcol].values)
        r2_train = r2fn(Xtr, train[tcol].values)
        r2_test = r2fn(Xte, test[tcol].values)

        # decile tables for the 3 strongest features (skip anything with no
        # correlation at all — e.g. a feature that's still all-missing)
        deciles = {}
        # patterns are excluded here and summarized separately — see
        # pattern_stats(); a binary column has no deciles to speak of
        top3 = [
            f for f, corr in ranked
            if corr is not None and not f.startswith(PATTERN_PREFIX)
        ][:3]
        for fname in top3:
            deciles[fname] = decile_table(sub[fname], y)

        results["targets"][tcol] = {
            "n": len(sub),
            "kind": target_kind(tcol),
            "outcome": outcome_summary(y) if target_kind(tcol) == TARGET_KIND_LABEL else None,
            "correlations": ranked,
            "regression": {
                "intercept_bps": round(float(coef[0]), 3),
                "std_coefficients_bps": {
                    f: round(float(c), 3)
                    for f, c in zip(feature_cols, coef[1:])
                },
                "r2_train": round(float(r2_train), 5),
                "r2_test": round(float(r2_test), 5),
            },
            "deciles": deciles,
            "patterns": pattern_stats(sub, y, tcol),
        }

    return results


# ----------------------------------------------------------------------
# Report
# ----------------------------------------------------------------------
def write_report(results):
    lines = [
        f"SMAUG PIPELINE REPORT — {results['generated_at']}",
        f"Ticker: {results['ticker']}  |  Bars: {results['bars_analyzed']}"
        f"  |  Range: {results['date_range']}",
        "",
    ]
    for tcol, t in results["targets"].items():
        is_label = t.get("kind") == TARGET_KIND_LABEL
        unit = "" if is_label else " bps"
        lines.append(f"=== TARGET: {tcol} (n={t['n']}) ===")
        o = t.get("outcome")
        if o:
            lines.append(
                f"  Outcome: {o['wins']} win / {o['losses']} loss /"
                f" {o['timeouts']} timeout   (resolved"
                f" {(o['resolved_rate'] or 0) * 100:.1f}% of bars)"
            )
            wr = o["win_rate"]
            lines.append(
                f"  Win rate {wr:.4f}" if wr is not None else "  Win rate n/a"
            )
            lines.append(
                f"  vs breakeven {o['breakeven_win_rate']:.4f}"
                f" at {o['reward_risk']:.2f}:1   |   expectancy"
                f" {o['expectancy_r']:+.4f}R per bar"
            )
        reg = t["regression"]
        lines.append(
            f"  R2 train {reg['r2_train']:.4f} | R2 TEST {reg['r2_test']:.4f}"
            "   (test is what matters)"
        )
        lines.append("  Correlations (|r| ranked):")
        for f, r in t["correlations"]:
            lines.append(f"    {f:>18}: {r:+.4f}" if r is not None else f"    {f:>18}:      n/a")
        lines.append(
            "  Std. coefficients ("
            + ("label units" if is_label else "bps")
            + " per 1-sigma of feature):"
        )
        for f, c in reg["std_coefficients_bps"].items():
            lines.append(f"    {f:>18}: {c:+.3f}")
        for fname, tbl in t["deciles"].items():
            lines.append(f"  Deciles of {fname} -> avg {tcol}:")
            for row in tbl:
                lines.append(
                    f"    D{row['decile']:>2}: {row['avg_move_bps']:+7.2f}{unit}"
                    f"  (n={row['n']})"
                )
        pats = t.get("patterns") or {}
        if pats:
            lines.append(
                "  Candlestick patterns (fired vs. every other bar):"
            )
            for fname, ps in sorted(
                pats.items(), key=lambda kv: -kv[1]["n"]
            ):
                if is_label:
                    hit, base = ps["outcome"], ps["baseline"]
                    wr = hit["win_rate"]
                    bwr = base["win_rate"]
                    shown = f"{wr:.4f}" if wr is not None else "n/a"
                    vs = f"{bwr:.4f}" if bwr is not None else "n/a"
                    lines.append(
                        f"    {fname:>20}: n={ps['n']:<5} win {shown}"
                        f"  vs {vs} baseline"
                        f"  |  expectancy {hit['expectancy_r']:+.4f}R"
                    )
                else:
                    num = lambda x: f"{x:+7.2f}" if x is not None else "    n/a"
                    lines.append(
                        f"    {fname:>20}: n={ps['n']:<5}"
                        f" {num(ps['avg_move_bps'])} bps"
                        f"  vs {num(ps['baseline_bps'])} baseline"
                        f"  (edge {num(ps['edge_bps']).strip()})"
                    )
        lines.append("")
    if results["notes"]:
        lines.append("Notes:")
        lines += [f"  - {n}" for n in results["notes"]]
    text = "\n".join(lines)
    with open(REPORT_TXT, "w") as f:
        f.write(text)
    return text


def write_bars_json(bars):
    """Raw 1-min OHLCV + computed indicator features for the retained
    window, for the webapp's candlestick chart and raw-data table.
    Features are computed on the full series first (EMA/RSI need
    warmup) then filtered to RTH, same order as run_analysis()."""
    feats = compute_features(bars)
    feature_cols = list(feats.columns)
    combined = bars.join(feats)
    if RTH_ONLY:
        mod = combined.index.hour * 60 + combined.index.minute
        mask = (mod >= 9 * 60 + 30) & (mod < 16 * 60)
        combined = combined[mask]
    rows = []
    for ts, r in combined.iterrows():
        row = [ts.isoformat(), round(float(r.open), 4), round(float(r.high), 4),
               round(float(r.low), 4), round(float(r.close), 4), int(r.volume)]
        for f in feature_cols:
            v = r[f]
            row.append(None if pd.isna(v) else round(float(v), 4))
        rows.append(row)
    with open(BARS_JSON, "w") as f:
        json.dump({"ticker": TICKER, "feature_cols": feature_cols, "bars": rows}, f)


# ----------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------
# ----------------------------------------------------------------------
# Auto-grading the indicator's signals into training_examples
# ----------------------------------------------------------------------
_RULE_OPS = {
    "<": lambda a, b: a < b,
    "<=": lambda a, b: a <= b,
    ">": lambda a, b: a > b,
    ">=": lambda a, b: a >= b,
}


def load_latest_entry_model():
    """Newest entry_models row (rules + generated_at), or None. The table is
    owner-only; the service-role key bypasses RLS to read it."""
    resp = requests.get(
        f"{SUPABASE_URL}/rest/v1/entry_models",
        headers=_supabase_headers(),
        params={"select": "rules,generated_at", "order": "generated_at.desc", "limit": 1},
        timeout=30,
    )
    _raise_for_status(resp)
    rows = resp.json()
    return rows[0] if rows else None


def _rules_hold(feats, rules):
    """Per-bar boolean for an and-ed rule list. Mirrors rulesHold() in the
    webapp's Indicator Preview: an empty list never fires, and a missing or
    NaN feature fails its rule rather than firing on no evidence."""
    out = pd.Series(False, index=feats.index)
    if not isinstance(rules, list) or not rules:
        return out
    out[:] = True
    for r in rules:
        fn = _RULE_OPS.get(r.get("op"))
        col = r.get("feature")
        if fn is None or col not in feats.columns:
            return pd.Series(False, index=feats.index)
        v = feats[col].astype(float)
        with np.errstate(invalid="ignore"):
            out &= v.notna() & fn(v, float(r["value"]))
    return out


def _setups(side):
    """A side is one and-ed rule list (the original format) or a list of named
    setups [{"name", "rules"}] that fires when ANY setup holds. Returns
    [(name or None, rules)]. Mirrors ruleSetups() in the webapp."""
    if not isinstance(side, list) or not side:
        return []
    if all(isinstance(x, dict) and isinstance(x.get("rules"), list) for x in side):
        return [(x.get("name") or f"setup {i + 1}", x["rules"]) for i, x in enumerate(side)]
    return [(None, side)]


def derive_signals(feats, rules):
    """(ts, direction, setup) for every L/S the indicator prints in one
    session. Edge-triggered like markers.pine and deriveSignals() in the
    webapp: a signal is the bar where a side BECOMES true, not every bar it
    stays true. A side is on when any of its setups holds, and the edge is on
    the side as a whole (Pine: longEntry = setupA or setupB); `setup` names
    the first setup holding on the signal bar (None for a plain rule list)."""
    sigs = []
    for key, direction in (("long_entry", "Long"), ("short_entry", "Short")):
        setups = [(name, _rules_hold(feats, r)) for name, r in _setups(rules.get(key))]
        if not setups:
            continue
        on = pd.Series(False, index=feats.index)
        for _, held in setups:
            on |= held
        edge = on & ~on.shift(1, fill_value=False)
        for ts in feats.index[edge]:
            name = next(n for n, held in setups if held.loc[ts])
            sigs.append((ts, direction, name))
    return sorted(sigs, key=lambda x: (x[0], x[1]))


def _first_touch_dollars(path, entry, direction, stop, target):
    """Walk `path` bar by bar from `entry` and report which of the stop
    (`stop` dollars against) or target (`target` dollars in favour) is hit
    first: ("target", ts), ("stop", ts), or (None, None) if the session ends
    first. A bar whose range spans both resolves to the stop, the same
    pessimistic tie rule as _first_touch()."""
    sign = 1.0 if direction == "Long" else -1.0
    for ts, bar in path.iterrows():
        best = (bar.high - entry) if sign > 0 else (entry - bar.low)
        worst = (entry - bar.low) if sign > 0 else (bar.high - entry)
        if worst >= stop:
            return "stop", ts
        if best >= target:
            return "target", ts
    return None, None


def grade_signal(path, entry, direction):
    """("Bad", None), ("Good", exit_ts), or (None, None) for the gap between.
    Bad and Good can't both hold — see AUTO_* constants."""
    hit, _ = _first_touch_dollars(path, entry, direction, AUTO_BAD_STOP, AUTO_BAD_TARGET)
    if hit == "stop":
        return "Bad", None
    hit, ts = _first_touch_dollars(path, entry, direction, AUTO_GOOD_STOP, AUTO_GOOD_TARGET)
    if hit == "target":
        return "Good", ts
    return None, None


def auto_grade_latest_session(bars, feats, model):
    """training_examples rows for the latest session's graded L/S signals.

    Uses the newest entry_models rules, which at pipeline time (after the
    close) is the indicator the trader had on the chart that session. The
    signal fires at the candle's close, so the fill is the next bar's open,
    and the path runs from that bar to the RTH close — same-session only.
    `entry_at` is the signal candle, so the routine's snapshot join lands on
    the bar the rules actually fired on."""
    if bars.empty or not model or not model.get("rules"):
        return []
    session = bars.index[-1].date()
    day = bars[bars.index.date == session]
    mod = day.index.hour * 60 + day.index.minute
    rth = (mod >= 9 * 60 + 30) & (mod < 16 * 60)
    rth_bars = day[rth]
    rows = []
    for ts, direction, setup in derive_signals(feats.loc[day.index], model["rules"]):
        if ts not in rth_bars.index:
            continue  # premarket signal — not a tradeable 0DTE entry
        path = rth_bars[rth_bars.index > ts]
        if path.empty:
            continue
        entry = float(path.iloc[0].open)
        quality, exit_ts = grade_signal(path, entry, direction)
        if quality is None:
            continue
        if quality == "Good":
            outcome = (f"+${AUTO_GOOD_TARGET:.2f} at {exit_ts:%H:%M} "
                       f"before -${AUTO_GOOD_STOP:.2f}")
        else:
            outcome = f"-${AUTO_BAD_STOP:.2f} before +${AUTO_BAD_TARGET:.2f}"
        rows.append({
            "user_id": OWNER_USER_ID,
            "entry_at": ts.isoformat(),
            "exit_at": exit_ts.isoformat() if exit_ts is not None else None,
            "ticker": TICKER,
            "direction": direction,
            "quality": quality,
            "strategy": AUTO_STRATEGY,
            "notes": (f"Auto-graded {direction} signal at {ts:%H:%M} ET · "
                      + (f'setup "{setup}" · ' if setup else "") +
                      f"fill {entry:.2f} (next open) · {outcome} · "
                      f"model {model.get('generated_at')}"),
        })
    return rows


def insert_auto_examples_supabase(rows):
    """Insert, skipping any signal that already has a row — a label the trader
    set by hand in the Indicator Preview always wins over the auto grade, and
    re-running the pipeline on the same session is a no-op."""
    if not rows:
        return
    resp = requests.post(
        f"{SUPABASE_URL}/rest/v1/training_examples",
        headers=_supabase_headers(prefer="resolution=ignore-duplicates,return=minimal"),
        params={"on_conflict": "user_id,entry_at,direction"},
        json=rows,
        timeout=30,
    )
    _raise_for_status(resp)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-fetch", action="store_true",
                    help="skip yfinance, analyze stored data only")
    ap.add_argument("--synthetic", action="store_true",
                    help="use fake data (smoke test, no network)")
    args = ap.parse_args()

    if args.synthetic:
        n = upsert_bars_supabase(synthetic_bars())
        print(f"[synthetic] upserted {n} fake bars")
    elif not args.no_fetch:
        try:
            df = fetch_recent_bars()
            n = upsert_bars_supabase(df)
            print(f"fetched + upserted {n} bars to Supabase")
        except Exception as e:
            print(f"WARNING: fetch failed ({e}); analyzing stored data only",
                  file=sys.stderr)

    dropped, pinned = prune_old_bars_supabase()
    print(f"pruned {dropped} stale session(s); kept {pinned} pinned by training examples")
    if not args.synthetic:
        print(f"pruned {prune_old_auto_examples_supabase()} Auto example(s) "
              f"older than {AUTO_RETENTION_DAYS} days")

    bars = load_all_bars_supabase()
    if len(bars) < MIN_ROWS:
        print(f"Only {len(bars)} bars stored — need {MIN_ROWS}+. "
              "Run daily to accumulate.", file=sys.stderr)
        sys.exit(1)

    feats = compute_features(bars)
    n_feat = upsert_features_supabase(bars, feats)
    print(f"upserted features for {n_feat} bars")

    # never on --synthetic: fake bars must not become training examples
    if not args.synthetic:
        graded = auto_grade_latest_session(bars, feats, load_latest_entry_model())
        insert_auto_examples_supabase(graded)
        good = sum(r["quality"] == "Good" for r in graded)
        print(f"auto-graded {len(graded)} signal(s): {good} Good, {len(graded) - good} Bad")

    results = run_analysis(bars)
    insert_analysis_run_supabase(results)
    print("inserted analysis_runs row")

    with open(RESULTS_JSON, "w") as f:
        json.dump(results, f, indent=1)
    print(f"wrote local {RESULTS_JSON} (debug only, not committed)")

    write_bars_json(bars)
    print(f"wrote local {BARS_JSON} (debug only, not committed)")
    print()
    print(write_report(results))


if __name__ == "__main__":
    main()
