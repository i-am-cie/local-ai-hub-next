-- v0.29.0 Cloud services MVP (idempotent, client-safe public migration)
-- Optional accounts/config sync/task history/remote pairing/team workspaces.
-- Security model: every private table has RLS; writes that need rate limits or
-- cross-row checks go through SECURITY DEFINER RPCs with fixed search_path.
-- service_role keys never appear in clients or this repository.

create extension if not exists pgcrypto;

-- ---------------------------------------------------------------------------
-- 1. Config sync (whitelisted payload only, enforced again client-side)
-- ---------------------------------------------------------------------------
create table if not exists public.user_settings (
  user_id uuid not null references auth.users(id) on delete cascade,
  device_id text not null check (char_length(device_id) between 4 and 64),
  payload jsonb not null default '{}'::jsonb check (pg_column_size(payload) <= 65536),
  updated_at timestamptz not null default now(),
  primary key (user_id, device_id)
);
alter table public.user_settings enable row level security;
revoke all on public.user_settings from anon, authenticated, public;
grant select, insert, update, delete on public.user_settings to authenticated;
drop policy if exists user_settings_own on public.user_settings;
create policy user_settings_own on public.user_settings
  for all to authenticated
  using (user_id = auth.uid())
  with check (user_id = auth.uid());

-- ---------------------------------------------------------------------------
-- 2. Task history (cloud-safe summaries, no local paths/logs)
-- ---------------------------------------------------------------------------
create table if not exists public.task_history (
  user_id uuid not null references auth.users(id) on delete cascade,
  device_id text not null check (char_length(device_id) between 4 and 64),
  task_id text not null check (char_length(task_id) between 1 and 80),
  title text not null default '' check (char_length(title) <= 200),
  status text not null default '' check (char_length(status) <= 32),
  engine text not null default '' check (char_length(engine) <= 80),
  artifacts jsonb not null default '[]'::jsonb check (pg_column_size(artifacts) <= 16384),
  created_at timestamptz,
  updated_at timestamptz not null default now(),
  primary key (user_id, device_id, task_id)
);
create index if not exists task_history_user_updated_idx on public.task_history (user_id, updated_at desc);
alter table public.task_history enable row level security;
revoke all on public.task_history from anon, authenticated, public;
grant select, insert, update, delete on public.task_history to authenticated;
drop policy if exists task_history_own on public.task_history;
create policy task_history_own on public.task_history
  for all to authenticated
  using (user_id = auth.uid())
  with check (user_id = auth.uid());

-- ---------------------------------------------------------------------------
-- 3. Rate limit primitive (internal; not executable by clients directly)
-- ---------------------------------------------------------------------------
create table if not exists public.cloud_rate_limits (
  bucket_key text primary key,
  window_start timestamptz not null default now(),
  count integer not null default 0
);
alter table public.cloud_rate_limits enable row level security;
revoke all on public.cloud_rate_limits from anon, authenticated, public;

create or replace function public.cloud_rate_hit(p_bucket text, p_limit integer, p_window interval)
returns boolean
language plpgsql
security definer
set search_path = public
as $$
declare
  v_row public.cloud_rate_limits%rowtype;
begin
  insert into public.cloud_rate_limits (bucket_key, window_start, count)
  values (left(p_bucket, 200), now(), 1)
  on conflict (bucket_key) do update set
    count = case when public.cloud_rate_limits.window_start + p_window < now()
                 then 1 else public.cloud_rate_limits.count + 1 end,
    window_start = case when public.cloud_rate_limits.window_start + p_window < now()
                        then now() else public.cloud_rate_limits.window_start end
  returning * into v_row;
  return v_row.count <= greatest(1, p_limit);
end;
$$;
revoke all on function public.cloud_rate_hit(text, integer, interval) from public, anon, authenticated;

