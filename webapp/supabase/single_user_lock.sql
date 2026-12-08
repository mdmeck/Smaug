-- Smaug is single-user. This closes sign-up at the database, so a new account
-- can't be created by any route: "Sign in with Google" from a stranger's
-- Google account, an email sign-up with the public anon key, or a magic link.
--
-- Why it doesn't lock the owner out: Supabase links a Google sign-in to an
-- existing user whose confirmed email matches. Linking adds a row to
-- auth.identities, not auth.users, so this trigger never fires for it, and the
-- owner keeps the same user id (c0b48756-...), so every RLS policy and the
-- routine's explicit user_id keep working.
--
-- Belt and braces with the dashboard switch (Authentication > Sign In /
-- Providers > "Allow new users to sign up" = off). Either one alone blocks a
-- new Google account; this one can't be undone by a stray toggle.
--
-- Run once by hand in the Supabase SQL Editor (there are no migrations).
-- To add a user later: drop trigger smaug_single_user on auth.users;

create or replace function public.smaug_block_new_users()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  raise exception 'Smaug is single-user: new accounts are disabled';
end;
$$;

drop trigger if exists smaug_single_user on auth.users;
create trigger smaug_single_user
  before insert on auth.users
  for each row execute function public.smaug_block_new_users();
