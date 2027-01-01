# Smaug

Personal intraday SPY options scalping tool. Three pieces that share one Supabase project:

1. **`smaug_pipeline.py`** — daily Python job (GitHub Actions, weekdays about 16:10 ET). The "Smaug After-Close trigger" routine pushes to `claude/afterclose-trigger`, which starts this (`smaug-daily.yml`) and the watchlist chart refresh (`watchlist-charts.yml`); neither is on Actions' `schedule`, whose crons run hours late. Pulls SPY 1-min bars from yfinance → computes features → runs correlation/OLS/decile analysis → writes `bars` + `analysis_runs` in Supabase.
2. **`webapp/`** — React + Vite SPA deployed to GitHub Pages (`https://mdmeck.github.io/Smaug/`). Trader logs trades (Journal) and labeled examples (Training Data); views analysis (Modeling, Raw Data) and the synthesized entry model (Model).
3. **`pinescript/`** — hand-authored Pine v5 fragments assembled into the TradingView indicator that the daily AI routine emits alongside each `entry_models` row.

There is no server-side app code. The "AI routine" is a Claude Code routine / claude.ai conversation that reads Supabase and writes `daily_briefs`, `entry_models`, and `trade_feedback` rows directly — the webapp also has a copy/paste fallback (`CopyPasteAI`) for pasting a response back in by hand.

## Authoritative reference docs

Read these before changing anything they cover; they are the contract the AI routine is written against, so edits here change routine behavior:

- **`docs/smaug-project-knowledge.md`** — the full spec: data sources, every feature and target definition, how training examples join to bar snapshots, the PineScript generation requirements, and the `entry_models` output schema. The scheduled Smaug routine fetches it from `main` on GitHub every run (via `docs/routine-prompt.md`), so a merged edit takes effect at the next run — no re-upload needed. Only a hand-pasted claude.ai conversation (the `CopyPasteAI` fallback) would need a fresh copy.
- **`pinescript/README.md`** — the fragment assembly contract (fetch order, naming prefixes, label style). See "PineScript fragments" below.

## Commands

```bash
# pipeline (needs SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY in env)
python smaug_pipeline.py              # normal daily run
python smaug_pipeline.py --no-fetch   # re-run analysis on stored bars only
python smaug_pipeline.py --synthetic  # smoke test, fake data. NOT offline: upserts the fake bars to whatever SUPABASE_URL points at

# webapp
cd webapp
npm install
npm run dev       # vite dev server
npm run build     # -> webapp/dist (deployed by CI, gitignored locally)
```

Deps are installed ad hoc (`pip install yfinance pandas numpy requests`) — there is no `requirements.txt`. A local `.venv/` exists. No test suite and no linter configured; verify pipeline changes by running `compute_features()` on stored bars (`bars` is public-read; never run `--synthetic` with the production keys) and webapp changes in `npm run dev`.

## Supabase

Schema lives in `webapp/supabase/schema.sql` — run it by hand in the Supabase SQL Editor; there are no migrations. Two access tiers:

| Table | Access |
|---|---|
| `bars`, `analysis_runs` | **Public read** (market data). Writes only via service-role key from the pipeline. |
| `journal_entries`, `training_examples`, `entry_models`, `daily_briefs`, `trade_feedback` | **RLS, owner-only** (`auth.uid() = user_id`). Webapp reads as the logged-in user; the routine reads via an authenticated connector. |

Key invariants:

