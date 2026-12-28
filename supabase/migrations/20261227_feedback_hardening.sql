-- =============================================================================
-- Local AI Hub — 反馈中心安全加固迁移（v0.25.0）
--
-- 幂等可重复执行；在已应用 supabase/migrations/20261227_feedback.sql 的 Supabase
-- 项目上追加执行（SQL Editor 或 `supabase db push`）。
--
-- 加固内容：
--   1. 工单号格式放宽为 FB-YYYYMMDD-<6..12 位大写 hex>（兼容旧的 6 位 hex 工单，
--      新客户端生成 8 位 hex，提升工单号熵）。
--   2. public.feedback 改为「列级 INSERT 授权」：anon/authenticated 不能再写
--      status / priority / admin_note / fix_version / created_at / updated_at / id 等
--      管理列（这些列只能取默认值）。
--   3. INSERT 策略收紧：管理列默认空值、文本长度上限、type/source 枚举、
--      attachments 数组 ≤ 3、environment 仅白名单键且大小受限、client_id 格式。
--   4. public.feedback_attachments 改为列级 INSERT 授权，策略校验：父工单存在且
--      为近期新建（24 小时内）、storage_path 必须归属该 ticket 且与
--      sha256/idx/文件名格式一致、name 长度与字符约束。
--   5. Storage 对象策略收窄为严格正则：
--        FB-YYYYMMDD-<6..12 hex hex>/<sha256 64 hex>-<00..02>-<安全文件名 1..80>
--      且对应工单存在且为近期新建。
--   6. 数据库端按 client_id 限流触发器（10 分钟 ≤ 3 条、24 小时 ≤ 20 条，
--      pg_advisory_xact_lock 串行化同一 client_id 的并发写入）。
--   7. 维护清理函数（仅 service_role 可执行）：按保留天数清理旧工单（附件元数据
--      级联删除，Storage 对象由维护者按 storage_path 列表清理）。
--
-- 辅助函数放在不对外暴露（不在 PostgREST exposed schemas 中）的
-- `feedback_private` schema，避免被当作 RPC 直接调用造成工单号探测。
-- =============================================================================

begin;

-- -----------------------------------------------------------------------------
-- 0. 私有辅助 schema（不暴露给 PostgREST；anon/authenticated 只拿必要 EXECUTE）
-- -----------------------------------------------------------------------------
create schema if not exists feedback_private;
revoke all on schema feedback_private from public;
grant usage on schema feedback_private to anon, authenticated, service_role;

-- -----------------------------------------------------------------------------
-- 1. 工单号格式：旧的 6 位 hex 仍有效，新客户端使用 8 位 hex
-- -----------------------------------------------------------------------------
do $$
declare
    con record;
begin
    for con in
        select conname
        from pg_constraint
        where conrelid = 'public.feedback'::regclass
          and contype = 'c'
          and pg_get_constraintdef(oid) like '%FB-[0-9]%'
    loop
        execute format('alter table public.feedback drop constraint %I', con.conname);
    end loop;
end
$$;

alter table public.feedback
    add constraint feedback_ticket_format
    check (ticket ~ '^FB-[0-9]{8}-[A-F0-9]{6,12}$');

-- -----------------------------------------------------------------------------
-- 2. 列级 INSERT 授权（回收表级 INSERT，管理列不可写）
-- -----------------------------------------------------------------------------
revoke insert on table public.feedback from anon, authenticated;
grant insert (
    ticket, lookup_token_hash, type, title, description, repro_steps, expected,
    actual, contact, allow_contact, source, app_version, os, arch, environment,
    log_excerpt, attachments, client_id
) on table public.feedback to anon, authenticated;

revoke insert on table public.feedback_attachments from anon, authenticated;
grant insert (
    ticket, idx, name, size_bytes, mime, sha256, storage_path, kind
) on table public.feedback_attachments to anon, authenticated;

-- 保持 service_role 的完整权限（旧迁移已授予；再次确保）
grant all privileges on table public.feedback, public.feedback_attachments to service_role;

-- -----------------------------------------------------------------------------
-- 3. INSERT 策略：字段约束（管理列默认值 + 长度 + 枚举 + 数组/对象大小）
-- -----------------------------------------------------------------------------
drop policy if exists "anon: 提交反馈工单" on public.feedback;
drop policy if exists "authenticated: 提交反馈工单" on public.feedback;

