# Morning Brief design system

Imported from the Claude Design project **"Dashboard redesign review"**
(`Market Dashboard.dc.html`, project `05f20b7c-8d4a-4fab-b65c-267facb81f81`) and
implemented in `webapp/src/App.jsx` as the `B` token object plus the
`WeekCalendar` / `TimelineItem` / `BriefPanel` / `SentimentBody` / `CasesBody`
components.

**Scope: the Morning Brief and Dashboard tabs, plus the Whale Action and
Roaring Kitty scanner pages** (each is a single `B` panel moved out of the
brief). The rest of the app still uses `T` (the
"Apex Forge" theme — Bebas Neue display, Lato, warm neutrals). The two are
deliberately not merged. This system is cooler, more spacious, and sets body
copy roughly 10% larger; applying it halfway would read as a bug rather than a
choice. If the other tabs adopt it, `B` should be folded into `T` wholesale.

## Palette

All colors are `oklch()`. The neutrals carry a slight blue cast (hue 260–265,
chroma 0.005–0.008), which is what separates this from the warm grays elsewhere
in the app.

| Token | Value | Used for |
|---|---|---|
| `bg` | `oklch(0.15 0.008 265)` | page canvas |
| `surface` | `oklch(0.19 0.008 265)` | cards |
| `sunken` | `oklch(0.17 0.008 265)` | inset stat tiles, footer strips |
| `edge` | `oklch(0.3 0.008 265)` | card borders, timeline rail |
| `edgeSoft` | `oklch(0.28 0.008 265)` | dividers *inside* a card |

Text is one ramp, applied by descending importance — headings, body, labels,
disclaimer:

`ink 0.95` → `body 0.92` → `muted 0.85` → `dim 0.7` → `faint 0.64` → `ghost 0.6`, plus `rule 0.45` for lines only (see Contrast)

Accents:

| Token | Value | Meaning |
|---|---|---|
| `amber` / `amberDim` / `amberBright` | `oklch(0.75 0.15 55)` and neighbors | today, high-impact, WATCH, staleness |
| `green` / `greenText` | `oklch(0.75 0.16 155)` | bullish |
| `red` / `redDeep` | `oklch(0.72 0.18 25)` | bearish |
| `blue` / `blueDot` | `oklch(0.78 0.1 235)` | tickers, ordinary econ events |
| `purple` | `oklch(0.72 0.11 300)` | earnings |

Semantic tints are the accent at **6%** for a full-bleed wash (the bull/bear
halves) and **14%** for a pill background (the tone chip). Never a solid fill —
the only solid accent in the system is the TODAY pill, which inverts to dark
text on amber.

## Type

**Inter** for everything except numbers and labels; **IBM Plex Mono** for those.
Both loaded in `webapp/index.html`.

| Role | Spec |
|---|---|
| Page heading | Inter 36 / 800 / `-0.02em` |
| Card title | Inter 17 / 700 |
| Day number | Inter 18 / 800 / `-0.02em` |
| Body | Inter 14.5 / line-height 1.5–1.65 |
| List item | Inter 13.5 / line-height 1.3 |
| Eyebrow label | Plex Mono 10.5–11.5 / 600 / `0.07em`–`0.14em`, uppercase |
| Data value | Plex Mono 11.5–15 / 500–700 |

The eyebrow is the system's signature: a small, wide-tracked, uppercase mono
label sitting above the thing it names. Every section header and stat label is
one. `eyebrow(color, size)` in `App.jsx` builds it.

Tracking runs opposite to size — display type is negative (`-0.02em`), labels
are strongly positive (up to `0.14em`).

## Shape and space

- **Radius**: 16 on cards, 10 on inset tiles, 20 (pill) on chips.
- **Card padding**: `28px 30px`. Day cards are tighter: `10px 16px` header,
  `4px 18px 14px` body.
- **Gaps**: 28 between major sections, 20 between panels, 18 between day cards,
  16 between tiles, 10 between an item's marker and its text.
