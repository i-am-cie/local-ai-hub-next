-- =============================================================================
-- Local AI Hub — 引导模型实测匿名数据集（Supabase / Postgres，v0.26.0）
--
-- 用途：
--   * 客户端在引导末尾实测本机模型后，经用户明确同意，可匿名上传以下字段：
--     report_id / model_id / tier_id / tokens_per_sec / ttft_s / time_512_s /
--     vram_gb / ram_gb / cpu_only / os_name / app_version / created_at
--   * 不含用户名、主机名、路径、提示词、生成内容、GPU/CPU 型号、IP 或账号标识。
--   * 客户端只拿到公开的 anon / publishable key：表只授予 INSERT，不授予 SELECT /
--     UPDATE / DELETE；其他客户端只能通过聚合 RPC 读取「样本数 ≥ 3」的均值。
--
-- 幂等：可重复在 Supabase SQL Editor 中执行，或通过 `supabase db push` 应用。
-- =============================================================================

create table if not exists public.model_benchmarks (
    report_id         text primary key
        check (report_id ~ '^[0-9a-f]{32}$'),
    model_id          text not null
        check (char_length(model_id) between 1 and 120),
    tier_id           text not null default ''
        check (tier_id in ('', 'easy', 'balanced', 'hard', 'extreme')),
    tokens_per_sec    numeric(10, 2) not null
        check (tokens_per_sec > 0 and tokens_per_sec <= 10000),
    ttft_s            numeric(10, 3) not null default 0
        check (ttft_s >= 0 and ttft_s <= 600),
    time_512_s        numeric(10, 2) not null default 0
        check (time_512_s >= 0 and time_512_s <= 3600),
    vram_gb           numeric(6, 1) not null default 0
        check (vram_gb >= 0 and vram_gb <= 1024),
    ram_gb            numeric(6, 1) not null default 0
        check (ram_gb >= 0 and ram_gb <= 4096),
    cpu_only          boolean not null default false,
    os_name           text not null default 'unknown'
        check (char_length(os_name) between 1 and 24),
    app_version       text not null default ''
        check (char_length(app_version) <= 32),
    created_at        timestamptz not null default now()
);

create index if not exists idx_model_benchmarks_model_created
    on public.model_benchmarks (model_id, created_at desc);

alter table public.model_benchmarks enable row level security;

-- 完全收回匿名/登录角色的表权限，只允许 INSERT 指定列（防读取、防篡改、防删除）。
revoke all on table public.model_benchmarks from anon, authenticated;
grant insert (
    report_id, model_id, tier_id, tokens_per_sec, ttft_s, time_512_s,
    vram_gb, ram_gb, cpu_only, os_name, app_version, created_at
) on table public.model_benchmarks to anon, authenticated;

drop policy if exists "model_benchmarks_insert_anon" on public.model_benchmarks;
create policy "model_benchmarks_insert_anon"
    on public.model_benchmarks
    for insert
    to anon, authenticated
    with check (true);

-- 聚合读取：只暴露每个模型的样本数、均值，且样本数不足 3 条不返回，避免指纹化。
create or replace function public.model_benchmark_stats(p_model_ids text[] default null)
returns table (
    model_id text,
    samples bigint,
    avg_tokens_per_sec numeric,
    avg_ttft_s numeric
)
language sql
stable
security definer
set search_path = public
as $$
    select
        b.model_id,
        count(*)::bigint as samples,
        round(avg(b.tokens_per_sec), 2) as avg_tokens_per_sec,
        round(avg(b.ttft_s), 3) as avg_ttft_s
    from public.model_benchmarks b
    where p_model_ids is null or b.model_id = any(p_model_ids)
    group by b.model_id
    having count(*) >= 3
    order by samples desc, b.model_id
    limit 100;
$$;

revoke all on function public.model_benchmark_stats(text[]) from public;
grant execute on function public.model_benchmark_stats(text[]) to anon, authenticated;