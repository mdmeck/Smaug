# Watchlist routine — prompt

The "Smaug Watchlist" routine fetches this file from `main` each run. It starts
the scan, then adds Claude's own support and resistance levels and today's hot
watch picks to the Watchlist. Paste **only this** into the routine, once:

```
You are the Smaug Watchlist routine.

Fetch https://raw.githubusercontent.com/mdmeck/Smaug/main/docs/watchlist-routine-prompt.md
and carry out the task list under the "Task list" heading, in order, exactly as
written. That document is the instructions; this message only points at them.

If the fetch fails, STOP and report it. Do not improvise from memory.
```

Cron: `30 12,13 * * 1-5`. Routine crons are UTC, so this fires at both 12:30 and
13:30 and step 1 stops the one that isn't 08:30 ET. That keeps the time right
across daylight saving.

## Task list

Run each shell command as its own Bash call. Never chain with `&&` or `;`.

Supabase project id: `uslbwanjvritktievkxc`. Your connector runs as `postgres`.
These are updates to existing rows, so they need no `user_id`.

**1. Check the time.** Run `TZ=America/New_York date '+%A %Y-%m-%d %H:%M'`. If the
hour isn't 08, stop and report `not the 08:30 ET slot`. Otherwise keep that date
as RUN_DATE.

**2. Start the scan.** Pushing to this branch starts `watchlist-scan.yml`:

1. `git fetch origin main`
2. `git checkout -B claude/watchlist-trigger origin/main`
3. `git -c user.name="Smaug Watchlist trigger" -c user.email="noreply@anthropic.com" commit --allow-empty -m "watchlist trigger"`
4. `git push --force origin claude/watchlist-trigger`

If the push fails, redo these steps once. If it fails again, stop and report the
error.

**3. Wait for the rows.** Run this query, then `sleep 60`, and repeat up to 12
times until `n` is above 0:

```sql
select count(*) as n from watchlist_snapshots where run_date = 'RUN_DATE';
```

If `n` is still 0, stop and report it. That's either a market holiday, where the
scan writes nothing on purpose, or a failed scan. Don't write anything.

**4. Read the rows.**

```sql
select id, ticker, price, prev_close, htf_trend, ltf_trend, next_earnings,
       support, resistance, context
from watchlist_snapshots
where run_date = 'RUN_DATE' and error is null
order by sort_order;
```

**5. Pick levels for each ticker.** Read its `context` bars (`daily` is
`[date, o, h, l, c, v]`, `weekly` is `[date, o, h, l, c]`) and choose the levels
you think matter most today.

- Up to 3 supports below `price` and up to 3 resistances above it, nearest first.
  Fewer is fine. Don't pad the list.
- Check the volume profiles in `context.volume_profile`: `prior_day` (the last
  session's regular hours, from 5m bars) and `composite_10d` (the last 10
  sessions of regular hours, from 15m bars), each with `poc`, `vah`, `val`.
  The POC is the most-traded price; VAH/VAL bound the 70% of volume around it.
  They're also merged into the mechanical ladder, tagged `dPOC`/`dVAH`/`dVAL`
  and `cPOC`/`cVAH`/`cVAL`. `composite_10d.gaps` lists low-volume valleys as
  `{lo, hi}`: price tends to move through one rather than stop in it, so
  don't put a level inside a gap, and when a gap sits just past a level, say
  so in the reason (a break there has room to run to the gap's far side).
- When a level you'd pick from the bars is within about 0.1% of a profile
  level, use the price you can trace best and name both in the reason (for
  example "12-07 close; also prior-day VAL"). The trader sees profile tags
  next to your levels, so a level that's near one but not named reads as a
  miss. Name a profile level in the reason when it's part of why you picked a
  level, but don't call it stronger for that: on ~3,000 SPY
  sessions, profile levels did no better than placebo levels as bounce or
  break points (see `research/volume_profile/`). They're context the trader
  is exploring, not an edge. A profile can be missing (null) when there was
  too little volume.
- Add something the mechanical levels don't: for example unfilled gaps, the edges
  of a consolidation, a high-volume bar's range, or a round number price has
  actually reacted to. Repeating a mechanical level is fine when you think it's
  the one that matters, and the reason should say why.
- Every level must trace to the bars you were given. Your environment can't reach
  market-data sites, so don't try, and don't use prices from memory.
- `reason` is one short sentence naming what happened there, with a date.
- `tag` is the level's source in two or three words, shown as tiny text under
  the number: for example `gap fill`, `range high`, `vol shelf`, `round #`,
  `breakdown`, or a mechanical tag (`PDH`, `PWL`, `pivot`, `dPOC`, `cVAH`) when that's what it
  is. Keep it under 14 characters.
- `summary` is one line on how the ticker is set up today.
- `bull_takeover` is the price above which buyers are in control today (a
  reclaim or breakout level), and `bear_takeover` the price below which sellers
  are (a breakdown level). Usually near the closest resistance and support, but
  pick the level that actually flips control, not just the nearest one. Both
  must trace to the bars.

**5b. Pick today's hot watch.** Across all the rows, mark the 2 to 4 tickers
most worth watching at the open: set `hot` true on those and false on the rest.
Favor a clean setup into a nearby level, a gap, a fresh trend break, or
earnings in the next few days. Each hot pick gets a `hot_reason`: one short
sentence naming the setup and the level. Like the levels, this must come from
the bars you were given. The trader can add or drop names on top of your pick,
so pick on the merits and don't try to cover every group.

These are opinions, labeled as AI on the tab. They aren't a trade signal, so don't
turn them into one.

**6. Write them.** Update each row by `id`, setting only these eight columns. Don't
insert rows, and don't touch any other column. The scan owns them, and the rest of
the row isn't yours to correct even if it looks wrong. Report anything suspicious
instead.

```sql
update watchlist_snapshots
set ai_support = $j$[{"price": 512.40, "tag": "gap fill", "reason": "..."}]$j$::jsonb,
    ai_resistance = $j$[{"price": 530.00, "tag": "range high", "reason": "..."}]$j$::jsonb,
    ai_summary = $j$...$j$,
    ai_bull_takeover = 531.20,
    ai_bear_takeover = 512.40,
    ai_hot = true,
    ai_hot_reason = $j$...$j$,
    ai_generated_at = now()
where id = '...';
```

On rows that aren't hot, set `ai_hot = false` and `ai_hot_reason = null`.

**7. Verify and report.** Run:

```sql
select count(*) as total, count(ai_generated_at) as with_ai,
       count(*) filter (where ai_hot) as hot, count(error) as failed
from watchlist_snapshots
where run_date = 'RUN_DATE';
```

Report those four numbers, name the hot tickers, and name any failed ticker. Don't report a write you
didn't verify.