- Borders are always 1px. Elevation appears exactly once — the today card's
  `0 16px 40px -16px oklch(0.6 0.14 55 / 0.3)`, an amber-tinted glow rather than
  a neutral shadow.

## Motifs

**Timeline rail.** A day's events are one sequence: a marker per item with a 1px
hairline connecting it to the next, omitted on the last so the rail ends clean.
This replaced three separately-bordered groups divided by dashed rules — same
ordering (BMO → econ → AMC), read as one day unfolding. The source uses a 6px
colored dot as the marker; Smaug uses an emoji (see deviations).

**Gauge.** Fear & Greed is a gradient rail (red → amber → green) with a white
needle at the value. The needle carries a 3px ring in the *card* color, so it
reads as a notch cut through the rail rather than a dot sitting on it.

**Split panel.** Bull and bear are full-bleed tinted halves separated by a
border, not two columns floating in a padded card. The panel's WATCH line is a
footer strip on `sunken`, edge to edge.

**Today.** Three simultaneous signals — warm card background, amber border,
amber glow, plus the inverted pill. Deliberately unmissable; it's the only
element in the design allowed that much emphasis.

## Deviations from the source

The design was drawn against one week of sample data. Four changes were needed
to make it hold real data:

1. **Emoji markers instead of colored dots.** The rail marker is 💸 for
   earnings and 📁 for econ, hue-rotated red when `impact: high` — the Forex
   Factory convention the trader already reads. The source has no emoji and
   encodes category purely as dot color, which can't express impact without
   adding a second label. The marker column is fixed at 16px so the hairline
   still centers under every row.
2. **Company names truncate, event names wrap.** Earnings names ellipsis so they
   stay inline with the ticker, with the full text on `title` — the source lets
   them wrap, which puts the name on its own line and was a specific earlier
   complaint. Econ event names have no ticker to sit beside and are often long,
   so they wrap as drawn.
3. **Staleness coloring.** `LAST RUN` turns amber when the brief wasn't written
   today. The source has no notion of a stale brief.
4. **Bounded height.** Day cards cap at 340px with internal scroll, and the week
   grid scrolls horizontally below ~1060px. The source assumes a wide viewport
   and a light earnings day.

Everything else — colors, type scale, spacing, radii, the four motifs above — is
the source verbatim.

## New UI: the paper

The Morning Brief renders `MorningBriefNew`, and that page is deliberately *not* `B`. It's styled as a broadsheet
front page with its own `N` token object in `App.jsx`:

- **Paper**: a night edition, a warm charcoal sheet (`#1c1b18`) on the app
  canvas with cream ink (`#efe8d8`) and dark hairlines (`#3e3b34`). Green
  (`#7cc495`) and red (`#e07062`) are ink colors for bull/bear and red folder,
  never fills. A light edition was tried first and dropped: the trader wants
  the app dark throughout.
- **Type**: UnifrakturMaguntia for the masthead only; Playfair Display for
  headlines, the deck, the bull/bear heads and the pull quote; Source Serif 4
  for body and listings. Labels are small caps with wide tracking (`nKicker`),
  the paper's stand-in for the eyebrow.
- **Structure**: masthead between a double rule and a single rule; sections
  open on a 3px rule; columns separate with 1px column rules; today's calendar
  is dotted-leader listings; WATCH is a centered pull quote between rules.
- **Headline**: the routine's `overnight` line up to its first semicolon, with
  the remainder as the deck. Nothing is reworded on the page.
- **Staleness**: the edition line turns red ("Late edition") when the brief
  isn't today's.

The ranked watchlist moved to the **Watchlist** page, which stays in `B`. Old
UI is unchanged and still follows everything above this section.

## New UI: watchlist, charts, review

