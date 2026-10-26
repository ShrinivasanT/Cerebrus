-- Read-only cost and usage views over LiteLLM's own tables, for the dashboard (obs_reader).
-- Run as the postgres superuser against the `litellm` database by the obs-init one-shot service,
-- after LiteLLM has created its tables. Idempotent.
--
-- Pinned to LiteLLM v1.104.5 column names. Prompt and response content (SpendLogs.messages,
-- .response, .proxy_server_request) and raw key material are deliberately not exposed.
\set ON_ERROR_STOP on

CREATE SCHEMA IF NOT EXISTS cb_obs;
REVOKE ALL ON SCHEMA cb_obs FROM PUBLIC;
GRANT USAGE ON SCHEMA cb_obs TO obs_reader;

-- One row per LLM call. key_alias names the calling service (brain, agent, control-plane);
-- user_id is our user UUID when the caller sent one; trace_id links to obs.trace_spans.
CREATE OR REPLACE VIEW cb_obs.spend_logs AS
SELECT
    s.request_id,
    s.call_type,
    k.key_alias,
    s.spend,
    s.prompt_tokens,
    s.completion_tokens,
    s.total_tokens,
    s."startTime" AS started_at,
    s."endTime" AS ended_at,
    s.request_duration_ms,
    s.model,
    s.model_group,
    s.custom_llm_provider AS provider,
    s."user" AS user_id,
    s.status,
    s.request_tags,
    s.metadata -> 'spend_logs_metadata' ->> 'trace_id' AS trace_id,
    s.cache_hit
FROM public."LiteLLM_SpendLogs" s
LEFT JOIN public."LiteLLM_VerificationToken" k ON k.token = s.api_key;

-- LiteLLM's own daily roll-up per key and model (cheap source for charts).
CREATE OR REPLACE VIEW cb_obs.daily_spend AS
SELECT
    d.date::date AS day,
    k.key_alias,
    d.model_group,
    d.custom_llm_provider AS provider,
    d.prompt_tokens,
    d.completion_tokens,
    d.spend,
    d.api_requests,
    d.successful_requests,
    d.failed_requests,
    d.total_response_time_ms
FROM public."LiteLLM_DailyUserSpend" d
LEFT JOIN public."LiteLLM_VerificationToken" k ON k.token = d.api_key;

-- Budget per virtual key. No token or key material.
CREATE OR REPLACE VIEW cb_obs.key_budgets AS
SELECT
    k.key_alias,
    k.spend,
    k.max_budget,
    k.budget_duration,
    k.budget_reset_at,
    k.models,
    k.blocked,
    k.expires
FROM public."LiteLLM_VerificationToken" k
WHERE k.key_alias IS NOT NULL;

GRANT SELECT ON cb_obs.spend_logs, cb_obs.daily_spend, cb_obs.key_budgets TO obs_reader;
