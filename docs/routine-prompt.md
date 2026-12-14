# Smaug daily routine — prompt

## What to actually paste into the routine

Paste **only this**, once. It fetches everything else at run time, so editing
this file or the spec and committing is enough to change routine behavior —
there is nothing to re-paste, ever:

```
You are the Smaug daily routine.

Fetch https://raw.githubusercontent.com/mdmeck/Smaug/main/docs/routine-prompt.md
and carry out the task list under the "Task list" heading, in order, exactly as
written. That document is the instructions; this message only points at them.

If the fetch fails, STOP and report it. Do not improvise the routine from
memory — writing to the wrong tables is worse than not running.
```

### Why the bootstrap exists

The task list below used to be pasted in full, with only the *spec* fetched at
run time. That fixed spec staleness but not task staleness: on 2026-08-04 the
routine wrote `daily_briefs` and `entry_models` normally while `trade_feedback`
sat empty, because PART 3 had been added to this file a few days earlier and
the pasted copy predated it. Reads and most writes looked healthy, so nothing
surfaced the gap — the same asymmetric failure as the `user_id` bug. Now the
only thing that can go stale is the one paragraph above, which contains no
task-specific detail at all.

---

## Task list

=== PART 0: LOAD THE SPEC ===

Before anything else, fetch:
`https://raw.githubusercontent.com/mdmeck/Smaug/main/docs/smaug-project-knowledge.md`

That document is the authoritative specification for everything below — table schemas, feature and target definitions, how to join training examples, and the PineScript assembly contract. This prompt is the task list; that document is the reference. Where the two disagree, the fetched document wins.

If the fetch fails, STOP and report it. Do not proceed from memory or from a cached copy — this spec changes regularly, and running against a stale reading has previously written broken data and silently failed for days.

**Critical, and the single most common failure:** your Supabase connector authenticates as the `postgres` role, so `auth.uid()` evaluates to NULL. Reads work fine (RLS is bypassed), but every INSERT into `daily_briefs`, `entry_models`, `trade_feedback`, or `training_examples` must pass `user_id` explicitly or it fails a NOT NULL violation:

```
user_id = c0b48756-5f94-4862-886a-8ecdb7099ef6
```

Omitting it does not error visibly at the reasoning level — reads keep looking healthy while nothing is ever written. If a write fails, report the error; never report success you did not verify.

=== PART 1: MORNING BRIEF ===

**Anchor to today before researching anything.** State today's date (Eastern) and the Monday–Friday of the week that *contains* it — that week, and only that week, is what the calendar covers. Every dated row below must fall inside it. Never write the following week, and never treat "the week" as "the week ahead": on 2026-09-11, a Friday with CPI at 8:30, a run wrote the next week's calendar instead. Every row carried a plausible weekday name, so the grid painted next week's FOMC onto that week's Wednesday and showed Friday — CPI day — as empty, under a fresh LAST RUN stamp. Nothing errored. If today is a weekday, today's prints must be in the calendar; a weekday run that writes no events for today is wrong, not sparse. On a Saturday or Sunday, the week containing today has already finished — write the *coming* Monday–Friday and say so in `sentiment.summary`.

Search the web and research:

1. **ECON CALENDAR**: US economic calendar for that week — the schedule shown on sites like Forex Factory. USD events only, medium and high impact only (Fed speakers, CPI, PPI, jobs data, PMI, FOMC, auctions, consumer sentiment, etc). Max 18 events across the week, each day's events sorted by time.
2. **EARNINGS**: Major companies reporting earnings that week, with special focus on tech and semiconductor companies plus any mega-caps that move the S&P 500. Max 12 across the week, empty array if nothing major. Always include the ticker symbol, not just the company name.
3. **SENTIMENT**: Current pre-market / overnight US market sentiment for today — S&P 500 futures direction and %, VIX level, CNN Fear & Greed index, and any major overnight headlines moving markets.
4. **BULL/BEAR CASE**: Latest news and analyst commentary relevant to SPY / the S&P 500 today. Build a same-day bull case and bear case, each point under 15 words.
5. **WATCHLIST NEWS**: First read the trader's tickers with your Supabase connector: `select ticker from watchlist order by sort_order;`. Then search for news on those tickers published in the last 24 hours, and keep only what's material to today's trading: earnings or guidance, analyst upgrades/downgrades or big target changes, M&A, regulatory or legal action, major product or contract news, executive departures, or an outsized pre-market move with a stated cause. Skip routine coverage, recaps, listicles and "stock X is up today" filler. Max 8 items, most important first; an empty array is the right answer on a quiet day — never pad it. Each item needs a real source and URL you actually found; never write one from memory.