- **The AI routine's connector runs as `postgres`, so `auth.uid()` is NULL.** RLS is bypassed on reads (the role owns the tables and they aren't `FORCE`d), but every insert into `journal_entries` / `training_examples` / `entry_models` / `daily_briefs` / `trade_feedback` must pass `user_id` explicitly — the columns are `NOT NULL DEFAULT auth.uid()`, so omitting it is a not-null violation. The user id is `c0b48756-5f94-4862-886a-8ecdb7099ef6`. Failure mode is asymmetric and easy to miss: reads look fine while routine writes silently stop.
- **Smaug is single-user.** Sign-in is email/password or Google (`signInWithOAuth`, PKCE so the code lands in `?code=` rather than the hash the tab router rewrites). Owner-only RLS doesn't stop a stranger from signing up and reading the public tables, so sign-up is closed at the database by `webapp/supabase/single_user_lock.sql` (a trigger rejecting any insert into `auth.users`) plus the dashboard's sign-up switch. Google links to the existing user by matching confirmed email, so the user id never changes.
- **Never put `SUPABASE_SERVICE_ROLE_KEY` anywhere client-side.** It bypasses RLS. It exists only in the GitHub Actions secret and the pipeline env.
- The anon key in `webapp/src/supabaseClient.js` is public by design — RLS is what protects the data, not secrecy. `createClient()` throws synchronously on a malformed URL and would crash the whole app, so keep it a well-formed URL.
- **PostgREST caps responses at 1000 rows.** Always page. Python: `load_all_bars_supabase()`. JS: `fetchAllRows()` in `App.jsx`.
- Write patterns differ per table and are deliberate: `bars` upsert `on_conflict=ts`; `analysis_runs` and `entry_models` are **append-only** (history is the point — you can see the model evolve); `daily_briefs` and `trade_feedback` are one row per user, upserted `on_conflict=user_id` with no history.
- `bars` is pruned to a 1-year window each run (`RETENTION_DAYS`), except sessions pinned by a hand-entered training example. At full depth that's ~170k rows, so the webapp never loads the whole table: day pickers read the `bar_days` view and fetch one day's bars at a time (`fetchBarDays()` / `fetchDayBars()`).
- **The pipeline also writes `training_examples`**: after each session it grades the indicator's L/S signals ($0.50-against-before-$1 = Bad, $1.50-before-$0.50-against = Good, 1:3) and inserts them with `strategy = 'Auto'`, `user_id` explicit, ignore-duplicates so a hand label always wins. `Auto` rows don't pin their session and expire after `AUTO_RETENTION_DAYS` (60), well before their bars, so the routine's reading set stays small. Thresholds are the `AUTO_*` constants.

- **`entry_models.rules` sides have two formats.** `long_entry`/`short_entry` is either one and-ed rule list or up to 3 named setups `[{name, note, rules}]` that fire when any one holds (spec: "Setups"). Every reader must go through the normalizers (`ruleSetups()` in `App.jsx`, `_setups()` in `smaug_pipeline.py`); never read `rules.long_entry` as a flat list directly, or new models silently stop signaling while old ones look fine.

## Pipeline conventions

- **Features must stay stationary** — returns, spreads, ratios, bps distances. Raw price/EMA levels are deliberately excluded as regressors.
- **No lookahead.** Opening-range features use a running high/low while the window forms, then hold the finalized value. Prev-day and premarket levels are only exposed during RTH (blanked to NaN outside it). Targets are same-session only.
- `compute_features()` is the ground truth for feature definitions — the doc, the PineScript translation, and the webapp all follow it. Changing it means updating `docs/smaug-project-knowledge.md` too.
- **Swing pivots are the one feature with a non-obvious causality trap.** A bar isn't knowable as a local high until `SWING_RIGHT` later bars fail to exceed it, so `compute_features()` delays confirmed pivots by exactly that many bars. Drop the shift and every structure feature silently sees the future. `SWING_LEFT`/`SWING_RIGHT` (both 5) are the tunables. `bos`/`choch` are latched per pivot level — un-latched, they flicker every time price oscillates around a swing.
- Features are recomputed and re-upserted for the **entire** retained window every run, not just new bars, so stored features self-heal when a formula changes.
- The features upsert must resend `open/high/low/close/volume`: Postgres validates NOT NULL against the full candidate row before checking `ON CONFLICT`, so a features-only payload fails even on an existing row.
- Emit `None`, never `NaN`, into JSON — Python's `json` writes a bare `NaN` token that both PostgREST and `JSON.parse` reject. `_json_safe()` and `safe_corr()` handle this.
- Train/test split is **time-based** (last 25% held out). Never shuffle.
- `_raise_for_status()` exists because `requests.raise_for_status()` drops the response body, which is where PostgREST puts the actual error.

## PineScript fragments

`pinescript/README.md` is the authoritative contract — read it before touching any `.pine` file. The load-bearing rules:

