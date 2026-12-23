-- 003: Genie agent storage. Conversations get a title, updated_at and the agent's per-conversation
-- state (confirmation stage, session allergens/diet); assistant messages get per-turn usage.
-- Tool calls are stored as role='tool' messages (args, result summary, ok/error, latency in content).
-- Idempotent: safe to run more than once.
alter table conversations add column if not exists title       text        not null default '';
alter table conversations add column if not exists updated_at  timestamptz not null default now();
alter table conversations add column if not exists agent_state jsonb       not null default '{}'::jsonb;
create index if not exists conversations_user_updated_idx on conversations(user_id, updated_at desc);

alter table messages add column if not exists turn         integer;
alter table messages add column if not exists tokens_in    integer;
alter table messages add column if not exists tokens_out   integer;
alter table messages add column if not exists cost_usd     numeric(12, 6);
alter table messages add column if not exists latency_ms   integer;
alter table messages add column if not exists llm_provider text;
alter table messages add column if not exists llm_model    text;
