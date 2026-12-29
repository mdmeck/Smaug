-- Once-a-minute live quotes: pg_cron calls the watch-tick Edge Function, which
-- writes live_quotes (table in schema.sql). Run once in the SQL Editor after
-- deploying watch-tick.
--
-- The schedule is wide (weekdays 08:00-21:59 UTC, enough for premarket to the
-- close in both EST and EDT); the function checks Alpaca's calendar and
-- returns without calling Alpaca outside the session. ~840 invocations a
-- weekday, ~18k a month, against the free plan's 500k.
--
-- The bearer token is generated here and lives only in Vault: the cron job
-- reads it, and watch-tick checks callers with watch_tick_token_ok().

create extension if not exists pg_cron;
create extension if not exists pg_net;

select vault.create_secret(encode(extensions.gen_random_bytes(32), 'hex'), 'watch_tick_secret')
where not exists (select 1 from vault.secrets where name = 'watch_tick_secret');

create or replace function public.watch_tick_token_ok(token text)
returns boolean
language sql
security definer
set search_path = ''
as $$
  select exists (select 1 from vault.decrypted_secrets where name = 'watch_tick_secret' and decrypted_secret = token);
$$;
revoke execute on function public.watch_tick_token_ok(text) from public, anon, authenticated;
grant execute on function public.watch_tick_token_ok(text) to service_role;

select cron.schedule(
  'watch-tick',
  '* 8-21 * * 1-5',
  $$
  select net.http_post(
    url := 'https://uslbwanjvritktievkxc.supabase.co/functions/v1/watch-tick',
    headers := jsonb_build_object(
      'Content-Type', 'application/json',
      'Authorization', 'Bearer ' || (select decrypted_secret from vault.decrypted_secrets where name = 'watch_tick_secret')
    ),
    body := '{}'::jsonb,
    timeout_milliseconds := 20000
  );
  $$
);

-- Pause / resume / remove:
--   select cron.alter_job((select jobid from cron.job where jobname = 'watch-tick'), active := false);
--   select cron.unschedule('watch-tick');
-- Recent runs (net._http_response keeps the function's answers ~6h):
--   select status_code, content, created from net._http_response order by created desc limit 10;