-- ---------------------------------------------------------------------------
-- 4. Remote pairing & limited mobile control
-- ---------------------------------------------------------------------------
create table if not exists public.remote_sessions (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  device_id text not null check (char_length(device_id) between 4 and 64),
  code_hash text not null check (code_hash ~ '^[0-9a-f]{64}$'),
  expires_at timestamptz not null,
  attempts integer not null default 0 check (attempts >= 0),
  status text not null default 'pending' check (status in ('pending', 'paired', 'revoked', 'expired')),
  token_hash text,
  token_expires_at timestamptz,
  max_commands_per_minute integer not null default 20 check (max_commands_per_minute between 1 and 60),
  paired_at timestamptz,
  created_at timestamptz not null default now()
);
create index if not exists remote_sessions_device_idx on public.remote_sessions (device_id, status);
alter table public.remote_sessions enable row level security;
revoke all on public.remote_sessions from anon, authenticated, public;
grant select, insert, update, delete on public.remote_sessions to authenticated;
drop policy if exists remote_sessions_own on public.remote_sessions;
create policy remote_sessions_own on public.remote_sessions
  for all to authenticated
  using (user_id = auth.uid())
  with check (user_id = auth.uid());

create table if not exists public.remote_commands (
  id uuid primary key default gen_random_uuid(),
  session_id uuid not null references public.remote_sessions(id) on delete cascade,
  user_id uuid not null references auth.users(id) on delete cascade,
  device_id text not null,
  task_id text not null check (char_length(task_id) between 1 and 80),
  action text not null check (action in ('pause', 'resume', 'cancel', 'approve')),
  status text not null default 'pending' check (status in ('pending', 'done', 'rejected', 'expired')),
  result jsonb not null default '{}'::jsonb check (pg_column_size(result) <= 8192),
  created_at timestamptz not null default now(),
  expires_at timestamptz not null default now() + interval '5 minutes',
  ack_at timestamptz
);
create index if not exists remote_commands_device_idx on public.remote_commands (device_id, status, created_at);
alter table public.remote_commands enable row level security;
revoke all on public.remote_commands from anon, authenticated, public;
grant select, update on public.remote_commands to authenticated;
drop policy if exists remote_commands_own_select on public.remote_commands;
create policy remote_commands_own_select on public.remote_commands
  for select to authenticated using (user_id = auth.uid());
drop policy if exists remote_commands_own_update on public.remote_commands;
create policy remote_commands_own_update on public.remote_commands
  for update to authenticated
  using (user_id = auth.uid())
  with check (user_id = auth.uid() and status in ('done', 'rejected', 'expired'));

-- Mobile pairing: exchanges one-time code (hash stored) for short-lived token.
create or replace function public.pair_remote_session(p_device_id text, p_code text)
returns jsonb
language plpgsql
security definer
set search_path = public, extensions
as $$
declare
  v_row public.remote_sessions%rowtype;
  v_hash text;
  v_token text;
  v_token_hash text;
  v_expires timestamptz;
begin
  if p_device_id is null or char_length(p_device_id) not between 4 and 64 then
    raise exception 'invalid device';
  end if;
  if p_code is null or p_code !~ '^[0-9]{6}$' then
    raise exception 'invalid code';
  end if;
  if not public.cloud_rate_hit('pair:' || p_device_id, 10, interval '10 minutes') then
    raise exception 'rate limited';
  end if;
  v_hash := encode(digest(p_device_id || ':' || p_code, 'sha256'), 'hex');
  select * into v_row from public.remote_sessions
   where device_id = p_device_id and status = 'pending'
   order by created_at desc limit 1 for update;
  if not found then
    raise exception 'no pending pairing';
  end if;
  if v_row.expires_at < now() or v_row.attempts >= 5 then
    update public.remote_sessions set status = 'expired' where id = v_row.id;
    raise exception 'pairing expired';
  end if;
  if v_row.code_hash <> v_hash then
    update public.remote_sessions set attempts = attempts + 1 where id = v_row.id;
    raise exception 'invalid code';
  end if;
  v_token := encode(gen_random_bytes(32), 'hex');
  v_token_hash := encode(digest(v_token, 'sha256'), 'hex');
  v_expires := now() + interval '24 hours';
  update public.remote_sessions
     set status = 'paired', paired_at = now(), token_hash = v_token_hash,
         token_expires_at = v_expires, code_hash = encode(gen_random_bytes(32), 'hex')
   where id = v_row.id;
  return jsonb_build_object('session_id', v_row.id, 'device_id', v_row.device_id,
                            'token', v_token, 'token_expires_at', v_expires);