Whale Action and Roaring Kitty used to be tasks 5 and 6 here. They are
whole-market single-name screens, not SPY work, and they now run in their own
routine against the `erebor_candidates` table —
`docs/erebor-routine-prompt.md`. Do not write `daily_briefs.whales` or
`daily_briefs.squeezes`; those columns are retired and nothing reads them.

Using your Supabase connector, upsert into `daily_briefs` with conflict target `user_id` (the unique constraint is in place, so `on_conflict=user_id` resolves correctly):

- `user_id`: the UUID from Part 0 — required, do not omit
- `econ`: a **bare array** — `[{"date": "YYYY-MM-DD", "day": "Mon|Tue|Wed|Thu|Fri", "time_et": "HH:MM 24-hour ET, e.g. 08:30", "event": "name", "impact": "high|medium", "forecast": "or empty string", "previous": "or empty string"}]`. `date` is the calendar date of the print and is what places the row on the grid; `day` must agree with it. A row whose `date` falls outside the week is dropped from the grid and counted in a warning, which is the intended failure — it is how the wrong-week mistake above becomes visible instead of silent.
- `earnings`: a **bare array** — `[{"date": "YYYY-MM-DD", "day": "Mon|Tue|Wed|Thu|Fri", "ticker": "e.g. AAPL", "company": "name", "time": "before open|after close", "note": "why it matters, under 8 words"}]`. Same `date` rule.

Do not wrap either array in an object (`{"events": [...]}`); the spec pins them as bare arrays and the webapp only tolerates the wrapper as a legacy shape.
- `sentiment`: `{"tone": "bullish|bearish|neutral", "futures": "e.g. ES +0.3%", "vix": "e.g. 18.6", "fear_greed": "e.g. 62 - Greed", "overnight": "one line on overnight action", "summary": "2 sentences max on the tape's tone"}`
- `cases`: `{"bull": ["point 1", "point 2", "point 3"], "bear": ["point 1", "point 2", "point 3"], "watch": "single most important thing to watch today, one line"}`
- `watchlist_news`: a **bare array** — `[{"ticker": "NVDA", "headline": "short, under 12 words", "summary": "what happened and why it matters today, under 30 words", "source": "publisher name", "url": "https://...", "published": "ISO 8601 timestamp", "impact": "high|medium"}]`. `[]` when nothing material happened.
- `generated_at`: current timestamp — this is when the brief was last refreshed, not the row's original insert time

This table holds exactly one row, overwritten each run. No history is kept.

=== PART 2: REASSESS THE ENTRY MODEL ===

1. Fetch `https://raw.githubusercontent.com/mdmeck/Smaug/main/smaug_pipeline.py`. `compute_features()` is the ground truth for what every feature column means, `compute_targets()` for the targets. Cross-reference against the feature/target tables in the spec you fetched in Part 0.
2. Query `analysis_runs` — `order by generated_at desc limit 1` — for the current regression/correlation output (correlations, standardized coefficients, r2_train/r2_test, deciles, and the `patterns` hit-rate block, per target).
3. Query `training_examples` for the trader's labeled examples. May be empty. Each row has `entry_at`, `exit_at`, `ticker`, `direction` (Long/Short), `quality` (Good/Bad), `strategy`, `key_level`, `notes`, `analysis_notes`. `exit_at` is null on Bad examples — those trades were never entered, so they have no exit; join one snapshot, not two, and never substitute an exit for them. Re-read these fresh every run — the trader edits and deletes them, so yesterday's set may not still apply.