- **Fetch order is fixed:** `header.pine` → `rsi_9_21.pine` → `ema_9_21.pine` → `candles_1/2/3.pine` → `structure.pine` → `retest.pine` → *generated rules block* → `markers.pine`. `header.pine` must be first (`//@version=5` can have nothing before it); `markers.pine` must be last (it consumes `longEntry`/`shortEntry`/`exitSignal`, defined only by the generated block) and edge-triggers them, so the generated block defines plain state with no once-only guard of its own.
- Fragments are fetched **verbatim** from GitHub raw URLs by the routine and concatenated — they are not templates, and nothing in them should be paraphrased, retyped, or "improved" at generation time. Only the rules block is LLM-generated.
- Pine has no per-file scoping, so every identifier in a fragment carries that file's prefix (`rsi_`, `em_`, `c1_`, `c2_`, `c3_`) — including one-off locals. `markers.pine` uses `mk_` for its own locals but must keep the three shared names (`longEntry`/`shortEntry`/`exitSignal`) exactly.
- **Never change the marker convention:** `L` green below the bar = long, `S` red above the bar = short, `X` orange at price = exit. The trader relies on these being stable day over day even as thresholds move. Pattern labels are deliberately different (`label.new()` bubbles tinted by bias, muted green/red, gray for a doji, on the last 3 closed candles only, ATR-offset per file) so they're never mistaken for signals.
- Only feature names from the table in `docs/smaug-project-knowledge.md` may appear in `rules` — they get translated mechanically into Pine.
- Assembled output must contain exactly one `^//@version=` line and exactly one `^indicator(` line; if not, omit `pinescript` from the row rather than storing a broken script.
- Known non-bug: RSI plots on the price scale because the indicator is `overlay=true`. Pine can't mix panes in one script; the trader drags it out once in TradingView.

## Logging trades into `journal_entries`

The trader pastes broker order history and asks for it to be logged. Conventions:

- **Use the `Net Prc` column, never `Price`.** In thinkorswim order history `Price` is the order's *limit* and `Amount` is just limit × 100 — neither is what filled. `Net Prc` is the actual average fill. Price improvement of a cent or two per leg is routine and compounds: on 2026-08-10 four legs' worth turned a +$1 day into a logged −$4 before it was caught. Older plain-text exports have no `Net Prc` column at all — log the limit, but say so in `notes` so the row is auditable, and re-check it against the order-history view if the day doesn't tie out.
- **Reconcile the day's sum against the broker's daily P/L before reporting it done.** That check is what catches the wrong-column error.
- One row per round trip (open → close), pairing fills by strike in time order. `direction` is Long for calls, Short for puts. `result` is the dollar P/L as a signed string; `cost_basis` is the premium paid to open. Both are **gross of fees** on hand-entered rows.
- CANCELED orders are not trades. Note them on the neighboring row if they show intent (a re-entry that never filled), but don't log them.
- `notes` format follows the existing rows: `SPY 774C 0DTE · 1x · in 1.00 / out 1.10. Entry 10:09:49, exit 10:11:04.` plus a price-source clause.
- The routine's connector runs as `postgres`, so **pass `user_id` explicitly** — see the RLS invariant above.

## Lab (`lab/`)

Claude's autonomous strategy desk: a scheduled routine (`docs/lab-routine-prompt.md`, fetched from `main` each run) researches short-dated options strategies and writes `lab_journal` / `lab_strategies`; `lab/runner.py` in GitHub Actions (`lab-runner.yml`, two jobs per session because Actions caps a job at 6h; started by the "Smaug Lab trigger" routine pushing to `claude/lab-trigger`, not by Actions `schedule`, whose crons ran hours late) paper-trades whatever is at status `paper` through Alpaca. Load-bearing rules:

- **One implementation per strategy.** A strategy is a module in `lab/strategies/` whose `signals(day, ctx, params)` is called by both `backtest.py` and `runner.py`. Never re-implement a rule in the runner. `python -m lab.research causal <module>` checks for lookahead by replaying every prefix; run it after any change. Underscore modules (`_pulse`) are test fixtures.
- **`broker.py` is the only code that calls `alpaca.submit_order`.** It re-reads `lab_controls` before every entry and allows only buy-to-open single options and sell-to-close up to the held qty. `lab_controls` is written by the trader from the Lab tab only; the routine's charter forbids writing it.
- **Contracts per order: paper 5, live 1, in code.** `broker.max_contracts()` takes the trader's `lab_controls.max_contracts` but caps it at `PAPER_MAX_CONTRACTS` (5) only when the endpoint *and* `mode` are paper, else `LIVE_MAX_CONTRACTS` (1). Raising the live ceiling is a code change on purpose.
- **Scale-out lives in `lab/exits.py`, shared by backtest and runner.** `scale_frac` sells part of the position at the first target (premium or underlying), the rest runs with its stop at entry (`runner_be`) to `trail_pct` or a `trail_ema` [fast, slow, minutes] cross. Set on the Signal or through a strategy's params; a no-op on one contract. One `lab_trades` row per round trip still: `scale_qty`/`scale_price`, `pnl` covers both legs. `python -m lab.scale_test` checks it offline.
- **Paper vs live is two switches:** `ALPACA_TRADING_URL` (defaults to paper) *and* `lab_controls.mode`, plus the strategy's own status `live`. Live keys never go in the routine's environment.
- **Stock bars are split-adjusted only, never dividend-adjusted** — strikes are chosen from historical prices, and dividend adjustment shifts old SPY bars enough to pick contracts that barely traded. The cache path includes the adjustment for that reason.
- Alpaca free plan: SIP history back to 2016 except the latest 15 minutes (the runner uses the real-time IEX feed); option bars from 2024-02-15; options accept no bracket/OCO orders, so exits are managed by the runner with a resting stop as the backstop.
- The cost model in `lab/options.py` is deliberately pessimistic; `backtest.IV_MULT` (modeled pricing for pre-2024 periods only) comes from `research calibrate`.
- Verify runner changes with `python -m lab.replay_test` (simulated sessions against a fake broker, no keys needed) and `python -m lab.scale_test` — also run by the `lab-selftest.yml` workflow on pushes touching `lab/`, which additionally exercises the real Alpaca account.

