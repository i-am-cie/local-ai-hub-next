-- =============================================================================
-- Local AI Hub — 模型目录表结构（Supabase / Postgres）
--
-- 本脚本可重复执行：建表与策略均使用 IF NOT EXISTS / DROP POLICY IF EXISTS。
-- 在 Supabase SQL Editor 或 psql 中直接运行即可。
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 1. 表：public.model_catalog
--    id          记录主键，默认 'latest'（当前发布目录）
--    version     目录版本号，必须 >= 1，用于新旧版本比对
--    updated_at  最近发布时间，默认 now()，更新时由 trigger 自动刷新
--    payload     完整目录 JSON（分类、模型条目、档位方案等）
--    enabled     是否对外可见；anon/authenticated 只能读到 enabled = true 的条目
--    created_at  首次入库时间
-- -----------------------------------------------------------------------------
create table if not exists public.model_catalog (
    id          text primary key default 'latest',
    version     integer not null check (version >= 1),
    updated_at  timestamptz not null default now(),
    payload     jsonb not null,
    enabled     boolean not null default true,
    created_at  timestamptz not null default now()
);

-- -----------------------------------------------------------------------------
-- 2. 开启 Row Level Security
-- -----------------------------------------------------------------------------
alter table public.model_catalog enable row level security;

-- -----------------------------------------------------------------------------
-- 3. 清理旧策略，保证脚本可重复执行
-- -----------------------------------------------------------------------------
drop policy if exists "anon: 只读已启用目录" on public.model_catalog;
drop policy if exists "authenticated: 只读已启用目录" on public.model_catalog;

-- -----------------------------------------------------------------------------
-- 4. anon / authenticated 只读策略：仅可见 enabled = true 的条目
--    显式回收表级写权限并只授予 SELECT；RLS 是第二层防线，而不是唯一防线
--    （Supabase 默认的 default privileges 可能给 anon/authenticated 留下写授权）。
-- -----------------------------------------------------------------------------
revoke all privileges on table public.model_catalog from anon, authenticated;
grant select on table public.model_catalog to anon, authenticated;
-- 部分新项目（尤其使用新版 API Keys 时）不会自动给 service_role 授权，
-- 发布脚本使用 service_role 做 UPSERT，必须显式授予表级全权。
grant all privileges on table public.model_catalog to service_role;

create policy "anon: 只读已启用目录"
    on public.model_catalog
    for select
    to anon
    using (enabled = true);

create policy "authenticated: 只读已启用目录"
    on public.model_catalog
    for select
    to authenticated
    using (enabled = true);

-- -----------------------------------------------------------------------------
-- 5. 权限说明（无需在 SQL 中执行）
--
--    * service_role 绕过 RLS，对本表拥有全权读写权限；
--      目录发布（UPSERT）必须使用 SUPABASE_SERVICE_ROLE_KEY，
--      严禁把 service_role 密钥下发到前端、客户端或匿名端。
--    * 上面的 REVOKE ALL + GRANT SELECT 已从表级权限上保证 anon / authenticated 只能读；
--      RLS 策略再保证只能读到 enabled = true 的条目。
--    * 若需要下线某个目录，由服务端将对应记录的 enabled 置为 false 即可，
--      匿名端随即不再读到该条目。
-- -----------------------------------------------------------------------------

-- -----------------------------------------------------------------------------
-- 6. 可选 trigger：UPDATE 时自动刷新 updated_at
-- -----------------------------------------------------------------------------
create or replace function public.set_model_catalog_updated_at()
returns trigger
language plpgsql
as $$
begin
    new.updated_at = now();
    return new;
end;
$$;

drop trigger if exists model_catalog_set_updated_at on public.model_catalog;

create trigger model_catalog_set_updated_at
    before update on public.model_catalog
    for each row
    execute function public.set_model_catalog_updated_at();

-- =============================================================================
-- 软件本体发布表：public.app_release
--
-- Local AI Hub 客户端通过 PostgREST 读取 id='latest'（channel）且 enabled=true
-- 的一行，得到最新软件版本信息；与 GitHub Releases 一起作为「软件更新」双源。
-- 字段：
--   id           渠道标识，默认 'latest'（客户端 online.app_update.channel）
--   version      最新版本号字符串（如 '0.12.0'），客户端按语义版本比较
--   notes        更新说明（Markdown/纯文本，客户端截断到 12000 字）
--   download_url 安装包 https 下载地址（仅允许 https；GitHub / *.supabase.co / 白名单主机）
--   sha256       安装包 SHA-256（64 位十六进制；留空表示未提供，客户端下载后校验状态为「未提供」）
--   size_bytes   安装包字节数（可选，用于界面显示下载大小）
--   asset_name   安装包文件名（可选，例如 LocalAIHub.exe 或 LocalAIHub-0.12.0.exe）
--   release_url  Release 页面地址（可选，https）
--   published_at 发布时间，默认 now()
--   enabled      是否对外可见；anon/authenticated 只能读到 enabled = true 的条目
-- 发布方式：scripts/publish_release.py（使用 service_role / sb_secret_ 密钥 UPSERT）
-- =============================================================================
create table if not exists public.app_release (
    id           text primary key default 'latest',
    version      text not null,
    notes        text not null default '',
    download_url text not null default '',
    sha256       text,
    size_bytes   bigint,
    asset_name   text,
    release_url  text,
    title        text,
    prerelease   boolean not null default false,
    published_at timestamptz not null default now(),
    enabled      boolean not null default true,
    created_at   timestamptz not null default now(),
    updated_at   timestamptz not null default now()
);

-- 兼容旧表：若之前手工建过缺列的 app_release，补齐可选列（幂等）。
alter table public.app_release add column if not exists notes text not null default '';
alter table public.app_release add column if not exists download_url text not null default '';
alter table public.app_release add column if not exists sha256 text;
alter table public.app_release add column if not exists size_bytes bigint;
alter table public.app_release add column if not exists asset_name text;
alter table public.app_release add column if not exists release_url text;
alter table public.app_release add column if not exists title text;
alter table public.app_release add column if not exists prerelease boolean not null default false;
alter table public.app_release add column if not exists published_at timestamptz not null default now();
alter table public.app_release add column if not exists enabled boolean not null default true;
alter table public.app_release add column if not exists created_at timestamptz not null default now();
alter table public.app_release add column if not exists updated_at timestamptz not null default now();

alter table public.app_release enable row level security;

drop policy if exists "anon: 只读已启用版本" on public.app_release;
drop policy if exists "authenticated: 只读已启用版本" on public.app_release;

-- 与 model_catalog 相同：显式回收写权限、只授予 SELECT；RLS 仅暴露 enabled=true 的记录；
-- 新版 Supabase 项目不会自动给 service_role 授权，发布脚本需要显式表级全权。
revoke all privileges on table public.app_release from anon, authenticated;
grant select on table public.app_release to anon, authenticated;
grant all privileges on table public.app_release to service_role;

create policy "anon: 只读已启用版本"
    on public.app_release
    for select
    to anon
    using (enabled = true);

create policy "authenticated: 只读已启用版本"
    on public.app_release
    for select
    to authenticated
    using (enabled = true);

create or replace function public.set_app_release_updated_at()
returns trigger
language plpgsql
as $$
begin
    new.updated_at = now();
    return new;
end;
$$;

drop trigger if exists app_release_set_updated_at on public.app_release;

create trigger app_release_set_updated_at
    before update on public.app_release
    for each row
    execute function public.set_app_release_updated_at();
