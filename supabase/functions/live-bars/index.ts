// live-bars: real-time 1m candles for the webapp's charts while the trader has
// a chart open.
//
// Completed minutes come from Yahoo's chart endpoint, which is full-market
// (every exchange's trades and volume) and about a second behind. It is
// unofficial: no key, no published limit (third parties estimate ~2,000
// requests/hour per IP), and it can throttle or change without notice. So any
// Yahoo failure falls back to Alpaca's free IEX feed (a few % of the market's
// trades: stand-in candles) for 5 minutes, then Yahoo is tried again. Nothing
// here is written to the database; the browser keeps the bars in memory.
//
// GET ?symbol=SPY&since=<epoch s>
//   session  today's schedule from Alpaca's calendar (epoch s: pre, open,
//            close), or null on a market holiday / weekend
//   feed     "yahoo" when `full` came from Yahoo, "iex" when it fell back
//   full     Yahoo's completed 1m bars from 2 minutes before `since`,
//            [t, o, h, l, c, v]
//   bars     with feed "iex": IEX's completed 1m bars with t >= since (default:
//            today's premarket start); only fetched once a minute has closed
//            since `since`
//   forming  the current minute built from IEX trades so far, its close moved
//            to Yahoo's latest price when there is one (Yahoo doesn't give the
//            forming minute's OHLC), or null
//   sip      with &sip_since=<epoch s>: full-market (SIP) 1m bars from then up
//            to sip_through. The free plan withholds SIP's latest 15 minutes,
//            so the browser shows IEX only for the newest ~16 bars and swaps
//            in the real bar (prices and volume) as each one ages past that.
//            Fetched once a minute; omitted if the SIP call fails.
//
// The browser decides when to call (2s in regular hours, 60s premarket, never
// outside them or with the tab hidden). Market data only: no account or order
// endpoint is called. The calendar is on the trading host but is a read-only
// market schedule.
//
// Auth: the caller must be signed in as the Smaug user. verify_jwt is off
// because this checks the token itself against /auth/v1/user, which also
// works with the project's asymmetric signing keys.

const OWNER = "c0b48756-5f94-4862-886a-8ecdb7099ef6";
const NY = "America/New_York";
const DATA = "https://data.alpaca.markets";
const TRADING = (Deno.env.get("ALPACA_TRADING_URL") ?? "https://paper-api.alpaca.markets").replace(/\/$/, "");
const SUPABASE_URL = Deno.env.get("SUPABASE_URL")!;
const APIKEY = Deno.env.get("SUPABASE_ANON_KEY") ?? "sb_publishable_e3RuFiItE8K2lwt5IXkhIw_vowfx3AS";
const ORIGINS = [/^https:\/\/mdmeck\.github\.io$/, /^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/];

const alpacaHeaders = () => ({
  "APCA-API-KEY-ID": Deno.env.get("ALPACA_API_KEY_ID") ?? "",
  "APCA-API-SECRET-KEY": Deno.env.get("ALPACA_API_SECRET_KEY") ?? "",
});

const etParts = new Intl.DateTimeFormat("en-US", {
  timeZone: NY,
  hourCycle: "h23",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
});
const parts = (ms: number) => Object.fromEntries(etParts.formatToParts(ms).map((p) => [p.type, p.value]));
const etDate = (ms: number) => {
  const p = parts(ms);
  return `${p.year}-${p.month}-${p.day}`;
};
// epoch seconds of an ET wall-clock time ("0930" or "09:30") on a date
const etEpoch = (date: string, hhmm: string) => {
  const [y, mo, d] = date.split("-").map(Number);
  const hm = hhmm.replace(":", "");
  const guess = Date.UTC(y, mo - 1, d, +hm.slice(0, 2), +hm.slice(2, 4));
  const p = parts(guess);
  const offset = Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour, +p.minute, +p.second) - guess;
  return (guess - offset) / 1000;
};
// Alpaca's timestamps carry nanoseconds; Date.parse wants milliseconds at most
const toSec = (iso: string) => Date.parse(iso.replace(/(\.\d{3})\d+/, "$1")) / 1000;

type Session = { date: string; pre: number; open: number; close: number } | null;
let calCache: { date: string; session: Session } | null = null;

async function alpaca(url: string) {
  const r = await fetch(url, { headers: alpacaHeaders() });
  if (!r.ok) throw Object.assign(new Error(`Alpaca ${r.status}: ${(await r.text()).slice(0, 300)}`), { status: r.status });
  return r.json();
}