## Watchlist

Pre-market sheet for a fixed ticker list (`WATCHLIST` in `watchlist_scan.py`), shown on the Watchlist tab. The "Smaug Watchlist" routine (`docs/watchlist-routine-prompt.md`, fetched from `main` each run) pushes to `claude/watchlist-trigger` at about 08:30 ET, which starts `watchlist-scan.yml`, then waits for the rows and adds its own levels. Load-bearing rules:

- **`watchlist_snapshots` has two writers, split by column.** The scan owns everything except `ai_*`; the routine updates only `ai_*`. The scan must keep leaving `ai_*` out of its payload, because merge-duplicates only touches columns it's sent, and that's what lets a same-day re-run keep the AI levels.
- **Not on Actions' `schedule`:** those crons run hours late. A push starts within seconds.
- **The routine can't reach market data** (its environment blocks those sites), so the bars it reads are in the `context` column. Drop that and it has nothing to work from.
- Option prices written pre-market are the prior session's quotes on a strike chosen from today's price. Yahoo's chains have holes, so `option_quote()` walks out to the first expiry with a strike within `MAX_STRIKE_GAP` of price. The expiry shown may not be the nearest one.
- Levels use split-adjusted, never dividend-adjusted, prices (`auto_adjust=False`), and only finished sessions, so a partial bar can't become "prior day".
- **`watchlist_snapshots.volume_profile`** (scan-owned) holds `{prior_day, composite_10d}`, each `{poc, vah, val}`, with the composite also carrying `sessions` and low-volume `gaps: [{lo, hi}]` (valleys measured against the shelves either side, not the POC). It duplicates `context.volume_profile` so pages can read it without the bars. The composite uses 15m bars, which is why the 15m chart fetch reaches back 14 days. `research/volume_profile/` found profile levels no better than placebo as bounce/break points on SPY, so they're shown and named, never scored as stronger.
- **Yahoo's extended-hours bars all have zero volume, and some carry garbage prints** (SPY 1h highs of 769.90 on a ~720 day). `clip_unvolumed()` sets a zero-volume bar's high/low to its body and pulls an open or close more than 3% from the 7-bar median close back to that median. It runs on chart bars and on the premarket bars PMH/PML come from, so PMH/PML are body highs/lows. Don't filter on volume instead: that would delete every pre/post-market candle.
- **Yahoo's intraday volume has fake prints**: roughly the day's running total dumped into one bar (SPY 13:41 on 2026-12-15: 31.0M vs Alpaca's 144K), on every ticker. `despike_volume()` in the scan and `thDespikeVolume()` in `App.jsx` clean the volume that volume profiles use, and must stay in step. Stored and charted volume is untouched. The pipeline has its own `despike_volume()` for `vol_z` and VWAP, with a stricter test (the bar must also be over half the day's volume so far) because there a real surge has to survive.
- The scan also merges volume-profile levels into the ladder (`dPOC/dVAH/dVAL` from the prior session's 5m bars, `cPOC/cVAH/cVAL` from a 20-day 60m composite) and hands the raw numbers to the routine in `context.volume_profile`. They're context, not an edge: the project's own study (`research/volume_profile/`) found them no better than placebo levels, and the routine prompt says so.
- `watchlist.tier` is `benchmark | favorite | primary | backup` (a check constraint; widen it in the live DB too if you add one). Only the webapp reads it: the scan and the routines ignore it. The first benchmark is what the Watchlist's RS column measures against (SPY if there's none).
- Plans store `s1` as the nearest support and `r1` as the nearest resistance, and the routine writes them that way. Screens show them mirrored as a price ladder (`S3 S2 S1 │ price │ R1 R2 R3`, see `docs/design.md`), so don't "fix" the column order back to S1–S3.

