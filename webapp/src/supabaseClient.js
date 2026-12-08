import { createClient } from "@supabase/supabase-js";

// Public by design — protected by Row Level Security, not secrecy.
// See webapp/supabase/schema.sql for the policies that actually guard this data.
// createClient() throws synchronously on a malformed URL, which would crash
// the whole app (not just the Journal/Training Data tabs) — so this must
// stay a well-formed placeholder URL until real values are filled in.
const SUPABASE_URL = "https://uslbwanjvritktievkxc.supabase.co";
const SUPABASE_ANON_KEY = "sb_publishable_e3RuFiItE8K2lwt5IXkhIw_vowfx3AS";

// PKCE, not the implicit flow: Google sign-in comes back as ?code=... in the
// query string. The implicit flow returns tokens in the URL hash, which the
// tab router (#/morning-brief) rewrites on first render, so the session
// could be lost before supabase-js reads it.
export const supabase = createClient(SUPABASE_URL, SUPABASE_ANON_KEY, {
  auth: { flowType: "pkce" },
});