async function session(nowMs: number): Promise<Session> {
  const date = etDate(nowMs);
  if (calCache?.date === date) return calCache.session;
  const cal = await alpaca(`${TRADING}/v2/calendar?start=${date}&end=${date}`);
  const day = Array.isArray(cal) ? cal.find((c) => c.date === date) : null;
  const s = day
    ? { date, pre: etEpoch(date, day.session_open ?? "0400"), open: etEpoch(date, day.open), close: etEpoch(date, day.close) }
    : null;
  calCache = { date, session: s };
  return s;
}

// every page of a paged Alpaca data endpoint
async function paged(url: string, key: "bars" | "trades") {
  const out: any[] = [];
  let token = "";
  for (let i = 0; i < 20; i++) {
    const j = await alpaca(url + (token ? `&page_token=${token}` : ""));
    out.push(...(j[key] ?? []));
    token = j.next_page_token;
    if (!token) break;
  }
  return out;
}

const iso = (sec: number) => new Date(sec * 1000).toISOString();
const px = (v: number) => Math.round(v * 10000) / 10000; // Yahoo sends float noise

// Yahoo is skipped for 5 minutes after a failure (throttled, blocked, changed)
let yahooPausedUntil = 0;
// completed full-market minutes from `since`, plus the latest price
// (the last two minutes are re-read every poll: Yahoo can still be counting a
// minute's late prints just after it closes)
async function yahoo(sym: string, since: number, minute: number) {
  const from = Math.min(since, minute) - 120;
  const r = await fetch(
    `https://query1.finance.yahoo.com/v8/finance/chart/${sym}?interval=1m&includePrePost=true&period1=${from}&period2=${minute + 120}`,
    { headers: { "User-Agent": "Mozilla/5.0" } },
  );
  if (!r.ok) throw new Error(`Yahoo ${r.status}`);
  const res = (await r.json())?.chart?.result?.[0];
  const ts: number[] | undefined = res?.timestamp;
  const q = res?.indicators?.quote?.[0];
  if (!res || !q) throw new Error("Yahoo: unexpected response");
  const full: number[][] = [];
  let last: number | null = null;
  (ts ?? []).forEach((t, i) => {
    const c = q.close?.[i];
    if (c == null) return; // a minute with no trades, or the forming one
    if (t >= minute) last = px(c); // Yahoo's newest point: the latest trade
    else if (t % 60 === 0 && t >= from && q.open[i] != null)
      full.push([t, px(q.open[i]), px(q.high[i]), px(q.low[i]), px(c), q.volume?.[i] ?? 0]);
  });
  return { full, last: last ?? (res.meta?.regularMarketTime >= minute ? px(res.meta.regularMarketPrice) : null) };
}
// a failed SIP call isn't retried for 5 minutes, so a plan limit can't double
// every 2s poll
let sipPausedUntil = 0;