end;
$$;
-- Remove helper token-hash lookups from public API surface.
create or replace function public.mobile_session_for_token(p_token text)
returns public.remote_sessions
language plpgsql
security definer
set search_path = public, extensions
as $$
declare
  v_row public.remote_sessions%rowtype;
begin
  if p_token is null or char_length(p_token) not between 32 and 128 then
    raise exception 'invalid token';
  end if;
  select * into v_row from public.remote_sessions
   where token_hash = encode(digest(p_token, 'sha256'), 'hex')
     and status = 'paired' and token_expires_at > now()
   limit 1;
  if not found then
    raise exception 'session invalid or expired';
  end if;
  return v_row;
end;
$$;
revoke all on function public.mobile_session_for_token(text) from public, anon, authenticated;

create or replace function public.mobile_list_tasks(p_token text)
returns table (task_id text, title text, status text, engine text, artifacts jsonb, created_at timestamptz, updated_at timestamptz)
language plpgsql
security definer
set search_path = public, extensions
as $$
declare
  v_s public.remote_sessions%rowtype;
begin
  v_s := public.mobile_session_for_token(p_token);
  if not public.cloud_rate_hit('mobile-tasks:' || v_s.id::text, 120, interval '1 minute') then
    raise exception 'rate limited';
  end if;
  return query
    select t.task_id, t.title, t.status, t.engine, t.artifacts, t.created_at, t.updated_at
      from public.task_history t
     where t.user_id = v_s.user_id and t.device_id = v_s.device_id
     order by t.updated_at desc limit 100;
end;
$$;

create or replace function public.mobile_enqueue_command(p_token text, p_task_id text, p_action text)
returns jsonb
language plpgsql
security definer
set search_path = public, extensions
as $$
declare
  v_s public.remote_sessions%rowtype;
  v_id uuid;
  v_pending integer;
begin
  v_s := public.mobile_session_for_token(p_token);
  if p_action is null or p_action not in ('pause', 'resume', 'cancel', 'approve') then
    raise exception 'action not allowed';
  end if;
  if p_task_id is null or char_length(p_task_id) not between 1 and 80 then
    raise exception 'invalid task';
  end if;
  if not exists (select 1 from public.task_history t
                  where t.user_id = v_s.user_id and t.device_id = v_s.device_id and t.task_id = p_task_id) then
    raise exception 'task not found';
  end if;
  if not public.cloud_rate_hit('mobile-cmd:' || v_s.id::text, least(v_s.max_commands_per_minute, 20), interval '1 minute') then
    raise exception 'rate limited';
  end if;
  select count(*) into v_pending from public.remote_commands c
   where c.session_id = v_s.id and c.status = 'pending' and c.expires_at > now();
  if v_pending >= 5 then
    raise exception 'too many pending commands';
  end if;
  insert into public.remote_commands (session_id, user_id, device_id, task_id, action)
  values (v_s.id, v_s.user_id, v_s.device_id, p_task_id, p_action)
  returning id into v_id;
  return jsonb_build_object('id', v_id, 'task_id', p_task_id, 'action', p_action, 'status', 'pending');
end;
$$;

create or replace function public.mobile_list_commands(p_token text)
returns table (id uuid, task_id text, action text, status text, result jsonb, created_at timestamptz, ack_at timestamptz, expires_at timestamptz)
language plpgsql
security definer
set search_path = public, extensions
as $$
declare
  v_s public.remote_sessions%rowtype;
begin
  v_s := public.mobile_session_for_token(p_token);
  if not public.cloud_rate_hit('mobile-list:' || v_s.id::text, 120, interval '1 minute') then
    raise exception 'rate limited';
  end if;
  return query
    select c.id, c.task_id, c.action, c.status, c.result, c.created_at, c.ack_at, c.expires_at
      from public.remote_commands c
     where c.session_id = v_s.id
     order by c.created_at desc limit 20;
end;
$$;

