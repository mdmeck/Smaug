// watch-tick: once a minute, the latest quote for every watchlist ticker,
// from Alpaca's free IEX feed, into live_quotes (one row per ticker).
//
// Called by pg_cron (see webapp/supabase/live_quotes.sql), not the browser:
// it has to keep running with the page closed, because it's what alerts will
// read. One Alpaca snapshot request covers the whole list, so the cost is one
// invocation a minute however many tickers there are.
//
// Runs only from premarket to the close of a market day (Alpaca's calendar);
// the cron fires on weekday hours wide enough for both EST and EDT, and an
// invocation outside the session returns without calling Alpaca.
//
// IEX caveats: prices track the full market closely; volume is a few % of it,
// and prev_close is IEX's last print of the prior day, which can differ from
// the official close by a cent or two.
//
// Auth: Bearer <Vault secret 'watch_tick_secret'>. The secret was generated in
// the database and lives only in Vault: the cron job reads it there, and this
// asks the database (watch_tick_token_ok, service-role only) whether a token
// matches. Market data only: no account or order endpoint.

const OWNER = "c0b48756-5f94-4862-886a-8ecdb7099ef6";
const NY = "America/New_York";
const DATA = "https://data.alpaca.markets";
const TRADING = (Deno.env.get("ALPACA_TRADING_URL") ?? "https://paper-api.alpaca.markets").replace(/\/$/, "");
const SUPABASE_URL = Deno.env.get("SUPABASE_URL")!;
const SERVICE_KEY = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!;

const alpacaHeaders = () => ({
  "APCA-API-KEY-ID": Deno.env.get("ALPACA_API_KEY_ID") ?? "",
  "APCA-API-SECRET-KEY": Deno.env.get("ALPACA_API_SECRET_KEY") ?? "",
});

// --- same session helpers as live-bars (kept in step by hand) ---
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
const etEpoch = (date: string, hhmm: string) => {
  const [y, mo, d] = date.split("-").map(Number);
  const hm = hhmm.replace(":", "");
  const guess = Date.UTC(y, mo - 1, d, +hm.slice(0, 2), +hm.slice(2, 4));
  const p = parts(guess);
  const offset = Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour, +p.minute, +p.second) - guess;
  return (guess - offset) / 1000;
};

type Session = { date: string; pre: number; open: number; close: number } | null;
let calCache: { date: string; session: Session } | null = null;

async function alpaca(url: string) {
  const r = await fetch(url, { headers: alpacaHeaders() });
  if (!r.ok) throw new Error(`Alpaca ${r.status}: ${(await r.text()).slice(0, 300)}`);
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
// ---

async function rest(path: string, init: RequestInit = {}) {
  const r = await fetch(`${SUPABASE_URL}/rest/v1/${path}`, {
    ...init,
    headers: { apikey: SERVICE_KEY, Authorization: `Bearer ${SERVICE_KEY}`, "Content-Type": "application/json", ...(init.headers ?? {}) },
  });
  // PostgREST puts the reason in the body; keep it
  if (!r.ok) throw new Error(`PostgREST ${r.status}: ${(await r.text()).slice(0, 300)}`);
  const text = await r.text(); // empty on return=minimal
  return text ? JSON.parse(text) : null;
}

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

// a token that checked out is trusted for 10 minutes (the cron sends the
// same one every minute)
let okToken = { token: "", until: 0 };
async function authorized(req: Request) {
  const token = (req.headers.get("Authorization") ?? "").replace(/^Bearer /, "");
  if (!token) return false;
  if (okToken.token === token && okToken.until > Date.now()) return true;
  const ok = await rest("rpc/watch_tick_token_ok", { method: "POST", body: JSON.stringify({ token }) });
  if (ok === true) okToken = { token, until: Date.now() + 600_000 };
  return ok === true;
}

Deno.serve(async (req) => {
  if (!(await authorized(req))) return json({ error: "unauthorized" }, 401);
  try {
    const nowMs = Date.now();
    const now = nowMs / 1000;
    const s = await session(nowMs);
    if (!s || now < s.pre || now > s.close + 60) return json({ skipped: "outside the session" });

    const list: { ticker: string }[] = await rest(`watchlist?select=ticker&user_id=eq.${OWNER}`);
    const symbols = [...new Set(list.map((r) => r.ticker.toUpperCase()).filter((t) => /^[A-Z][A-Z.]{0,5}$/.test(t)))];
    if (!symbols.length) return json({ skipped: "empty watchlist" });

    const snaps = await alpaca(`${DATA}/v2/stocks/snapshots?feed=iex&symbols=${symbols.map(encodeURIComponent).join(",")}`);
    const at = new Date(nowMs).toISOString();
    const rows = symbols.flatMap((ticker) => {
      const x = snaps?.[ticker];
      const trade = x?.latestTrade;
      if (!trade) return [];
      const m = x.minuteBar;
      const d = x.dailyBar;
      // dailyBar is the latest session IEX traded, which before today's first
      // regular-hours print is still yesterday's: only use it if it's today's
      const today = d && etDate(Date.parse(d.t)) === s.date;
      return [{
        user_id: OWNER,
        ticker,
        price: trade.p,
        trade_at: trade.t,
        prev_close: today ? x.prevDailyBar?.c ?? null : d?.c ?? null,
        day_open: today ? d.o : null,
        day_high: today ? d.h : null,
        day_low: today ? d.l : null,
        day_volume: today ? d.v : null,
        minute_at: m?.t ?? null,
        minute_open: m?.o ?? null,
        minute_high: m?.h ?? null,
        minute_low: m?.l ?? null,
        minute_close: m?.c ?? null,
        minute_volume: m?.v ?? null,
        feed: "iex",
        updated_at: at,
      }];
    });
    if (rows.length) {
      await rest("live_quotes?on_conflict=user_id,ticker", {
        method: "POST",
        headers: { Prefer: "resolution=merge-duplicates,return=minimal" },
        body: JSON.stringify(rows),
      });
    }
    return json({ updated: rows.length, of: symbols.length });
  } catch (e) {
    console.error(e);
    return json({ error: String((e as Error).message ?? e) }, 502);
  }
});