async function handle(req: Request, json: (b: unknown, s?: number) => Response) {
  const url = new URL(req.url);
  const symbol = (url.searchParams.get("symbol") ?? "SPY").toUpperCase();
  if (!/^[A-Z][A-Z.]{0,5}$/.test(symbol)) return json({ error: "bad symbol" }, 400);
  const nowMs = Date.now();
  const now = Math.floor(nowMs / 1000);
  const s = await session(nowMs);
  if (!s || now < s.pre) return json({ now, session: s, bars: [], forming: null, feed: "iex" });

  const sinceParam = Number(url.searchParams.get("since"));
  const since = Number.isFinite(sinceParam) && sinceParam > 0 ? Math.max(sinceParam, s.pre) : s.pre;
  const minute = now - (now % 60);
  const sym = encodeURIComponent(symbol);

  // the forming minute, from its trades (regular + extended hours only)
  const tradesP =
    now < s.close + 60 * 240
      ? paged(`${DATA}/v2/stocks/${sym}/trades?feed=iex&limit=10000&sort=asc&start=${iso(minute)}`, "trades")
      : Promise.resolve([]);
  tradesP.catch(() => {}); // still rejects in Promise.all below; this only keeps
  // a failure during the Yahoo wait from counting as unhandled
  // full-market bars old enough for the free plan (16m back, to be safe)
  const sipThrough = minute - 16 * 60;
  const sipParam = Number(url.searchParams.get("sip_since"));
  const sipSince = Number.isFinite(sipParam) && sipParam > 0 ? Math.max(sipParam, s.pre) : s.pre;
  const sipP =
    url.searchParams.has("sip_since") && sipThrough > sipSince && nowMs > sipPausedUntil
      ? paged(
          `${DATA}/v2/stocks/${sym}/bars?timeframe=1Min&feed=sip&adjustment=split&limit=10000&sort=asc&start=${iso(sipSince)}&end=${iso(sipThrough - 1)}`,
          "bars",
        ).catch((e) => {
          console.error("sip", e);
          sipPausedUntil = nowMs + 300_000;
          return null;
        })
      : Promise.resolve(null);
  // completed minutes and the latest price from Yahoo, unless it's paused
  // (the IEX trades and SIP calls above are already in flight)
  let yh: { full: number[][]; last: number | null } | null = null;
  if (nowMs > yahooPausedUntil) {
    try {
      yh = await yahoo(sym, since, minute);
    } catch (e) {
      console.error("yahoo", e);
      yahooPausedUntil = nowMs + 300_000;
    }
  }
  // IEX's completed bars only as the fallback, and only when a whole minute
  // may have closed since `since`
  const barsP =
    !yh && minute > since
      ? paged(
          `${DATA}/v2/stocks/${sym}/bars?timeframe=1Min&feed=iex&adjustment=split&limit=10000&sort=asc&start=${iso(since)}`,
          "bars",
        )
      : Promise.resolve([]);
  const [rawBars, trades, rawSip] = await Promise.all([barsP, tradesP, sipP]);
  const sip = rawSip
    ?.map((b) => [toSec(b.t), b.o, b.h, b.l, b.c, b.v])
    .filter((b) => b[0] >= sipSince && b[0] < sipThrough);

  const bars = rawBars
    .map((b) => [toSec(b.t), b.o, b.h, b.l, b.c, b.v])
    .filter((b) => b[0] >= since && b[0] < minute);
  let forming: number[] | null = null;
  for (const t of trades) {
    if (toSec(t.t) < minute) continue;
    if (!forming) forming = [minute, t.p, t.p, t.p, t.p, 0];
    forming[2] = Math.max(forming[2], t.p);
    forming[3] = Math.min(forming[3], t.p);
    forming[4] = t.p;
    forming[5] += t.s;
  }
  if (yh?.last != null) {
    // the full market's latest trade is the truer close
    if (!forming) forming = [minute, yh.last, yh.last, yh.last, yh.last, 0];
    forming[2] = Math.max(forming[2], yh.last);
    forming[3] = Math.min(forming[3], yh.last);
    forming[4] = yh.last;
  }
  return json({
    now,
    session: s,
    feed: yh ? "yahoo" : "iex",
    full: yh ? yh.full : [],
    bars,
    forming,
    ...(sip ? { sip, sip_through: sipThrough } : {}),
  });
}

// A poll every 2s shouldn't wait on the auth server each time: a token that
// checked out is trusted for a minute (access tokens live an hour).
const okTokens = new Map<string, number>();
async function isOwner(auth: string) {
  const now = Date.now();
  if ((okTokens.get(auth) ?? 0) > now) return true;
  if (!auth.startsWith("Bearer ")) return false;
  const who = await fetch(`${SUPABASE_URL}/auth/v1/user`, { headers: { Authorization: auth, apikey: APIKEY } });
  const user = who.ok ? await who.json() : null;
  if (user?.id !== OWNER) return false;
  for (const [k, exp] of okTokens) if (exp <= now) okTokens.delete(k);
  okTokens.set(auth, now + 60_000);
  return true;
}

Deno.serve(async (req) => {
  const origin = req.headers.get("Origin") ?? "";
  const cors: Record<string, string> = ORIGINS.some((re) => re.test(origin))
    ? {
        "Access-Control-Allow-Origin": origin,
        "Access-Control-Allow-Headers": "authorization, apikey, content-type, x-client-info",
        "Access-Control-Allow-Methods": "GET, OPTIONS",
        // each preflight is a billed invocation too: let the browser reuse it
        // (Chrome caps this at 2h; its default is 5s, i.e. one per poll)
        "Access-Control-Max-Age": "7200",
        Vary: "Origin",
      }
    : {};
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", ...cors } });
  if (req.method === "OPTIONS") return new Response(null, { status: 204, headers: cors });
  if (req.method !== "GET") return json({ error: "GET only" }, 405);

  const auth = req.headers.get("Authorization") ?? "";
  if (!(await isOwner(auth))) return json({ error: "not signed in as the Smaug user" }, 401);

  try {
    return await handle(req, json);
  } catch (e) {
    const status = (e as { status?: number }).status === 429 ? 429 : 502;
    return json({ error: String((e as Error).message ?? e) }, status);
  }
});
