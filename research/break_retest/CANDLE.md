# Retest candle test

The live scanner (`midday_review.py`) only confirms a retest on a wick rejection: a close in the outer third of the candle, with a wick at least as big as the body. On 2026-12-30 it skipped a SPY short at the opening-range low because the retest candle was a solid red bar (body 70% of range). Should a strong body count too?

## Plan (written 2026-12-30, before any result)

**Change tested, and nothing else:** a retest candle also counts when it closes in the outer third in the trade's direction and its body is at least half its range. Levels, window, break, stop, exits and filters stay as they are live.

**Period and symbols:** discovery, 2016-03 to 2023-12, the scanner's 13 symbols. Same data, exits and edge measure as `README.md`.

**Rules:**
1. **It has an edge** if, for the loose rule, the one-sided lower bound on edge at 0.10 / 13 tries is above zero and average R after 2 bp is positive, on tradable setups or on setups that passed every filter.
2. **It may go in the scanner** only if body-confirmed setups aren't clearly worse than wick-confirmed ones (95% interval for the difference in edge not entirely below zero). If so it's the trader's call, weighed against how many setups it adds.

SPY on its own is reported for description only.

## Results (2026-12-30)

[Run 52869196885](https://github.com/mdmeck/Smaug/actions/runs/52869196885): 1,973 sessions, 13 symbols. The live rule reproduced the 2026-12-15 run (43,264 setups against 43,262, edge -0.042 both times).

| Setups | n | Win % | Net of 2 bp | Edge | 95% CI | Floor |
|---|---|---|---|---|---|---|
| Tradable, live rule | 43,264 | 36.2 | -0.276 | -0.042 | -0.062 to -0.021 | -0.067 |
| Tradable, loose rule | 79,186 | 35.2 | -0.226 | -0.030 | -0.045 to -0.015 | -0.049 |
| Passed every filter, live rule | 2,288 | 37.2 | -0.224 | -0.016 | -0.106 to +0.079 | -0.125 |
| Passed every filter, loose rule | 4,455 | 35.7 | -0.200 | -0.018 | -0.081 to +0.047 | -0.096 |

**Against the rules:**
1. **No edge.** The loose rule's floor is below zero and it loses after costs, on both sets.
2. **Body candles aren't worse than wicks:** +0.019R (95% CI -0.011 to +0.050) on tradable setups. So adding them is the trader's call, but it raises the setup count by 83% (95% for setups passing every filter) for no gain.

Tradable setups under either rule did slightly worse than random direction, even before costs. On SPY alone (description only) the loose rule scored -0.016R against +0.003R live.
