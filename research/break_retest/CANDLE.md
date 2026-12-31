# Retest candle test

The live scanner (`midday_review.py`) only confirms a retest on a wick rejection: a close in the outer third of the candle, with a wick at least as big as the body. On 2026-12-30 it skipped a SPY short at the opening-range low because the retest candle was a solid red bar (body 70% of range). Should a strong body count too?

## Plan (written 2026-12-30, before any result)

**Change tested, and nothing else:** a retest candle also counts when it closes in the outer third in the trade's direction and its body is at least half its range. Levels, window, break, stop, exits and filters stay as they are live.

**Period and symbols:** discovery, 2016-03 to 2023-12, the scanner's 13 symbols. Same data, exits and edge measure as `README.md`.

**Rules:**
1. **It has an edge** if, for the loose rule, the one-sided lower bound on edge at 0.10 / 13 tries is above zero and average R after 2 bp is positive, on tradable setups or on setups that passed every filter.
2. **It may go in the scanner** only if body-confirmed setups aren't clearly worse than wick-confirmed ones (95% interval for the difference in edge not entirely below zero). If so it's the trader's call, weighed against how many setups it adds.

SPY on its own is reported for description only.