**Navigation.** One flat list: Morning Brief, Dashboard, Watchlist, Chart,
Journal, Strategies, Resources. Strategies holds one page per strategy, chosen
from a picker across the top (`PagePicker`, drawn in `T` as page chrome) rather
than a submenu. Every strategy has the same four tabs at the right of the
picker: Strategy, Scanner, Training Data, Backtest. Changing strategy keeps the
tab; the sidebar entry returns to the page last open. A tab with nothing behind
it says so instead of disappearing. Scanners and Indicators were folded in here
in Dec 2026. Review has no sidebar entry: it's reached from the Watchlist's
Review card and Chart's REVIEW › button, and Chart stays highlighted while
it's open (`NAV_PARENT`). There are no daily check-off rings: Morning Brief's
and Review's went first, then Journal's (and its NO TRADES TODAY button) in
Dec 2026.

**Strategies.** The Strategy tab of each strategy of the trader's (Scalping,
Whales, Roaring Kitty, Merger Arb, AI Trader), all drawn by `StrategyTab` in `B`. Leaf names end in " Strategy" so they don't collide with the scanner
pages of the same name. A page
is a header card (name, thesis, rule counts, SAVE) and one card per section
that has rules; empty sections collapse into an ADD A SECTION row of pills.
Each rule is a switch, an inline-editable line and optional parameter chips
(dim label, amber mono value). An off rule drops to 55% opacity rather than
hiding: it's still part of the record. Unsaved seeds say DRAFT · NOT SAVED.

**Volume-profile levels.** The scan's fixed profile levels (prior-day
dPOC/dVAH/dVAL, 10-session cPOC/cVAH/cVAL) are drawn, when the Volume Profile
indicator is on (they cluttered every chart, and the project's study found them
no better than placebo), as thin dotted lines in a quiet blue (`TH_CHART.pvLine`), labeled at the left edge.
Labels near the top start at x=330 to clear the OHLC/VRVP readout. The
composite's low-volume gaps are faint blue bands labeled THIN lo–hi. Blue keeps
them apart from the plan's and AI's red/green and the AI's purple tag. A plan or
AI level within 0.1% of one gets the tag in small blue mono (`VpTag`, `VP_TEXT`)
under its distance on the Watchlist panel and Review; THIN when it sits inside a
gap. The Chart page's plan strip has no room for tags; its chart shows the lines.

**Replay.** Every `SmaugChart` toolbar has ⏪ Replay. On, it becomes ⏮ ◀ ▶/⏸
▶| 1× 3× 10×, the cutoff time (ET) and ✕ Exit, TradingView's order. Bars,
volume, indicators, the VRVP and markers stop at the cutoff; the morning's
levels and profile lines stay, since they were known at the open. Keys: , and .
step, space plays. Leaving the ticker or day ends it.

**Marker indicators.** Break & retest: an arrow at the entry bar in the
side's color when the setup passed every filter, gray when it failed one (✓/✗
and the level as text), then a dot at the exit with its R. Smaug model: L/S/X
in the Pine indicator's convention (L green below, S red above, X orange in
the bar), never restyled.

**One way to open a ticker.** The Watchlist is a single compact table: clicking
a row opens that ticker's panel (the full level ladder and its chart) under
the row. Don't add view toggles or chart buttons that duplicate it; a
Compact/Full switch and a CHART button were removed for exactly that. Its two likely next
steps, Plan (Chart) and Review, sit centered in the card's own header
row, between the title and the scan/add controls, never in a row of their
own above the card (that left a band of dead space). These replaced Start
Thesis.

**Next-step buttons** (`NextStepBtn`, styles in `.smg-next`) mark a page's
likely next step. Each is a small action card: a line icon, a mono label, one
line of state (Plan: "3 of 16 planned"), a › that nudges right on hover, and
optionally a 2px progress bar along the bottom that fills, then turns green
when done. Only the timely one is `hot` (Plan before noon ET, Review from noon: a plan not written by then is too late to matter):
an ember gradient edge, amber into red like the logo's fire, over a faint
warm wash. The other is a neutral outline. Hover lifts it 1px; nothing
animates on its own. Tried and dropped: a solid amber pill with a glow
(shouted over the data), then a flat amber tint (dull). Keep them to one pair
per page; every other control stays a `wbBtn` outline.

