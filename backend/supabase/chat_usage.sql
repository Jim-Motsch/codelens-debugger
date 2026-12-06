-- CodeLens: server-side AI chat usage tracking.
-- Run this once in the Supabase dashboard (SQL Editor) before deploying.

create table if not exists public.chat_usage (
  user_id uuid not null references auth.users (id) on delete cascade,
  day date not null,
  count integer not null default 0,
  primary key (user_id, day)
);

-- Only the backend (service role key) touches this table.
-- RLS on with no policies means the public anon key can't read or write it.
alter table public.chat_usage enable row level security;

-- Atomically add one message for (user, day) if under the limit.
-- Returns the new count, or -1 if the limit was already reached.
create or replace function public.increment_chat_usage(p_user_id uuid, p_day date, p_limit integer)
returns integer
language plpgsql
security definer
set search_path = public
as $$
declare
  new_count integer;
begin
  insert into public.chat_usage (user_id, day, count)
  values (p_user_id, p_day, 1)
  on conflict (user_id, day) do update
    set count = public.chat_usage.count + 1
    where public.chat_usage.count < p_limit
  returning count into new_count;

  if new_count is null or new_count > p_limit then
    return -1;
  end if;
  return new_count;
end;
$$;

-- Give one message back when the AI call failed.
create or replace function public.decrement_chat_usage(p_user_id uuid, p_day date)
returns void
language sql
security definer
set search_path = public
as $$
  update public.chat_usage
     set count = greatest(count - 1, 0)
   where user_id = p_user_id and day = p_day;
$$;

-- Don't let the public anon/authenticated roles call these functions.
revoke all on function public.increment_chat_usage(uuid, date, integer) from public, anon, authenticated;
revoke all on function public.decrement_chat_usage(uuid, date) from public, anon, authenticated;
grant execute on function public.increment_chat_usage(uuid, date, integer) to service_role;
grant execute on function public.decrement_chat_usage(uuid, date) to service_role;
