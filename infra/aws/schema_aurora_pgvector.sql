-- Amazon Aurora PostgreSQL Serverless v2 + pgvector Schema
-- Company AI Agentic OS: Comet Lab Dual-Horizon Memory + Memorable 4-Layer Procedural Graph

create extension if not exists vector;
create extension if not exists pg_trgm;

-- 0. ROLE ACCOUNTS & CREDENTIAL STORE (Fail-Closed RBAC)
create table if not exists auth_users (
    user_id                 text primary key,
    email                   text unique not null,
    password_hash           text not null,
    salt                    text not null,
    role                    text not null,
    team_space              text not null,
    team_space_label        text not null,
    entra_role              text not null,
    waypoint_role           text not null,
    groups_json             jsonb not null,
    can_approve_stages_json jsonb not null,
    primary_interface       text not null,
    is_active               boolean not null default true,
    created_at              timestamptz not null default now()
);

create table if not exists chat_sessions (
    session_id    text primary key,
    user_id       text not null references auth_users(user_id),
    title         text not null,
    pinned        boolean not null default false,
    messages_json jsonb not null default '[]'::jsonb,
    created_at    timestamptz not null default now(),
    updated_at    timestamptz not null default now()
);

-- 1. COMET LAB DURABLE FACTS (SOPs, Released Specs, Compliance, Scoped Pricing)
create table if not exists durable_facts (
    fact_id        text primary key,
    fact_type      text not null check (fact_type in ('requirement', 'document_passage', 'sop', 'vendor_pricing')),
    title          text not null,
    content        text not null,
    status         text not null check (status in ('Released', 'Draft', 'Superseded')),
    revision       text not null,
    access_group   text not null,
    source_cite    text not null,
    embedding      vector(128),
    fts_tsv        tsvector generated always as (to_tsvector('english', title || ' ' || content)) stored,
    updated_at     timestamptz not null default now()
);

create index if not exists idx_durable_facts_fts on durable_facts using gin (fts_tsv);
create index if not exists idx_durable_facts_vec on durable_facts using hnsw (embedding vector_cosine_ops);
create index if not exists idx_durable_facts_scope on durable_facts (status, access_group);

-- Fail-closed Row-Level Security enforced from Entra ID session claim `app.allowed_groups`
alter table durable_facts enable row level security;
drop policy if exists durable_facts_rbac_select on durable_facts;
create policy durable_facts_rbac_select on durable_facts
    for select
    using (
        status = 'Released'
        and access_group = any (string_to_array(coalesce(current_setting('app.allowed_groups', true), 'general'), ','))
    );

-- 2. COMET LAB LIVE CONTEXT (WayPoint Milestones, Change Requests, SharePoint/CAD Webhooks)
create table if not exists waypoint_requirements (
    req_id                    text primary key,
    title                     text not null,
    subsystem                 text not null,
    baseline_mass_g           numeric(10, 2) not null,
    max_mass_g                numeric(10, 2) not null,
    min_thermal_margin_c      numeric(6, 2) not null,
    current_thermal_margin_c  numeric(6, 2) not null,
    status                    text not null,
    revision                  text not null,
    access_group              text not null default 'general',
    updated_at                timestamptz not null default now()
);

create table if not exists waypoint_change_requests (
    cr_id           text primary key,
    title           text not null,
    req_id          text not null references waypoint_requirements(req_id),
    artifact        text not null,
    status          text not null check (status in ('Pre-Staged', 'Pending', 'Committed', 'Rejected')),
    staged_by       text not null,
    inspected_by    text,
    inspected_at    timestamptz,
    approved_by     text,
    committed_at    timestamptz,
    diff_json       jsonb not null,
    physics_checks  jsonb not null,
    access_group    text not null default 'general',
    created_at      timestamptz not null default now()
);

create table if not exists live_context_events (
    event_id        text primary key,
    source          text not null,
    event_type      text not null,
    artifact        text not null,
    payload_json    jsonb not null,
    status          text not null,
    created_at      timestamptz not null default now()
);

-- SpaceX-style numeric engineering parameter tracker across CAD, WayPoint, and ICDs
create table if not exists tracked_parameters (
    param_id        text primary key,
    name            text not null,
    subsystem       text not null,
    baseline_value  double precision not null,
    current_value   double precision not null,
    limit_value     double precision not null,
    unit            text not null,
    source_ref      text not null,
    status          text not null,
    access_group    text not null default 'general',
    updated_at      timestamptz not null default now()
);

alter table tracked_parameters enable row level security;
drop policy if exists tracked_parameters_rbac_select on tracked_parameters;
create policy tracked_parameters_rbac_select on tracked_parameters
    for select
    using (
        access_group = any (string_to_array(coalesce(current_setting('app.allowed_groups', true), 'general'), ','))
    );

-- 3. MEMORABLE 4-LAYER PROCEDURAL MEMORY (Scrubbed Cross-Agent Store)
create table if not exists procedural_traces (
    trace_id            text primary key,
    role_space          text not null,
    intent              text not null,
    preconditions_json  jsonb not null,
    scrubbed_steps_json jsonb not null,
    postconditions_json jsonb not null,
    schema_hash         text not null,
    result_ok           boolean not null,
    zero_llm_replay     boolean not null default false,
    tokens_used         integer not null default 0,
    tool_calls          integer not null default 0,
    latency_ms          double precision not null default 0.0,
    created_at          timestamptz not null default now()
);