**Several charts (`MultiChart`).** Chart's toolbar has Charts 1 | 2 | 4, kept in
localStorage with what each shows. *One ticker* puts one name on several
timeframes (1m + 5m; 1m, 5m, 15m, 1D). *Compare* fixes the watchlist's first
Benchmark in the first chart, with names being watched in the rest, all on one
timeframe, each with its RS (day change minus the benchmark's, hidden in
replay). The active chart has an amber outline (`selEdge`); the toolbar, drawing tools,
timeframe keys, checklist and ticker list act on it. Indicators, the replay
cutoff and the crosshair are shared. The plan header shrinks to one line; EDIT
PLAN goes back to one chart. A chart here is a `SmaugChart` with `frame`, which
moves its toolbars into the layout's slots. Charts of one ticker share one live
poll (`liveFeed`) and one drawings list (`drawStore`). In Compare the stock
being watched refreshes every 2s, the other stocks every 10s and the benchmark
every 15s, to stay clear of Yahoo's throttling.

**One chart: `SmaugChart`.** Every price chart in the New UI is this
component: a TradingView-style toolbar (title, `1W 1D 1h 15m 5m`, an
*Indicators* menu with eye toggles, then a slot for the page's own buttons)
over `ThLevelsChart`. Don't build another chart; pass `right`, `title`,
`timeframes` or controlled `tf`/`inds` instead. It carries its own palette,
`TH_CHART` (TradingView's dark theme, hex/rgba because it's canvas), which is
a third palette alongside `B` and `T` on purpose: it should look like the
charts the trader already uses. Conventions:

- Kept quiet on purpose (Dec 2026, "really busy"): no grid, no last-price line
  across the chart (the price is the axis label), 1px indicator lines.
- AI levels are 1px dashed guides at partial strength (80% on 1m/5m/15m, 60%
  longer; 60/40 was too faint); the trader's levels are solid. No line titles on the chart (they spilled over
  candles); prices sit on the axis.
- Pre- and post-market are one solid faint blue band per stretch (`extShade`,
  a primitive: a histogram per bar left stripes).
- EMA 9/21 take the trend's color (green while the 9 is above the 21, red
  below), the 21 fainter, at 1px. A single blue was tried and dropped: it hid
  the bias.
- The visible-range profile has no POC line across the chart (it was
  distracting and repeated the profile); the POC row is drawn brighter
  (`vpUpPoc`/`vpDownPoc`) and the readout shows its price in orange.
- Candles sit under indicator lines and levels, as in TradingView.
- Auto stretches the price axis so the latest price is at least ~20% from the
  top and bottom (nearby levels stay visible). Dragging the chart frees the
  price axis, so it moves up and down too; Reset puts autoscaling back.
- Today's chart puts the newest bar about 60% across, with open space to its
  right, in Auto as in the fixed scale (TradingView-style). A past day fills
  the width.
- Once the trader scrolls, zooms or drags the price axis, the view is theirs:
  new live candles (which re-create the chart) restore it instead of snapping
  back, and a "↺ Reset" button appears beside Auto to return to the mode's
  layout. Switching ticker, timeframe or Auto starts fresh.
- Red-folder (high-impact) econ releases from the latest `daily_briefs.econ`
  are dashed red vertical lines on every ticker's intraday chart, on the
  candle they land in, with the time and name at the top. One still ahead is
  drawn past the last candle, or as a tag at the right edge when that's off
  screen. Toggle: "Red-folder news" in the Indicators menu, on by default.
  The brief covers its own week, so an older reviewed day has none.
- This ticker's next earnings are one line under the toolbar
  (`EarningsLine`), dimmed when more than a week out (scan's `next_earnings`,
  slot from the brief). On the Chart slide it sits in the header under the
  ticker instead (`inline`).
