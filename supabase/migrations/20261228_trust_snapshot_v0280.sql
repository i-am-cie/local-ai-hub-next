-- =============================================================================
-- Local AI Hub — v0.28.0 硬件实测库扩展（Supabase / Postgres，幂等）
--
-- 在 20261228_model_benchmarks.sql 基础上只增加经用户明确同意的硬件模型字段：
--   gpu_key（规范显卡型号 slug，绝不含序列号/UUID/主机名/用户名/路径）、
--   gpu_label（仅探测到的显卡显示名）、quant（量化）、ram_gb / vram_gb 已有。
-- 表仍为只 INSERT（RLS + 列级 grant），不授予 SELECT/UPDATE/DELETE；
-- 读取只能通过聚合 RPC，且最小样本阈值强制 >= 3（可提高到 5），抑制小样本指纹化。
-- =============================================================================

alter table public.model_benchmarks
    add column if not exists quant text not null default 'unknown';
alter table public.model_benchmarks
    add column if not exists gpu_key text not null default 'unknown';
alter table public.model_benchmarks
    add column if not exists gpu_label text not null default 'unknown';

alter table public.model_benchmarks drop constraint if exists model_benchmarks_quant_check;
alter table public.model_benchmarks
    add constraint model_benchmarks_quant_check
    check (char_length(quant) between 1 and 48 and quant ~ '^[A-Za-z0-9_. +-]+$');

alter table public.model_benchmarks drop constraint if exists model_benchmarks_gpu_key_check;
alter table public.model_benchmarks
    add constraint model_benchmarks_gpu_key_check
    check (char_length(gpu_key) between 1 and 64 and gpu_key ~ '^[a-z0-9-]+$');

alter table public.model_benchmarks drop constraint if exists model_benchmarks_gpu_label_check;
alter table public.model_benchmarks
    add constraint model_benchmarks_gpu_label_check
    check (char_length(gpu_label) between 1 and 64 and gpu_label !~* '(serial|uuid|hostname|users[\\/]|[a-z]:[\\/]|/home/)');

create index if not exists idx_model_benchmarks_group
    on public.model_benchmarks (gpu_key, model_id, quant, created_at desc);

alter table public.model_benchmarks enable row level security;

-- 仅 INSERT 白名单列；查询必须走聚合 RPC。
revoke all on table public.model_benchmarks from anon, authenticated;
revoke all on table public.model_benchmarks from public;
grant insert (
    report_id, model_id, tier_id, quant, tokens_per_sec, ttft_s, time_512_s,
    vram_gb, ram_gb, gpu_key, gpu_label, cpu_only, os_name, app_version, created_at
) on table public.model_benchmarks to anon, authenticated;

drop policy if exists "model_benchmarks_insert_anon" on public.model_benchmarks;
create policy "model_benchmarks_insert_anon"
    on public.model_benchmarks
    for insert
    to anon, authenticated
    with check (
        char_length(gpu_key) between 1 and 64
        and char_length(gpu_label) between 1 and 64
        and char_length(quant) between 1 and 48
    );

-- 兼容旧调用：仍按 model_id 聚合，阈值提高到至少 3 条。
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

-- 新排行：按 (gpu_key, RAM 档, quant, model_id) 聚合，样本数门槛强制 >= 3，
-- 可提高到 5；返回均值与中位数，小样本组直接不返回（抑制指纹化）。
create or replace function public.model_benchmark_rankings(
    p_model_ids text[] default null,
    p_gpu_key text default null,
    p_min_samples integer default 3
)
returns table (
    model_id text,
    gpu_key text,
    gpu_label text,
    ram_gb numeric,
    ram_bucket text,
    quant text,
    samples bigint,
    avg_tokens_per_sec numeric,
    median_tokens_per_sec numeric,
    avg_ttft_s numeric,
    median_ttft_s numeric,
    avg_time_512_s numeric
)
language sql
stable
security definer
set search_path = public
as $$
    with filtered as (
        select
            b.model_id,
            b.gpu_key,
            b.gpu_label,
            round((floor(b.ram_gb / 8.0) * 8.0), 0) as ram_bucket_gb,
            b.quant,
            b.tokens_per_sec,
            b.ttft_s,
            b.time_512_s
        from public.model_benchmarks b
        where (p_model_ids is null or b.model_id = any(p_model_ids))
          and (p_gpu_key is null or p_gpu_key = '' or b.gpu_key = p_gpu_key)
          and b.gpu_key <> 'unknown'
    )
    select
        f.model_id,
        f.gpu_key,
        max(f.gpu_label)::text as gpu_label,
        f.ram_bucket_gb as ram_gb,
        (f.ram_bucket_gb::int::text || 'GB') as ram_bucket,
        f.quant,
        count(*)::bigint as samples,
        round(avg(f.tokens_per_sec), 2) as avg_tokens_per_sec,
        round(percentile_cont(0.5) within group (order by f.tokens_per_sec)::numeric, 2) as median_tokens_per_sec,
        round(avg(f.ttft_s), 3) as avg_ttft_s,
        round(percentile_cont(0.5) within group (order by f.ttft_s)::numeric, 3) as median_ttft_s,
        round(avg(f.time_512_s), 2) as avg_time_512_s
    from filtered f
    group by f.model_id, f.gpu_key, f.ram_bucket_gb, f.quant
    having count(*) >= greatest(3, least(5, coalesce(p_min_samples, 3)))
    order by avg_tokens_per_sec desc, f.model_id
    limit 200;
$$;

revoke all on function public.model_benchmark_stats(text[]) from public;
grant execute on function public.model_benchmark_stats(text[]) to anon, authenticated;
revoke all on function public.model_benchmark_rankings(text[], text, integer) from public;
grant execute on function public.model_benchmark_rankings(text[], text, integer) to anon, authenticated;