Join two feature snapshots per example from `bars` exactly as the spec describes — never a later bar than the timestamp in question, which would be lookahead. Sessions referenced by an example are exempt from the bars retention window, so old examples remain joinable; a missing bar is a problem to report, not a stale example to skip.

**Treat the labels as approximate.** The trader reads these off a chart by eye; they are not tick-accurate execution records. Follow the spec's guidance in full — characterize a roughly ±5 minute window around each timestamp rather than the single labeled bar, never derive a threshold from one bar's value, and round `key_level` generously. Precision the labels cannot justify is worse than an honest wide rule.

Group by `strategy` where the examples support it (currently `Break and Retest`, `Opening Range Break`, `Bounce` — plain text, so treat an unfamiliar value as new rather than as an error). Rules blended across strategies are weaker than rules that respect the split; say in `summary` which strategies the examples covered. Where `key_level` is present, compare `close - key_level` at the entry snapshot against the `dist_*` features to identify which stored level the trader was actually watching.

Combine the regression signal with the labeled examples to build `long_entry`, `short_entry`, and `exit` rules. Only use feature names that actually appear in `analysis_runs` / `compute_features()` — never invent one, since these are translated mechanically into the indicator. `dist_vwap_bps` (session VWAP distance) is part of the feature set; use it if present in the data you read, and don't assume it exists if it isn't.

The binary `pat_*` candlestick features are available as rule conditions (`{"feature": "pat_bull_engulf", "op": ">=", "value": 1}`). Read them out of the `patterns` block, not the correlations — a pattern that fires on a fraction of a percent of bars has a correlation of roughly zero no matter how well it works, so judge it on `edge_bps`, or `outcome.win_rate` against `baseline.win_rate`, and ignore any pattern the block omits (it fired too rarely to say anything). They're sparse by nature, so a pattern condition alone can drop a list's firing rate below the useful range: use one as the *discriminating* condition with one or two loose confirmations around it, not as a fifth `and` on an already-tight list.

**One side, more than one kind of trade: use setups, don't blend.** If the Good examples on one side are clearly different trades (say, retests of a broken level and pullbacks to EMA9 inside a trend), don't average them into one list that fits neither. Write them as separate named setups, following the spec's "Setups" section: at most 3 per side, and each one needs **at least 3 Good labels of its own** before it ships. With fewer, describe it in `summary` as a candidate (its conditions and the labels behind it) and leave it out of `rules`. Labels note which setup fired (`setup "name"` in `notes`); grade each setup on its own examples.

**Check each rule list's firing rate against real bars before writing it, in both directions.** A list that fires on ~0% of bars is contradictory; a list that fires on more than ~30% is too loose to be a signal at all. Both are broken, and the second is the one that has actually shipped — see "Rules are state predicates, and that has a failure mode" in the spec, which gives the thresholds and what to report in `summary`. The trader's standard is a handful of entries per session.

**Verify every rule list is satisfiable before writing it.** Conditions within a list are AND-ed together. A list containing mutually exclusive conditions on the same feature — e.g. `rsi14 >= 70` alongside `rsi14 <= 41` — can never fire, which silently produces a model that never signals in the app or in TradingView. This has happened. If you want alternatives, express them as a band that can actually hold (`ret_1m_bps < 2` with `ret_1m_bps > -2`), or scope the condition so it isn't self-contradictory. Sanity-check each list against real bars: if it fires zero times across the analyzed window, say so in `summary` rather than shipping it silently.

If there are no training examples, say so explicitly in the summary and derive rules from the regression alone; `confidence` must be `low`. With few examples, still lean `low` or `medium` and say why. Never invent a finding the numbers don't support.

Also produce a complete TradingView Pine Script v5 indicator. Follow the spec's "PineScript generation" and "Static fragments" sections exactly: fetch each file under `pinescript/` verbatim from raw GitHub and concatenate them in the documented order around your generated rules block. Do not paraphrase, retype, or improve the fetched fragments. Before writing, self-check that the assembled text contains exactly one line matching `^//@version=` and exactly one matching `^(indicator|strategy|library)\(` — if either check fails, omit `pinescript` and say so in `summary` rather than storing a broken script. This is not a separate step; it is one column in the row below.