- The Chart slide's header is one line: ticker, price and day picker on the
  left, the plan's levels (Trend, Takeover, Support │ price │ Resistance,
  AI over YOU) beside them, wrapping under on a narrow window; then one row
  for the read: yours, the AI's (full on hover) and USE AI ↓.
- Every ticker's intraday chart has an **Entry** checklist (SPY-only at
  first; that hid it on a reload, which opens the first ticker) (`EntryChecklist`). On
  the Chart and Review pages it sits at the top of the right-hand panel,
  above the watchlist (`checklistEl`, a portal); elsewhere it floats in the
  chart's lower right. Indicators moved from that panel to the chart
  toolbar's *Indicators* menu, as in TradingView. It is read off the current candle and updated with it: the
  level nearest price, and the side from the way price last closed through
  it (broke up = Long, down = Short; "Watching" before any close through;
  the trader can click the side to flip it until the level changes). The
  same 8 rows always show as ☑ / ☐ (– when they don't apply yet): At a
  level (candle within 0.25 × ATR; 1 × ATR was checked half the day), Broke it, Held, Retesting now, Volume (last closed candle: the
  forming one's live volume is IEX only), 1m and 5m EMA 9/21, VWAP side.
  Stop and 2.5R target (for entering now) show whenever there's a side,
  greyed until the first 4 are checked. "I'm in" (any
  time a side is set) stores the trade per ticker in localStorage and turns
  the box into an exit checklist until "I'm out": header with P/L in $ and
  R, then Stop hit / Back through the level (red), Target hit (2.5R, take
  half) / Stop to break-even / 5m EMA cross against (green), 1m EMA against /
  Lost VWAP (amber), and the next level ahead. "Scaled ½" ticks the target
  by hand. Nothing is logged to the journal. Click the header
  to collapse it. Time-of-day and news aren't on it. It is a discipline
  checklist, not a signal: passing every check showed no edge in the
  backtest.
- Volume is an indicator toggle (`vol`), on by default. The visible-range
  volume profile is at most 15% of the chart's width, in faint colours
  (10% outside the value area, 22% inside).
- Drawings (left toolbar: line, ray, rectangle, long/short, freehand) are
  saved per ticker in `chart_drawings`, each with its own `style.color`,
  default soft white. The swatch sets the colour for new drawings and
  recolours a selected one (long/short stay green/red). The trash deletes the
  selection, or with nothing selected, every drawing on the ticker after an
  in-page "Delete N drawings?" (never `window.confirm`, which stops the page).
- Selected toggles (timeframe, tools, Auto, indicators) are soft white on a
  faint white wash (`TH_CHART.sel`/`selBg`), not blue: the blue was harsh.
- Timeframe and indicators are remembered and shared across pages
  (`useChartPrefs`). Starting windows: 52 weekly bars, 75 daily, a week on 1h.
- Intraday bars go through `cleanPrints()`, which clamps bad after-hours
  prints that would otherwise draw wicks across the chart.
- Review adds a 1m timeframe, read from `intraday_bars`.

**Watchlist groups.** Benchmark, Favorite, Primary, Backup (`tier`), picked
from a dropdown on each row, shown as sections in that order. Hot isn't a
section: today's hot names (🔥 column) sort to the top of their own group.
**RS** is the day change minus the benchmark's (the first Benchmark, else
SPY), in points.

**Magnitude, not hue.** Chg, RS and the Weekly/Daily sparklines show size by
opacity (0.4 at zero to solid at a cap) and, for numbers, weight (bold near
the cap). The red and green themselves never change. Blending toward gray
with `color-mix()` was tried and dropped: the gray's blue cast turned faint
reds mauve. Caps are `WL_CAP` (±3% day change, ±3 RS points, ±30% weekly,
±15% daily).

**Levels are a price ladder.** Wherever support and resistance sit side by
side (the thesis panel, the v2 plan strip, Review), they read
`S3 S2 S1 │ price │ R1 R2 R3`: price rises left to right, and the next level
each way (S1, R1) is next to the reference price. The middle column is the
morning scan's price (labeled AM on Review). Under each level is its signed
distance from that price in points (`−3.47`), and the level's source moves to
the tooltip. Farther rungs fade (`TH_RUNG_FADE`: 1 / 0.85 / 0.7), opacity
only, like the Chg column. Storage and input keep S1 = nearest; only the
screen order is mirrored. A list that shows only one level per side (the
watchlist row's S1 / R1) stays as it is.

**× means remove, Close means close.** On the watchlist, × only removes a
ticker (and asks REMOVE? first). Panels and charts close with a labeled
Close button, never an ×.

**Chart** (named Watchlist v2 until Dec 2026) is one slide per ticker: a header with the plan strip, the
chart filling the rest of the window, and the ticker list plus indicator list
on the right. The strip has two rows, like the Watchlist panel: AI
(read-only, tagged in purple; dashed on the chart) and YOU (inputs; solid on
the chart). USE AI ↓ copies the AI row into your empty fields. Every column
uses the same fixed row heights (`PS_H`) so the rows line up across groups.

**AI suggestions never sit inside your fields.** Showing the AI's values as
placeholders was tried: raised to `muted` for contrast, they read as values
already entered ("are these the AI's or mine?"). An AI value gets its own
row or cell with an AI tag; an empty input shows only `—`.

**Review** shows the morning's plan graded against the session on the 1m
chart. Where the trader saved no level, it shows that morning's AI level
tagged AI.

**Selection is amber, never blue** (Dec 2026; the trader found blue abrasive and
off theme). The selected or open row gets the sidebar's treatment, a `selEdge`
bar over a `selBg` wash with its text left in `ink`; the active chart and an open
panel get a `selEdge` outline. The current ticker's name in a page header is
`ink`. `blue` stays a data color: tickers in tables, Long, ordinary econ events.

## Contrast

Measured against WCAG 2 (4.5:1 for body text, 3:1 for text 18px+ or bold
14px+ and for graphics), on `surface` unless noted. An audit in December 2026
found `ghost` (2.5), `faint` (3.8), the faded Chg/RS numbers (2.1), the chart
axis (4.1), the active-timeframe blue (3.5) and the old sidebar's inactive
items (3.6) short, and these values replaced them:

| Color | Ratio | Note |
|---|---|---|
| `ink` / `body` / `muted` | 16.0 / 14.6 / 11.7 | unchanged |
| `dim` `oklch(0.7 0.01 260)` | 6.9 | was 0.6 |
| `faint` `oklch(0.64 0.01 260)` | 5.5 | was 0.55 |
| `ghost` `oklch(0.6 0.008 260)` | 4.7 | was 0.45 |
| `rule` `oklch(0.45 0.008 260)` | 2.5 | the old `ghost`, kept for lines and guides only |
| accents (`green`, `red`, `amber`, `blue`, `purple`) | 6.8–9.4 | unchanged |
| Chg/RS at the smallest move (red at 0.78 opacity) | 4.5 | fade floor was 0.4 |
| sparklines at the smallest move (0.55 opacity) | ~3 | graphics, so 3:1 |
| chart `axis` `#9598a1` on `#1a1b1f` | 6.0 | was TradingView's `#787b86` |
| chart `active` (`amber`: Next, sliders) | ~7 | was `#5b8cff`, dropped with the other blue selections |
| AI value at the farthest rung (`muted` at 0.7, on `sunken`) | 6.3 | v2 strip and panel AI rows |
| old UI `T.faint` `#8F8F8F` on `T.bg` | 5.7 | was `#6E6E6E` |

Rules: no text below `ghost`; `rule` is never text. Faded numbers keep 0.78
opacity at least. Check a new color with the WCAG formula before using it
for text, and add it here.
