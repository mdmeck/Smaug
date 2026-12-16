# Break-and-retest settings test

Do the two detector changes of 2026-12-14 (entries until 13:00 instead of 11:30, and tight level merging) hold up over years, and does it help when levels sit close together?

`backtest.py` replays `midday_review.py`'s own detector on Alpaca 1-minute bars. `--selftest` fails if the two ever disagree. It writes nothing to Supabase. Run it with `.github/workflows/br-backtest.yml`.

## Plan (written 2026-12-15, before any multi-year result)

**Already seen:** 10 Yahoo sessions (2026-12-01 to 12-14). The tight merge roughly doubled the setups and lowered their average; the gain among passing setups came from one day.

**Periods,** from the guardrails in `docs/strategy-break-retest.md`:
- **Choose on discovery,** 2016-03 to 2023-12. Looks there are unlimited.
- **Confirm on the last develop year,** 2025-02-25 to 2026-02-24, and only for a setting that passes discovery. That look is counted.
- The sealed holdout (2026-02-25 to 2026-11-10) is refused in code.

**Settings:**

| Setting | Entries until | Levels merge within |
|---|---|---|
| old | 11:30 | 0.25 x daily ATR |
| 1 PM window only | 13:00 | 0.25 x daily ATR |
| tight merge only | 11:30 | 0.1 x 1-minute ATR |
| both (live) | 13:00 | 0.1 x 1-minute ATR |
| both + confluence | 13:00 | 0.1 x 1-minute ATR, and at least two named levels within 0.05 x daily ATR |

**Measure:** edge in R, meaning the trade's R minus the average of going long and short at the same minute with the same stop distance and exits.

**Pass rules:**
1. **A setting has an edge** if the one-sided 99% lower bound on its edge is above zero (0.10 / 10 tries: five settings, each on tradable setups and on setups that passed every filter), and its average R is still positive after 2 bp of cost.
2. **Tight merge:** go back to the wide merge only if the 95% interval for tight minus wide is entirely below zero.
3. **1 PM window:** go back to 11:30 only if the 95% interval for later minus earlier entries is entirely below zero.

**Known limits:** shares, not options, so no spread or decay beyond the 2 bp. Earnings and FOMC days aren't removed. The symbols were picked recently, partly because they moved, which flatters the older years; the long/short control removes drift but not that choice.

## Results (2026-12-15, discovery only)

**No setting has an edge, with or without the filters.** [Run 49687289788](https://github.com/mdmeck/Smaug/actions/runs/49687289788), commit `8fd6a12`: 1,973 sessions, 13 symbols. Every trade is in the run's artifact until GitHub expires it.

| Setting | Tradable setups | Net R | Edge | Floor | Passed every filter | Net R | Edge | Floor |
|---|---|---|---|---|---|---|---|---|
| old | 14,293 | -0.195 | -0.007 | -0.046 | 831 | -0.200 | -0.006 | -0.166 |
| 1 PM window only | 19,169 | -0.250 | -0.022 | -0.058 | 1,313 | -0.198 | +0.014 | -0.118 |
| tight merge only | 32,517 | -0.222 | -0.034 | -0.061 | 1,574 | -0.192 | -0.012 | -0.139 |
| both (live) | 43,262 | -0.276 | -0.042 | -0.066 | 2,288 | -0.224 | -0.016 | -0.120 |
| both + confluence | 16,185 | -0.280 | -0.041 | -0.081 | 714 | -0.231 | +0.062 | -0.131 |

Net R is after 2 bp round trip. Before costs every average is within 0.04R of zero.

| Difference in edge (tradable) | R | 95% CI |
|---|---|---|
| Tight minus wide merge | -0.020 | -0.049 to +0.008 |
| 11:30-13:00 minus earlier entries | -0.033 | -0.079 to +0.014 |
| Confluent minus lone levels | +0.001 | -0.041 to +0.044 |
| Passed minus failed a filter | +0.028 | -0.064 to +0.123 |

**Against the pass rules:**
1. No setting passes, so the confirmation year wasn't run and no develop look was spent.
2. The tight merge stays: not clearly worse. It does produce about 2.3 times as many setups for no better average.
3. The 1 PM window stays: not clearly worse.

**Reading it:** a detected setup, including one that passed every filter, is a chart-reading aid and not evidence for a trade. This tests the coded rules on shares. It doesn't test the trader's own selection among setups, or option prices.

**Run history:** the first run (49686404472) crashed before producing any result, on PLTR having no bars in 2016. The fix skips unlisted symbols; settings and pass rules didn't change.