revoke all on function public.pair_remote_session(text, text) from public;
revoke all on function public.mobile_list_tasks(text) from public;
revoke all on function public.mobile_enqueue_command(text, text, text) from public;
revoke all on function public.mobile_list_commands(text) from public;
grant execute on function public.pair_remote_session(text, text) to anon, authenticated;
grant execute on function public.mobile_list_tasks(text) to anon, authenticated;
grant execute on function public.mobile_enqueue_command(text, text, text) to anon, authenticated;
grant execute on function public.mobile_list_commands(text) to anon, authenticated;

create or replace function public.desktop_poll_commands(p_device_id text)
returns table (id uuid, task_id text, action text, created_at timestamptz)
language plpgsql
security definer
set search_path = public, extensions
as $$
declare
  v_uid uuid := auth.uid();
begin
  if v_uid is null then
    raise exception 'not authenticated';
  end if;
  if not public.cloud_rate_hit('desktop-poll:' || v_uid::text || ':' || coalesce(p_device_id, ''), 120, interval '1 minute') then
    raise exception 'rate limited';
  end if;
  update public.remote_commands c set status = 'expired', ack_at = now()
   where c.user_id = v_uid and c.device_id = p_device_id and c.status = 'pending' and c.expires_at <= now();
  return query
    select c.id, c.task_id, c.action, c.created_at
      from public.remote_commands c
     where c.user_id = v_uid and c.device_id = p_device_id and c.status = 'pending' and c.expires_at > now()
     order by c.created_at asc limit 10;
end;
$$;
revoke all on function public.desktop_poll_commands(text) from public;
grant execute on function public.desktop_poll_commands(text) to authenticated;