## Midday review

`midday_review.py` finds the morning's break-and-retest setups with the default rules of `docs/strategy-break-retest.md`, for the 2pm weekday review. The "Smaug Afternoon Review" routine pushes to `claude/midday-trigger` at about 14:00 ET, which starts `midday-review.yml`, then fetches `docs/afternoon-review-prompt.md` from `main`, waits for the `midday_runs` row and summarises. Load-bearing rules:

- **The push step lives in the routine's own prompt, never in the fetched doc.** A scheduled run won't take a write because a fetched file says to; that's why the 2026-11-16 run did nothing. The doc's task list is read-only. Not on Actions' `schedule` either: in Nov 2026 those crons ran 3.5 to 6 hours late.

- **The script decides, the routine only reads.** Setups, outcomes and the journal match are computed in Python; the routine writes nothing. Keep it that way so the review costs a few rows of tokens and is reproducible.
- **Its own tables, never `bars`.** `bars` is keyed on `ts` alone and the pipeline reads every row as SPY, so QQQ or a watchlist name there would corrupt its features. `intraday_bars` is keyed `(ticker, ts)` and kept 10 days. The webapp's Review reads it for its 1m chart, so that table must stay public-read, and its retention is how far back Review has 1m bars. Its bars stop at the 14:00 run (~13:50 ET); the afternoon isn't pulled.
- **`midday_runs` is written last** and is what the routine waits for. It holds the day's journal P/L, so it has RLS on with no policy (not public), unlike the other two.
- Alpaca SIP, split-adjusted only. The free plan withholds the latest 15 minutes, so a 14:00 run sees bars through ~13:44: every entry (09:35–13:00, the trader's window since 2026-12-14) is covered, but trades still running at ~13:44 show as `open`.
- Shorts run through the long code on mirrored prices (`flip()`), so a rule is written once. `--selftest` checks that a day and its mirror give the same setup; run it after any change.
- It is a second implementation of the spec's defaults, outside `lab/strategies/`, because the Lab build is on hold. When the Lab build starts, move the detector there and have this script call it.

## Webapp notes

- `webapp/src/App.jsx` is one ~3700-line file holding every component, the theme object `T`, and all Supabase access. Follow the existing inline-style-object convention rather than introducing CSS files.
- **Two themes coexist on purpose.** `T` ("Apex Forge" — Bebas Neue, Lato, warm neutrals) styles the whole app; `B` styles the Morning Brief, Dashboard and Watchlist tabs and the Whale Action / Roaring Kitty scanner pages, imported from a Claude Design project. `docs/design.md` is the contract for `B` — read it before touching either, and don't blend the two palettes into one tab.
- Nav is the `NAV` array — a flat left sidebar: Morning Brief, Dashboard, Watchlist, Chart, Journal, **Strategies**, Resources. Strategies has no submenu; `PagePicker` at the top of the content chooses the strategy (Scalping, Whales, Roaring Kitty, Merger Arb, AI Trader — the Lab, renamed in the UI only) and one of its four tabs, the same for each: **Strategy** (written rules; leaf names end in " Strategy", `STRATEGY_PAGES`), **Scanner**, **Training Data**, **Backtest**. Scalping's Scanner / Training Data / Backtest are the Indicator, Training Data and Feature Analysis leaves; the scanner strategies' Backtest is `ScannerBacktestTab` (report card + that kind's `erebor_snapshots`); AI Trader's Scanner and Backtest are both `LabTab`. Only Scalping has training data: `training_examples` is read by the SPY model routine as SPY examples, so never file another strategy's labels there. Chart and Review are one page, `ChartTab`: the day picker in its header chooses today's plan (`WatchlistSlides`) or a day to review (`ReviewTab`). The Review route is unlisted (`NAV_PARENT` maps it under Chart) and opens `ChartTab` on the latest day with something to review. There was an Old UI / New UI header switch until Dec 2026; the redesign is now the only UI. `tab` state always holds a *leaf* name, never a group name. Component names still use old labels — Feature Analysis renders `TechnicalsTab`, Indicator renders `ModelTab` (backed by the `entry_models` table, so the UI label and schema name diverge by design), Merger Arb renders `EreborTab`, the Backtest tabs render `EreborHistoryTab`. Whale Action and Roaring Kitty are the Erebor panels (`WhaleActionPanel`/`SqueezePanel`), fed by data loaded once in `Smaug()`.
- **Strategies** live in the `strategies` table, one row per strategy keyed by `slug`, with `rules` as jsonb `[{id, section, text, on, params: [{key, label, value}]}]`. First drafts are `STRATEGY_SEEDS` in `App.jsx` and aren't stored until the trader saves. `journal_entries.strategy` holds the slug. The AI routines read these rows, so a rule switched off is one they should ignore.
- Charts use `lightweight-charts` v5 (`createChart` + `CandlestickSeries`). Every price chart is **`SmaugChart`** (the trader's rule: anywhere a chart shows, it's this component; the Indicator page's `CandleChart` is the last holdout to migrate) (toolbar + `ThLevelsChart`, its own TradingView-dark palette `TH_CHART`); use it rather than building another. Its conventions are in `docs/design.md`.
- **Live candles** (`useLiveBars` / `mergeLiveBars`, in `SmaugChart`): today's chart (no `focusDate`) polls the `live-bars` Edge Function (`supabase/functions/live-bars`, deployed by hand: Supabase MCP or `supabase functions deploy live-bars --no-verify-jwt`), which takes completed minutes from Yahoo's unofficial chart endpoint (full-market, ~1s behind, no key; no published limit, ~2,000 requests/hour per IP by third-party estimates) and builds the forming minute from Alpaca's IEX trades (`ALPACA_API_KEY_ID`/`ALPACA_API_SECRET_KEY` Edge Function secrets) with Yahoo's latest price as its close. Any Yahoo failure falls back to IEX for everything for 5 minutes; the chart's Live tag says which feed it's on. Every 2s in regular hours, 60s premarket, never after hours, on weekends or holidays (the function reads Alpaca's calendar), or while the tab is hidden: the Supabase free plan's 500k function calls a month is the budget that sets the 2s. On the IEX fallback: IEX is a few % of the market's trades, so its bars differ from TradingView's by cents (opens, closes, wicks; the 09:30 bar most, since IEX isn't in the opening auction) and volume is a sliver: each bar is swapped for the full-market SIP bar once it's 16 minutes old (the free plan withholds SIP's latest 15). Nothing is stored. Live bars are for looking, never for features. The function checks the caller is the Smaug user itself (`verify_jwt` is off), because the publishable key alone would pass the gateway's check. Market data only: it must never call an account or order endpoint.
- **Live quotes** (`live_quotes`, one row per watchlist ticker, no history): pg_cron job `watch-tick` calls the `watch-tick` Edge Function every minute on weekdays 08:00–21:59 UTC; the function checks Alpaca's calendar and only fetches (one IEX snapshot request for the whole list) from premarket to the close. ~18k invocations a month. It's the feed alerts will read, so it runs with the app closed. Its bearer token was generated in the database and lives only in Vault (`watch_tick_secret`); the function checks callers with `watch_tick_token_ok()`, which only the service role may run. `prev_close` is IEX's last print, which can be cents off the official close. Setup SQL: `webapp/supabase/live_quotes.sql`.
- **`MultiChart`** (2 or 4 charts on the Chart page) renders `SmaugChart`s with a `frame` prop; see `docs/design.md`. Live bars and drawings are module-level stores keyed by ticker, so several charts of one ticker make one request. Don't put either back in per-chart state.
- **Chart replay** (`useReplay` / `ReplayControls`, in `SmaugChart`) passes a cutoff time to `ThLevelsChart`, which keeps each series' full data and draws it trimmed (it wraps `chart.addSeries` to record the data). That's only honest because every indicator is causal; a new indicator that looks ahead (a centered average, a zigzag, a whole-day VWAP band) would leak the future into replay. The chart's markers come from where they're already computed: Break & retest from `midday_setups`, Smaug model from `deriveSignals()` over `bars`. Don't re-derive either in the browser.
- `vite.config.js` sets `base: "/Smaug/"` for GitHub Pages — don't drop it or asset paths break in production.
- Deploy is automatic on push to `main` touching `webapp/**`.

## Local artifacts

`smaug_results.json`, `smaug_bars.json`, `smaug_report.txt`, `smaug_brief.json` are debug-only leftovers from before the Supabase migration. They're gitignored — Supabase is the source of truth.
