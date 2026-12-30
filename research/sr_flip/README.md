# Support-turned-resistance retest test (SPY)

Does a retest of a level that flipped from support to resistance (or the mirror) beat random direction over years of SPY?

`backtest.py` pulls Alpaca 1-minute bars (SIP, split-adjusted), writes a report and touches nothing else. Run it with `.github/workflows/sr-flip-backtest.yml`.

## Plan (written 2026-12-30, before any multi-year result)

**Rule under test (shorts; longs are the same code on mirrored prices):**
- **Zone:** at least 2 regular-hours swing lows within $0.15, from the prior session or earlier today, with at least 2 swing highs at the same price before the support completed. A swing point is the extreme of 5 bars either side and counts only once those later bars exist.
- **Trigger:** the indicator's own `_retest_short()`: a close $0.10 below the zone, a high back within $0.10 of it inside **30 bars** and at most 3 bars ago, and a close $0.10 below again.
- **Trade:** in at the next open. Stop $0.05 past the zone's top or the retest's high, whichever is further. Target **3R**. Otherwise out at the close. A bar touching both is a stop.
- Dollar amounts are scaled so each day trades as if SPY were at $736, the price they were set at.

**Period:** 2016-01-04 to 2023-12-31, the discovery period in `docs/strategy-break-retest.md`. No other period is offered.

**Measure:** edge in R, meaning the trade's R minus the average of going long and short at the same minute with the same stop distance and target. Days are resampled, because one zone fires several times a day.

**Pass:** both must hold for the rule above, longs and shorts together.
1. The one-sided 99.1% lower bound on its edge is above zero (0.10 / 11 tries: 10 from `research/break_retest`, plus this).
2. Average R is positive after 0.6 bp round trip, roughly a one-cent option spread plus commission at 0.5 delta. The 2 bp share figure used in `research/break_retest` is reported next to it.

Other windows, targets and rules in the report are for description and can't pass.

**Already seen:** the 100 stored sessions, 2026-07-20 to 2026-12-29, where these settings were chosen after looking at about 40 combinations. The rule made +0.066R of edge there (95% CI -0.10 to +0.23, 753 trades), and +0.025R with the price scaling used here. Two warnings from that sample:
- It's fragile. Letting the swing highs come after the support, a small change, took the edge to zero.
- Most of those sessions fall inside the sealed holdout (2026-02-25 to 2026-11-10), so for this rule that holdout is no longer unseen.

**Known limits:** SPY shares, not options, so no decay and only a flat allowance for spread. Overlapping signals are all counted, which a single trader couldn't take.

## Results (2026-12-30)

**Fail: no edge.** [Run 52779353599](https://github.com/mdmeck/Smaug/actions/runs/52779353599): 2,011 sessions, 20,745 trades.

| | n | Win % | Avg R | Edge | 95% CI | Floor | Net 0.6 bp | Net 2 bp | Years edge > 0 |
|---|---|---|---|---|---|---|---|---|---|
| Rule under test | 20,745 | 27.1 | -0.016 | -0.001 | -0.032 to +0.031 | -0.039 | -0.126 | -0.383 | 3/8 |
| Shorts | 11,061 | 26.1 | -0.043 | -0.023 | -0.077 to +0.029 | -0.085 | -0.154 | -0.411 | 3/8 |
| Longs | 9,684 | 28.2 | +0.016 | +0.025 | -0.033 to +0.083 | -0.046 | -0.094 | -0.350 | 5/8 |

- Both pass rules failed. The +0.066R on the 100 stored sessions didn't carry over.
- Described only: windows of 15 and 60 bars, a 2R target, support without prior resistance, OR15 retests and OR15 breakouts all landed between -0.015R and +0.006R of edge. Their intervals all include zero.
- This tests the coded zones on SPY shares. It doesn't test the trader's own choice among zones, or other symbols.