-- ---------------------------------------------------------------------------
-- 5. Team workspaces
-- ---------------------------------------------------------------------------
create table if not exists public.workspaces (
  id uuid primary key default gen_random_uuid(),
  name text not null check (char_length(name) between 1 and 60),
  owner_id uuid not null references auth.users(id) on delete cascade,
  invite_code_hash text check (invite_code_hash is null or invite_code_hash ~ '^[0-9a-f]{64}$'),
  invite_expires_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create table if not exists public.workspace_members (
  workspace_id uuid not null references public.workspaces(id) on delete cascade,
  user_id uuid not null references auth.users(id) on delete cascade,
  role text not null default 'member' check (role in ('owner', 'admin', 'member')),
  joined_at timestamptz not null default now(),
  primary key (workspace_id, user_id)
);
create table if not exists public.workspace_tasks (
  workspace_id uuid not null references public.workspaces(id) on delete cascade,
  task_id text not null check (char_length(task_id) between 1 and 80),
  title text not null default '' check (char_length(title) <= 200),
  status text not null default '' check (char_length(status) <= 32),
  engine text not null default '' check (char_length(engine) <= 80),
  artifacts jsonb not null default '[]'::jsonb check (pg_column_size(artifacts) <= 16384),
  shared_by uuid not null references auth.users(id) on delete cascade,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  primary key (workspace_id, task_id)
);
create table if not exists public.workspace_audit (
  id uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references public.workspaces(id) on delete cascade,
  actor_id uuid not null references auth.users(id) on delete cascade,
  action text not null check (char_length(action) <= 40),
  detail jsonb not null default '{}'::jsonb check (pg_column_size(detail) <= 4096),
  created_at timestamptz not null default now()
);
create index if not exists workspace_members_user_idx on public.workspace_members (user_id);
create index if not exists workspace_audit_workspace_idx on public.workspace_audit (workspace_id, created_at desc);

create or replace function public.is_workspace_member(p_workspace_id uuid, p_user_id uuid)
returns boolean
language sql
stable
security definer
set search_path = public
as $$
  select exists (
    select 1 from public.workspace_members m
     where m.workspace_id = p_workspace_id and m.user_id = p_user_id
  );
$$;
create or replace function public.is_workspace_owner(p_workspace_id uuid, p_user_id uuid)
returns boolean
language sql
stable
security definer
set search_path = public
as $$
  select exists (
    select 1 from public.workspaces w
     where w.id = p_workspace_id and w.owner_id = p_user_id
  );
$$;

alter table public.workspaces enable row level security;
alter table public.workspace_members enable row level security;
alter table public.workspace_tasks enable row level security;
alter table public.workspace_audit enable row level security;

revoke all on public.workspaces from anon, authenticated, public;
revoke all on public.workspace_members from anon, authenticated, public;
revoke all on public.workspace_tasks from anon, authenticated, public;
revoke all on public.workspace_audit from anon, authenticated, public;
grant select on public.workspaces to authenticated;
grant select on public.workspace_members to authenticated;
grant select on public.workspace_tasks to authenticated;
grant select on public.workspace_audit to authenticated;
revoke all on function public.is_workspace_member(uuid, uuid) from public, anon, authenticated;
revoke all on function public.is_workspace_owner(uuid, uuid) from public, anon, authenticated;

drop policy if exists workspaces_member_select on public.workspaces;
create policy workspaces_member_select on public.workspaces
  for select to authenticated using (public.is_workspace_member(id, auth.uid()));
drop policy if exists workspace_members_member_select on public.workspace_members;
create policy workspace_members_member_select on public.workspace_members
  for select to authenticated using (public.is_workspace_member(workspace_id, auth.uid()));
drop policy if exists workspace_tasks_member_select on public.workspace_tasks;
create policy workspace_tasks_member_select on public.workspace_tasks
  for select to authenticated using (public.is_workspace_member(workspace_id, auth.uid()));
drop policy if exists workspace_audit_member_select on public.workspace_audit;
create policy workspace_audit_member_select on public.workspace_audit
  for select to authenticated using (public.is_workspace_member(workspace_id, auth.uid()));

create or replace function public.create_workspace(p_name text, p_invite_hash text, p_invite_expires_at timestamptz)
returns jsonb
language plpgsql
security definer
set search_path = public, extensions
as $$
declare
  v_uid uuid := auth.uid();
  v_id uuid;
begin
  if v_uid is null then raise exception 'not authenticated'; end if;
  if p_name is null or char_length(trim(p_name)) not between 1 and 60 then raise exception 'invalid name'; end if;
  if p_invite_hash is null or p_invite_hash !~ '^[0-9a-f]{64}$' then raise exception 'invalid invite'; end if;
  if p_invite_expires_at is null or p_invite_expires_at > now() + interval '30 days' then raise exception 'invalid expiry'; end if;
  if not public.cloud_rate_hit('workspace-create:' || v_uid::text, 10, interval '1 hour') then raise exception 'rate limited'; end if;
  insert into public.workspaces (name, owner_id, invite_code_hash, invite_expires_at)
  values (trim(p_name), v_uid, p_invite_hash, p_invite_expires_at) returning id into v_id;
  insert into public.workspace_members (workspace_id, user_id, role) values (v_id, v_uid, 'owner');
  insert into public.workspace_audit (workspace_id, actor_id, action, detail)
  values (v_id, v_uid, 'workspace_created', jsonb_build_object('name', trim(p_name)));
  return jsonb_build_object('id', v_id, 'name', trim(p_name), 'role', 'owner');
end;
$$;

create or replace function public.set_workspace_invite(p_workspace_id uuid, p_invite_hash text, p_invite_expires_at timestamptz)
returns jsonb
language plpgsql
security definer
set search_path = public, extensions
as $$
declare
  v_uid uuid := auth.uid();
begin
  if v_uid is null or not public.is_workspace_owner(p_workspace_id, v_uid) then raise exception 'owner only'; end if;
  if p_invite_hash is null or p_invite_hash !~ '^[0-9a-f]{64}$' then raise exception 'invalid invite'; end if;
  if p_invite_expires_at is null or p_invite_expires_at > now() + interval '30 days' then raise exception 'invalid expiry'; end if;
  if not public.cloud_rate_hit('invite:' || v_uid::text, 30, interval '1 hour') then raise exception 'rate limited'; end if;
  update public.workspaces
     set invite_code_hash = p_invite_hash, invite_expires_at = p_invite_expires_at, updated_at = now()
   where id = p_workspace_id;
  insert into public.workspace_audit (workspace_id, actor_id, action, detail)
  values (p_workspace_id, v_uid, 'invite_rotated', jsonb_build_object('expires_at', p_invite_expires_at));
  return jsonb_build_object('ok', true);
end;
$$;

create or replace function public.join_workspace(p_invite_code text)
returns jsonb
language plpgsql
security definer
set search_path = public, extensions
as $$
declare
  v_uid uuid := auth.uid();
  v_ws public.workspaces%rowtype;
begin
  if v_uid is null then raise exception 'not authenticated'; end if;
  if p_invite_code is null or char_length(p_invite_code) not between 6 and 128 then raise exception 'invalid invite code'; end if;
  if not public.cloud_rate_hit('join:' || v_uid::text, 10, interval '10 minutes') then raise exception 'rate limited'; end if;
  select * into v_ws from public.workspaces
   where invite_code_hash = encode(digest(p_invite_code, 'sha256'), 'hex')
     and invite_expires_at is not null and invite_expires_at > now()
   limit 1;
  if not found then raise exception 'invite invalid or expired'; end if;
  if not public.is_workspace_member(v_ws.id, v_uid) then
    insert into public.workspace_members (workspace_id, user_id, role) values (v_ws.id, v_uid, 'member');
    insert into public.workspace_audit (workspace_id, actor_id, action, detail)
    values (v_ws.id, v_uid, 'member_joined', jsonb_build_object('user_id', v_uid));
  end if;
  return jsonb_build_object('workspace_id', v_ws.id, 'role', 'member');
end;
$$;

create or replace function public.set_workspace_member(p_workspace_id uuid, p_user_id uuid, p_role text)
returns jsonb
language plpgsql
security definer
set search_path = public, extensions
as $$
declare
  v_uid uuid := auth.uid();
begin
  if v_uid is null or not public.is_workspace_owner(p_workspace_id, v_uid) then raise exception 'owner only'; end if;
  if p_role not in ('admin', 'member') then raise exception 'invalid role'; end if;
  if p_user_id = v_uid then raise exception 'owner role immutable'; end if;
  if not public.is_workspace_member(p_workspace_id, p_user_id) then raise exception 'not a member'; end if;
  if not public.cloud_rate_hit('member-role:' || v_uid::text, 60, interval '1 hour') then raise exception 'rate limited'; end if;
  update public.workspace_members set role = p_role where workspace_id = p_workspace_id and user_id = p_user_id;
  insert into public.workspace_audit (workspace_id, actor_id, action, detail)
  values (p_workspace_id, v_uid, 'role_changed', jsonb_build_object('user_id', p_user_id, 'role', p_role));
  return jsonb_build_object('ok', true);
end;
$$;

create or replace function public.remove_workspace_member(p_workspace_id uuid, p_user_id uuid)
returns jsonb
language plpgsql
security definer
set search_path = public, extensions
as $$
declare
  v_uid uuid := auth.uid();
begin
  if v_uid is null or not public.is_workspace_owner(p_workspace_id, v_uid) then raise exception 'owner only'; end if;
  if p_user_id = v_uid then raise exception 'owner cannot leave'; end if;
  if not public.cloud_rate_hit('member-remove:' || v_uid::text, 60, interval '1 hour') then raise exception 'rate limited'; end if;
  delete from public.workspace_members where workspace_id = p_workspace_id and user_id = p_user_id;
  insert into public.workspace_audit (workspace_id, actor_id, action, detail)
  values (p_workspace_id, v_uid, 'member_removed', jsonb_build_object('user_id', p_user_id));
  return jsonb_build_object('ok', true);
end;
$$;

create or replace function public.share_workspace_task(
  p_workspace_id uuid, p_task_id text, p_title text, p_status text, p_engine text, p_artifacts jsonb
)
returns jsonb
language plpgsql
security definer
set search_path = public, extensions
as $$
declare
  v_uid uuid := auth.uid();
begin
  if v_uid is null or not public.is_workspace_member(p_workspace_id, v_uid) then raise exception 'member only'; end if;
  if p_task_id is null or char_length(p_task_id) not between 1 and 80 then raise exception 'invalid task'; end if;
  if p_artifacts is null or pg_column_size(p_artifacts) > 16384 then raise exception 'artifacts too large'; end if;
  if not public.cloud_rate_hit('share:' || v_uid::text, 60, interval '1 minute') then raise exception 'rate limited'; end if;
  insert into public.workspace_tasks (workspace_id, task_id, title, status, engine, artifacts, shared_by, updated_at)
  values (p_workspace_id, p_task_id, left(coalesce(p_title, ''), 200), left(coalesce(p_status, ''), 32),
          left(coalesce(p_engine, ''), 80), p_artifacts, v_uid, now())
  on conflict (workspace_id, task_id) do update
    set title = excluded.title, status = excluded.status, engine = excluded.engine,
        artifacts = excluded.artifacts, updated_at = now();
  insert into public.workspace_audit (workspace_id, actor_id, action, detail)
  values (p_workspace_id, v_uid, 'task_shared', jsonb_build_object('task_id', p_task_id));
  return jsonb_build_object('workspace_id', p_workspace_id, 'task_id', p_task_id);
end;
$$;

create or replace function public.list_my_workspaces()
returns table (id uuid, name text, owner_id uuid, role text, member_count bigint, created_at timestamptz)
language plpgsql
security definer
set search_path = public, extensions
as $$
declare
  v_uid uuid := auth.uid();
begin
  if v_uid is null then raise exception 'not authenticated'; end if;
  return query
    select w.id, w.name, w.owner_id, m.role,
           (select count(*) from public.workspace_members x where x.workspace_id = w.id) as member_count,
           w.created_at
      from public.workspaces w
      join public.workspace_members m on m.workspace_id = w.id and m.user_id = v_uid
     order by w.created_at desc limit 50;
end;
$$;

create or replace function public.list_workspace_tasks(p_workspace_id uuid)
returns table (task_id text, title text, status text, engine text, artifacts jsonb, shared_by uuid, updated_at timestamptz)
language plpgsql
security definer
set search_path = public, extensions
as $$
declare
  v_uid uuid := auth.uid();
begin
  if v_uid is null or not public.is_workspace_member(p_workspace_id, v_uid) then raise exception 'member only'; end if;
  if not public.cloud_rate_hit('ws-tasks:' || v_uid::text, 120, interval '1 minute') then raise exception 'rate limited'; end if;
  return query
    select t.task_id, t.title, t.status, t.engine, t.artifacts, t.shared_by, t.updated_at
      from public.workspace_tasks t where t.workspace_id = p_workspace_id
     order by t.updated_at desc limit 100;
end;
$$;

create or replace function public.list_workspace_audit(p_workspace_id uuid)
returns table (actor_id uuid, action text, detail jsonb, created_at timestamptz)
language plpgsql
security definer
set search_path = public, extensions
as $$
declare
  v_uid uuid := auth.uid();
begin
  if v_uid is null or not public.is_workspace_member(p_workspace_id, v_uid) then raise exception 'member only'; end if;
  return query
    select a.actor_id, a.action, a.detail, a.created_at
      from public.workspace_audit a where a.workspace_id = p_workspace_id
     order by a.created_at desc limit 100;
end;
$$;

revoke all on function public.create_workspace(text, text, timestamptz) from public;
revoke all on function public.set_workspace_invite(uuid, text, timestamptz) from public;
revoke all on function public.join_workspace(text) from public;
revoke all on function public.set_workspace_member(uuid, uuid, text) from public;
revoke all on function public.remove_workspace_member(uuid, uuid) from public;
revoke all on function public.share_workspace_task(uuid, text, text, text, text, jsonb) from public;
revoke all on function public.list_my_workspaces() from public;
revoke all on function public.list_workspace_tasks(uuid) from public;
revoke all on function public.list_workspace_audit(uuid) from public;
grant execute on function public.create_workspace(text, text, timestamptz) to authenticated;
grant execute on function public.set_workspace_invite(uuid, text, timestamptz) to authenticated;
grant execute on function public.join_workspace(text) to authenticated;
grant execute on function public.set_workspace_member(uuid, uuid, text) to authenticated;
grant execute on function public.remove_workspace_member(uuid, uuid) to authenticated;
grant execute on function public.share_workspace_task(uuid, text, text, text, text, jsonb) to authenticated;
grant execute on function public.list_my_workspaces() to authenticated;
grant execute on function public.list_workspace_tasks(uuid) to authenticated;
grant execute on function public.list_workspace_audit(uuid) to authenticated;