create policy "anon: 提交反馈工单"
    on public.feedback
    for insert
    to anon
    with check (
        status = 'pending'
        and priority = ''
        and admin_note = ''
        and fix_version = ''
        and ticket ~ '^FB-[0-9]{8}-[A-F0-9]{6,12}$'
        and lookup_token_hash ~ '^[0-9a-f]{64}$'
        and type in ('bug', 'feature', 'performance', 'ux', 'other')
        and char_length(title) between 1 and 80
        and char_length(description) between 1 and 4000
        and char_length(repro_steps) <= 2000
        and char_length(expected) <= 1000
        and char_length(actual) <= 1000
        and char_length(contact) <= 120
        and source in ('desktop', 'cli', 'web', 'api', 'other')
        and char_length(app_version) <= 32
        and char_length(os) <= 80
        and char_length(arch) <= 32
        and char_length(log_excerpt) <= 40000
        and client_id ~ '^[A-Za-z0-9._-]{8,64}$'
        and jsonb_typeof(environment) = 'object'
        and octet_length(environment::text) <= 4096
        and (
            environment - array[
                'app_version', 'os', 'os_version', 'arch', 'gpu', 'vram_gb',
                'ram_gb', 'cpu', 'python', 'mode', 'locale'
            ]
        ) = '{}'::jsonb
        and jsonb_typeof(attachments) = 'array'
        and jsonb_array_length(attachments) <= 3
        and octet_length(attachments::text) <= 16384
    );

create policy "authenticated: 提交反馈工单"
    on public.feedback
    for insert
    to authenticated
    with check (
        status = 'pending'
        and priority = ''
        and admin_note = ''
        and fix_version = ''
        and ticket ~ '^FB-[0-9]{8}-[A-F0-9]{6,12}$'
        and lookup_token_hash ~ '^[0-9a-f]{64}$'
        and type in ('bug', 'feature', 'performance', 'ux', 'other')
        and char_length(title) between 1 and 80
        and char_length(description) between 1 and 4000
        and char_length(repro_steps) <= 2000
        and char_length(expected) <= 1000
        and char_length(actual) <= 1000
        and char_length(contact) <= 120
        and source in ('desktop', 'cli', 'web', 'api', 'other')
        and char_length(app_version) <= 32
        and char_length(os) <= 80
        and char_length(arch) <= 32
        and char_length(log_excerpt) <= 40000
        and client_id ~ '^[A-Za-z0-9._-]{8,64}$'
        and jsonb_typeof(environment) = 'object'
        and octet_length(environment::text) <= 4096
        and (
            environment - array[
                'app_version', 'os', 'os_version', 'arch', 'gpu', 'vram_gb',
                'ram_gb', 'cpu', 'python', 'mode', 'locale'
            ]
        ) = '{}'::jsonb
        and jsonb_typeof(attachments) = 'array'
        and jsonb_array_length(attachments) <= 3
        and octet_length(attachments::text) <= 16384
    );

-- -----------------------------------------------------------------------------
-- 4. 父工单近期有效性辅助函数（SECURITY DEFINER，位于私有 schema）
-- -----------------------------------------------------------------------------
create or replace function feedback_private.ticket_accepts_attachments(p_ticket text)
returns boolean
language sql
stable
security definer
set search_path = public, pg_temp
as $$
    select exists (
        select 1
        from public.feedback f
        where f.ticket = p_ticket
          and f.created_at > now() - interval '24 hours'
    );
$$;

revoke all on function feedback_private.ticket_accepts_attachments(text) from public;
grant execute on function feedback_private.ticket_accepts_attachments(text) to anon, authenticated, service_role;

-- -----------------------------------------------------------------------------
-- 5. feedback_attachments INSERT 策略：ticket / storage_path 归属校验
-- -----------------------------------------------------------------------------
drop policy if exists "anon: 上传反馈附件" on public.feedback_attachments;
drop policy if exists "authenticated: 上传反馈附件" on public.feedback_attachments;

create policy "anon: 上传反馈附件"
    on public.feedback_attachments
    for insert
    to anon
    with check (
        feedback_private.ticket_accepts_attachments(ticket)
        and char_length(name) between 1 and 120
        and name !~ '[/\\]'
        and kind in ('image', 'log', 'json', 'archive', 'video', 'file')
        and storage_path ~ (
            '^' || ticket || '/' || sha256 || '-' || lpad(idx::text, 2, '0') || '-[A-Za-z0-9._-]{1,80}$'
        )
    );

create policy "authenticated: 上传反馈附件"
    on public.feedback_attachments
    for insert
    to authenticated
    with check (
        feedback_private.ticket_accepts_attachments(ticket)
        and char_length(name) between 1 and 120
        and name !~ '[/\\]'
        and kind in ('image', 'log', 'json', 'archive', 'video', 'file')
        and storage_path ~ (
            '^' || ticket || '/' || sha256 || '-' || lpad(idx::text, 2, '0') || '-[A-Za-z0-9._-]{1,80}$'
        )
    );

-- -----------------------------------------------------------------------------
-- 6. 数据库端按 client_id 限流（10 分钟 ≤ 3 条；24 小时 ≤ 20 条）
-- -----------------------------------------------------------------------------
create or replace function feedback_private.enforce_feedback_rate_limit()
returns trigger
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
    recent_count integer;
    daily_count integer;
