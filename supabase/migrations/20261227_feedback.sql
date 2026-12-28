-- =============================================================================
-- Local AI Hub — 反馈中心表结构（Supabase / Postgres，v0.24.0）
--
-- 本脚本幂等可重复执行：建表、策略、触发器与 Storage 桶均使用 IF NOT EXISTS /
-- DROP POLICY IF EXISTS / ON CONFLICT DO UPDATE。
--
-- 应用方式（需要项目 owner 权限）：
--   * 在 Supabase SQL Editor 中直接运行；或
--   * 通过 Supabase CLI 执行 `supabase db push`。
--
-- 凭据边界（重要）：
--   * 客户端只携带公开的 anon / publishable key；本脚本对应的表只给 anon /
--     authenticated 授予 INSERT 权限，不授予 SELECT / UPDATE / DELETE。
--   * service_role（或 sb_secret_…）密钥只留在服务端 / 发布机，严禁下发到前端、
--     客户端或匿名端；读取工单、更新状态、清理附件只能由 service_role / 后台完成。
--   * 附件桶 `feedback-attachments` 为私有桶，匿名端只能按 `FB-…` 工单号前缀
--     写入新对象，不能列举、读取、覆盖或删除已有对象。
--
-- 环境说明：
--   * `storage` schema 是 Supabase 托管存储的内置组件；在自建 Postgres（非 Supabase）
--     环境中若不存在 `storage` schema，桶与对象策略段落会报错，可按需跳过；两张
--     `public.feedback*` 表与 RPC 函数不依赖 storage。
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 1. 表：public.feedback（工单主表）
--    ticket             工单号，格式 FB-YYYYMMDD-XXXXXX
--    lookup_token_hash  客户端一次性查看令牌的 SHA-256（64 位 hex）；只存哈希，不存明文
--    type               bug / feature / performance / ux / other
--    title / description / repro_steps / expected / actual / contact
--    allow_contact      是否允许开发方联系
--    source             提交来源（desktop / cli / …）
--    app_version / os / arch / environment / log_excerpt
--    attachments        附件元信息 JSONB（不含 Base64 内容；内容见附件表与 Storage）
--    client_id          本机匿名标识，用于汇总同一台机器的重复反馈
--    status             pending / confirmed / in_progress / fixed / declined /
--                       duplicate / needs_info（后台由 service_role 推进）
--    priority / admin_note / fix_version
--    created_at / updated_at
-- -----------------------------------------------------------------------------
create table if not exists public.feedback (
    ticket              text primary key
        check (ticket ~ '^FB-[0-9]{8}-[A-F0-9]{6}$'),
    lookup_token_hash   text not null
        check (lookup_token_hash ~ '^[0-9a-f]{64}$'),
    type                text not null
        check (type in ('bug', 'feature', 'performance', 'ux', 'other')),
    title               text not null
        check (char_length(title) between 1 and 80),
    description         text not null
        check (char_length(description) between 1 and 4000),
    repro_steps         text not null default '',
    expected            text not null default '',
    actual              text not null default '',
    contact             text not null default '',
    allow_contact       boolean not null default false,
    source              text not null default 'desktop',
    app_version         text not null default '',
    os                  text not null default '',
    arch                text not null default '',
    environment         jsonb not null default '{}'::jsonb,
    log_excerpt         text not null default ''
        check (char_length(log_excerpt) <= 40000),
    attachments         jsonb not null default '[]'::jsonb,
    client_id           text not null default '',
    status              text not null default 'pending'
        check (status in ('pending', 'confirmed', 'in_progress', 'fixed', 'declined',
                          'duplicate', 'needs_info')),
    priority            text not null default '',
    admin_note          text not null default '',
    fix_version         text not null default '',
    created_at         timestamptz not null default now(),
    updated_at         timestamptz not null default now()
);

create index if not exists idx_feedback_created_at on public.feedback (created_at desc);
create index if not exists idx_feedback_status on public.feedback (status);

-- -----------------------------------------------------------------------------
-- 2. 表：public.feedback_attachments（附件元信息，与 Storage 对象一一对应）
--    ticket     外键 → public.feedback(ticket)，工单删除时级联清理
--    idx        同一工单内的附件序号（0..2）
--    name       原始文件名（已做路径分隔符清洗）
--    size_bytes 0 .. 10485760（10MB）
--    mime       白名单 MIME 类型
--    sha256     附件内容 SHA-256（64 位 hex）
--    storage_path 桶内对象路径，唯一
--    kind       image / log / json / archive / video / file
-- -----------------------------------------------------------------------------
create table if not exists public.feedback_attachments (
    id           uuid primary key default gen_random_uuid(),
    ticket       text not null
        references public.feedback (ticket) on delete cascade,
    idx          integer not null check (idx between 0 and 2),
    name         text not null,
    size_bytes   bigint not null check (size_bytes >= 0 and size_bytes <= 10485760),
    mime         text not null
        check (mime in ('image/png', 'image/jpeg', 'image/webp', 'image/gif',
                        'text/plain', 'application/json', 'application/zip', 'video/mp4')),
    sha256       text not null check (sha256 ~ '^[0-9a-f]{64}$'),
    storage_path text not null unique,
    kind         text not null default 'file',
    created_at   timestamptz not null default now(),
    unique (ticket, idx)
);