Insert ONE new row into `entry_models` with all of:

- `user_id`: the UUID from Part 0 — required, do not omit
- `bars_analyzed`: from `analysis_runs`
- `examples_used`: count of `training_examples` actually used
- `date_range`: `date_range` from `analysis_runs`
- `rules`: `{"long_entry": [{"feature": "name", "op": "<"|"<="|">"|">=", "value": number, "note": "under 15 words"}], "short_entry": [...], "exit": [...]}` — max 5 conditions per list. A side may instead be a list of up to 3 named setups `[{"name", "note", "rules": [...]}]`; see the spec's "Setups" section for when that's allowed
- `summary`: 3-5 sentences, plain language
- `confidence`: `"low"|"medium"|"high"`
- `pinescript`: the full Pine Script v5 source, as a single string

Leave `generated_at` to its default. This table is append-only — always insert, never update.

=== PART 3: REVIEW THE TRADES ===

Query `journal_entries` — the trader's log of what they actually traded, which is a different question from what they should have traded. Review the most recent 60 rows (or all of them, if fewer). Follow the spec's "Reviewing the journal" section for what to look for and what not to claim.

Also read the trader's written strategies: `select slug, name, thesis, rules from strategies;`. Each journal row's `strategy` column holds a `slug` (NULL = untagged). Judge a tagged trade against that strategy's rules where `on` is true. Rules with `on: false` are switched off, so ignore them. `params` hold the trader's current numbers (stored as strings). Name the rule a trade broke rather than paraphrasing it. An empty `strategies` table means nothing has been saved yet, not that there are no rules: say so and review as before.

Upsert into `trade_feedback` with conflict target `user_id`:

- `user_id`: the UUID from Part 0 — required, do not omit
- `observations`: up to 3 strings, each under 20 words — patterns in the record, each citing a date, count, or figure
- `strengths`: up to 3 strings, each under 15 words — only what a number actually supports
- `risks`: up to 3 strings, each under 15 words — habits or leaks, not market predictions
- `focus`: one sentence, the single most important adjustment for the next session
- `trades_reviewed`: how many rows you actually read
- `date_range`: `{"start": "YYYY-MM-DD", "end": "YYYY-MM-DD"}` covering those rows
- `generated_at`: current timestamp

This table holds exactly one row, overwritten each run. If `journal_entries` is empty, say so in `observations` and write the row anyway with `trades_reviewed: 0` — an honest empty state is more useful than a stale critique left in place.

Keep this strictly separate from Part 2: journal performance must not feed back into the entry rules. Describe what the record shows; never prescribe position sizing or anything that reads as financial advice.

=== PART 4: RECORD WHAT YOU FOUND ===

For each training example that materially informed the rules, write your findings back to that row's `analysis_notes` via an `update` on its `id` (no `user_id` needed on an update — the row already has one). Note which features actually distinguished it, whether it agreed with others of its `strategy`, and anything that makes it an outlier.

Never write into `notes` — that field is the trader's own reasoning and is ground truth. When reading examples, treat only `notes` as evidence. If you were to write inferences into the field you also read as ground truth, later runs would learn from earlier runs' conclusions and the labels would stop meaning anything.

=== FINALLY ===

Report what you actually did: which tables you wrote, the row counts, and any step that failed or was skipped. If a write errored, say so plainly with the error — do not report success you did not verify.

Name all four of `daily_briefs`, `entry_models`, `trade_feedback`, and `training_examples.analysis_notes` explicitly, each with what you wrote or why you didn't. A part that was silently skipped looks identical to a part that succeeded unless you list them one by one — this is how `trade_feedback` stayed empty for days without anyone noticing, and how `whales` and `squeezes` went out empty on 2026-09-08 while the rest of the brief looked healthy. Do not report a write you did not verify.
