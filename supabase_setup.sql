-- Search2RAG database setup
-- Run this in the Supabase SQL editor.
-- This script is additive. It does not drop tables or delete existing rows.

create extension if not exists vector;

create table if not exists public.document_chunks (
    id bigserial primary key,
    run_id uuid not null,
    title text not null,
    source_url text not null,
    markdown_path text,
    chunk_index integer not null,
    content text not null,
    embedding vector(768) not null,
    created_at timestamptz not null default now()
);

create index if not exists document_chunks_run_id_idx
    on public.document_chunks (run_id);

create index if not exists document_chunks_embedding_idx
    on public.document_chunks
    using hnsw (embedding vector_cosine_ops);

create table if not exists public.search_attempts (
    id bigserial primary key,
    created_at timestamptz not null default now()
);

create index if not exists search_attempts_created_at_idx
    on public.search_attempts (created_at desc);

alter table public.document_chunks enable row level security;
alter table public.search_attempts enable row level security;

revoke all on table public.document_chunks from anon, authenticated;
revoke all on table public.search_attempts from anon, authenticated;

insert into storage.buckets (id, name, public)
values ('markdown', 'markdown', false)
on conflict (id) do update
set public = false;

create or replace function public.match_documents(
    query_embedding vector(768),
    match_count integer,
    p_run_id uuid
)
returns table (
    id bigint,
    title text,
    source_url text,
    content text,
    similarity double precision
)
language sql
stable
security definer
set search_path = public
as $$
    select
        document_chunks.id,
        document_chunks.title,
        document_chunks.source_url,
        document_chunks.content,
        1 - (document_chunks.embedding <=> query_embedding) as similarity
    from public.document_chunks
    where document_chunks.run_id = p_run_id
    order by document_chunks.embedding <=> query_embedding
    limit greatest(match_count, 1);
$$;

create or replace function public.reserve_search()
returns boolean
language plpgsql
security definer
set search_path = public
as $$
declare
    recent_count integer;
    total_count integer;
begin
    perform pg_advisory_xact_lock(872364);

    select count(*)
    into recent_count
    from public.search_attempts
    where created_at > now() - interval '60 seconds';

    select count(*)
    into total_count
    from public.search_attempts;

    if recent_count >= 5 or total_count >= 2500 then
        return false;
    end if;

    insert into public.search_attempts default values;
    return true;
end;
$$;

revoke all on function public.match_documents(vector, integer, uuid) from public, anon, authenticated;
revoke all on function public.reserve_search() from public, anon, authenticated;
grant execute on function public.match_documents(vector, integer, uuid) to service_role;
grant execute on function public.reserve_search() to service_role;
grant usage on schema public to service_role;
grant select, insert on table public.document_chunks to service_role;
grant select, insert on table public.search_attempts to service_role;
grant usage, select on sequence public.document_chunks_id_seq to service_role;
grant usage, select on sequence public.search_attempts_id_seq to service_role;
