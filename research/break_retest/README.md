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