create index if not exists idx_feedback_attachments_ticket on public.feedback_attachments (ticket);

-- -----------------------------------------------------------------------------
-- 3. Row Level Security：anon / authenticated 只允许 INSERT，不允许读 / 改 / 删
--    （RLS 是第二层防线；表级 GRANT 是第一层）
-- -----------------------------------------------------------------------------
alter table public.feedback enable row level security;
alter table public.feedback_attachments enable row level security;

revoke all privileges on table public.feedback, public.feedback_attachments from anon, authenticated;
grant insert on table public.feedback, public.feedback_attachments to anon, authenticated;
grant all privileges on table public.feedback, public.feedback_attachments to service_role;

drop policy if exists "anon: 提交反馈工单" on public.feedback;
drop policy if exists "authenticated: 提交反馈工单" on public.feedback;
drop policy if exists "anon: 上传反馈附件" on public.feedback_attachments;
drop policy if exists "authenticated: 上传反馈附件" on public.feedback_attachments;

create policy "anon: 提交反馈工单"
    on public.feedback
    for insert
    to anon
    with check (status = 'pending' and char_length(lookup_token_hash) = 64);

create policy "authenticated: 提交反馈工单"
    on public.feedback
    for insert
    to authenticated
    with check (status = 'pending' and char_length(lookup_token_hash) = 64);

create policy "anon: 上传反馈附件"
    on public.feedback_attachments
    for insert
    to anon
    with check (true);

create policy "authenticated: 上传反馈附件"
    on public.feedback_attachments
    for insert
    to authenticated
    with check (true);

-- -----------------------------------------------------------------------------
-- 4. updated_at 触发器
-- -----------------------------------------------------------------------------
create or replace function public.set_feedback_updated_at()
returns trigger
language plpgsql
as $$
begin
    new.updated_at = now();
    return new;
end;
$$;

drop trigger if exists feedback_set_updated_at on public.feedback;

create trigger feedback_set_updated_at
    before update on public.feedback
    for each row
    execute function public.set_feedback_updated_at();

-- -----------------------------------------------------------------------------
-- 5. RPC：public.feedback_status
--    仅当工单 ticket 与客户端令牌哈希同时匹配时才返回一行；只暴露状态、修复版本、
--    管理员说明与时间戳，不返回描述、日志、联系信息或附件路径。
-- -----------------------------------------------------------------------------
create or replace function public.feedback_status(p_ticket text, p_token_hash text)
returns table (
    ticket       text,
    status       text,
    fix_version  text,
    admin_note   text,
    created_at   timestamptz,
    updated_at   timestamptz
)
language plpgsql
security definer
stable
set search_path = public, pg_temp
as $$
begin
    return query
    select f.ticket, f.status, f.fix_version, f.admin_note, f.created_at, f.updated_at
    from public.feedback f
    where f.ticket = p_ticket
      and f.lookup_token_hash = p_token_hash;
end;
$$;

revoke all on function public.feedback_status(text, text) from public;
grant execute on function public.feedback_status(text, text) to anon, authenticated;

-- -----------------------------------------------------------------------------
-- 6. Storage 私有桶：feedback-attachments
--    匿名端只能按 `FB-…/` 前缀写入新对象；不建 SELECT / UPDATE / DELETE 策略。
--    若当前环境没有 `storage` schema（自建 Postgres），请跳过本段。
-- -----------------------------------------------------------------------------
insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values (
    'feedback-attachments',
    'feedback-attachments',
    false,
    10485760,
    array[
        'image/png', 'image/jpeg', 'image/webp', 'image/gif',
        'text/plain', 'application/json', 'application/zip', 'video/mp4'
    ]
)
on conflict (id) do update set
    public = excluded.public,
    file_size_limit = excluded.file_size_limit,
    allowed_mime_types = excluded.allowed_mime_types;

drop policy if exists "anon: 写入反馈附件对象" on storage.objects;
drop policy if exists "authenticated: 写入反馈附件对象" on storage.objects;

create policy "anon: 写入反馈附件对象"
    on storage.objects
    for insert
    to anon
    with check (
        bucket_id = 'feedback-attachments'
        and (storage.foldername(name))[1] like 'FB-%'
    );

create policy "authenticated: 写入反馈附件对象"
    on storage.objects
    for insert
    to authenticated
    with check (
        bucket_id = 'feedback-attachments'
        and (storage.foldername(name))[1] like 'FB-%'
    );