create table if not exists procedure_nodes (
    proc_id             text primary key,
    title               text not null,
    intent_pattern      text not null,
    keywords_json       jsonb not null,
    preconditions_json  jsonb not null,
    steps_json          jsonb not null,
    postconditions_json jsonb not null,
    schema_hash         text not null,
    owner_role          text not null,
    access_group        text not null default 'general',
    embedding           vector(256) not null,
    hit_count           integer not null default 0,
    success_count       integer not null default 0,
    pruned_hub          boolean not null default false,
    created_at          timestamptz not null default now()
);

create index if not exists idx_proc_nodes_vec on procedure_nodes using hnsw (embedding vector_cosine_ops);

create table if not exists procedure_edges (
    from_proc     text not null references procedure_nodes(proc_id) on delete cascade,
    to_proc       text not null references procedure_nodes(proc_id) on delete cascade,
    condition_key text not null,
    weight        double precision not null default 1.0,
    pruned        boolean not null default false,
    primary key (from_proc, to_proc, condition_key)
);

-- 4. IMMUTABLE AUDIT LEDGER & BENCHMARK TELEMETRY
create table if not exists audit_ledger (
    seq         bigserial primary key,
    created_at  timestamptz not null default now(),
    actor_id    text not null,
    team_space  text not null,
    action      text not null,
    resource    text not null,
    decision    text not null check (decision in ('ALLOW', 'DENY')),
    detail      text not null,
    prev_hash   text not null,
    entry_hash  text not null
);

create table if not exists benchmark_runs (
    run_id               text primary key,
    created_at           timestamptz not null default now(),
    cold_tokens          integer not null,
    warm_tokens          integer not null,
    token_savings_pct    numeric(5, 2) not null,
    cold_tool_calls      integer not null,
    warm_tool_calls      integer not null,
    tool_savings_pct     numeric(5, 2) not null,
    zero_llm_replay_pct  numeric(5, 2) not null,
    plan_accuracy_pct    numeric(5, 2) not null,
    rbac_exposure_count  integer not null,
    audit_coverage_pct   numeric(5, 2) not null,
    details_json         jsonb not null
);

-- 5. ACCOUNT-LINKED TOOLS, WORKFLOW AUTOMATIONS, & WEBHOOK IDEMPOTENCY
create table if not exists tool_connections (
    user_id       text not null,
    tool_id       text not null,
    connected     boolean not null default true,
    account_email text not null,
    entra_role    text not null,
    scopes_json   jsonb not null,
    connected_at  timestamptz,
    primary key (user_id, tool_id)
);

create table if not exists custom_tools (
    tool_id      text primary key,
    owner_id     text not null,
    name         text not null,
    subtitle     text not null,
    description  text not null,
    endpoint_url text not null default '',
    auth_mode    text not null default 'account_sso',
    scopes_json  jsonb not null,
    created_at   timestamptz not null default now()
);

create table if not exists workflows (
    workflow_id  text primary key,
    owner_id     text not null,
    name         text not null,
    description  text not null,
    trigger_mode text not null default 'manual',
    active       boolean not null default true,
    nodes_json   jsonb not null,
    edges_json   jsonb not null,
    last_run_at  timestamptz,
    last_status  text,
    created_at   timestamptz not null default now(),
    updated_at   timestamptz not null default now()
);

create table if not exists processed_events (
    event_hash   text primary key,
    source       text not null,
    event_type   text not null,
    result_json  jsonb not null default '{}'::jsonb,
    created_at   timestamptz not null default now()
);

-- 6. 4-LAYER MEMORABLE TRACES (gstack + Quartermaster Multiplayer Harness) & 24/7 CALENDAR
create table if not exists session_traces (
    trace_id               text primary key,
    actor_id               text not null,
    role_space             text not null,
    prompt                 text not null,
    raw_calls_json         jsonb not null default '[]'::jsonb,
    synthesized_steps_json jsonb not null default '[]'::jsonb,
    dead_ends_removed      integer not null default 0,
    composed_skill_id      text not null default '',
    retrieval_tier         text not null default 'none',
    cold_tokens_est        integer not null default 0,
    warm_tokens_used       integer not null default 0,
    cost_saved_usd         numeric(10, 4) not null default 0.0,
    bedrock_provider       text not null default 'zero_llm_replay',
    access_group           text not null default 'general',
    result_ok              boolean not null default true,
    harness_mode           text not null default 'qm_gstack_loop',
    pointer_tokens         integer not null default 0,
    cold_tool_calls        integer not null default 5,
    warm_tool_calls        integer not null default 2,
    recovered_from_miss    boolean not null default false,
    shared_from_role       text not null default '',
    created_at             timestamptz not null default now()
);

create table if not exists calendar_events (
    event_id      text primary key,
    title         text not null,
    meeting_time  text not null,
    day_scope     text not null default 'Today',
    platform      text not null default 'Microsoft Teams',
    organizer     text not null,
    access_group  text not null default 'general',
    prep_note     text not null,
    prep_prompt   text not null,
    booked_by     text not null default 'system',
    auto_prepared boolean not null default true,
    created_at    timestamptz not null default now()
);