begin
    if new.client_id is null or new.client_id = '' then
        return new;
    end if;

    -- 串行化同一 client_id 的并发写入，避免并发抢占绕过计数。
    perform pg_advisory_xact_lock(hashtext('feedback_rl:' || new.client_id));

    select count(*) into recent_count
      from public.feedback
     where client_id = new.client_id
       and created_at > now() - interval '10 minutes';
    if recent_count >= 3 then
        raise exception 'feedback rate limit exceeded (client_id, 10 minutes)'
            using errcode = 'P0001';
    end if;

    select count(*) into daily_count
      from public.feedback
     where client_id = new.client_id
       and created_at > now() - interval '24 hours';
    if daily_count >= 20 then
        raise exception 'feedback rate limit exceeded (client_id, 24 hours)'
            using errcode = 'P0001';
    end if;

    return new;
end;
$$;

revoke all on function feedback_private.enforce_feedback_rate_limit() from public;

drop trigger if exists feedback_enforce_rate_limit on public.feedback;
create trigger feedback_enforce_rate_limit
    before insert on public.feedback
    for each row
    execute function feedback_private.enforce_feedback_rate_limit();

-- -----------------------------------------------------------------------------
-- 7. Storage 对象路径正则收窄（ticket + 附件名格式 + 近期工单存在）
-- -----------------------------------------------------------------------------
drop policy if exists "anon: 写入反馈附件对象" on storage.objects;
drop policy if exists "authenticated: 写入反馈附件对象" on storage.objects;

create policy "anon: 写入反馈附件对象"
    on storage.objects
    for insert
    to anon
    with check (
        bucket_id = 'feedback-attachments'
        and name ~ '^FB-[0-9]{8}-[A-F0-9]{6,12}/[0-9a-f]{64}-0[0-2]-[A-Za-z0-9._-]{1,80}$'
        and feedback_private.ticket_accepts_attachments(split_part(name, '/', 1))
    );

create policy "authenticated: 写入反馈附件对象"
    on storage.objects
    for insert
    to authenticated
    with check (
        bucket_id = 'feedback-attachments'
        and name ~ '^FB-[0-9]{8}-[A-F0-9]{6,12}/[0-9a-f]{64}-0[0-2]-[A-Za-z0-9._-]{1,80}$'
        and feedback_private.ticket_accepts_attachments(split_part(name, '/', 1))
    );

-- -----------------------------------------------------------------------------
-- 8. 维护清理函数（仅 service_role；不在 anon 暴露）
--    删除超过 keep_days 天的工单（feedback_attachments 级联删除）；
--    返回被删除工单对应的 storage_path 列表，供维护者清理 Storage 对象。
-- -----------------------------------------------------------------------------
create or replace function feedback_private.prune_old_feedback(keep_days integer default 180)
returns table (deleted_tickets integer, storage_paths text[])
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
    keep interval;
    removed_paths text[];
    removed_count integer;
begin
    if keep_days is null or keep_days < 30 then
        raise exception 'keep_days must be >= 30';
    end if;
    keep := make_interval(days => keep_days);

    select coalesce(array_agg(a.storage_path), array[]::text[])
      into removed_paths
      from public.feedback_attachments a
      join public.feedback f on f.ticket = a.ticket
     where f.created_at < now() - keep;

    delete from public.feedback f
     where f.created_at < now() - keep;
    get diagnostics removed_count = row_count;

    deleted_tickets := removed_count;
    storage_paths := removed_paths;
    return next;
end;
$$;

revoke all on function feedback_private.prune_old_feedback(integer) from public;
grant execute on function feedback_private.prune_old_feedback(integer) to service_role;

commit;

-- =============================================================================
-- 迁移后自检（只读，可在同一 SQL Editor 中执行，预期：
--   bucket=1, policies=6, anon_insert_columns=18, private_functions=3
--   anon 无法写 status/priority/admin_note 等管理列（列级授权已回收）
-- =============================================================================
-- select
--   (select count(*) from storage.buckets where id = 'feedback-attachments') as bucket,
--   (select count(*) from pg_policies where schemaname in ('public', 'storage')
--      and tablename in ('feedback', 'feedback_attachments', 'objects')) as policies,
--   (select count(*) from information_schema.column_privileges
--      where table_schema = 'public' and table_name = 'feedback'
--        and grantee = 'anon' and privilege_type = 'INSERT') as anon_insert_columns,
--   (select count(*) from pg_proc p join pg_namespace n on n.oid = p.pronamespace
--      where n.nspname = 'feedback_private') as private_functions;
--
-- 清理超期工单（仅 service_role / SQL Editor）：
-- select * from feedback_private.prune_old_feedback(180);
-- delete from storage.objects where bucket_id = 'feedback-attachments'
--   and name = any (array[...返回的 storage_paths...]);