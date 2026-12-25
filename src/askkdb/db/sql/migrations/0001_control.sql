-- The agent's own records, in the control database.
CREATE TABLE IF NOT EXISTS approvals (
    approval_id   uuid PRIMARY KEY,
    run_id        text NOT NULL,
    requested_by  text NOT NULL,
    proposal      jsonb NOT NULL,  -- exactly what was shown and approved
    proposal_hash text NOT NULL,
    created_at    timestamptz NOT NULL,
    expires_at    timestamptz NOT NULL,
    decision      text CHECK (decision IN ('approved', 'rejected')),
    decided_by    text,
    decided_at    timestamptz,
    outcome       text,
    CHECK ((decision IS NULL) = (decided_by IS NULL))
);
CREATE INDEX IF NOT EXISTS approvals_pending ON approvals (created_at) WHERE decision IS NULL;

CREATE TABLE IF NOT EXISTS trace_events (
    id     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id text NOT NULL,
    at     timestamptz NOT NULL,
    step   text NOT NULL,
    data   jsonb NOT NULL
);
CREATE INDEX IF NOT EXISTS trace_events_run ON trace_events (run_id, id);

CREATE TABLE IF NOT EXISTS llm_usage (
    day           date NOT NULL,
    model         text NOT NULL,
    calls         integer NOT NULL,
    input_tokens  bigint NOT NULL,
    output_tokens bigint NOT NULL,
    PRIMARY KEY (day, model)
);

CREATE TABLE IF NOT EXISTS users (
    name       text PRIMARY KEY,
    role       text NOT NULL CHECK (role IN ('analyst', 'approver')),
    key_hash   text NOT NULL UNIQUE,
    is_active  boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS workflows (
    workflow_id  uuid PRIMARY KEY,
    name         text NOT NULL,
    owner        text NOT NULL REFERENCES users,
    question     text NOT NULL,
    sql          text NOT NULL,
    params       jsonb NOT NULL,
    schedule     jsonb NOT NULL,
    fingerprint  text NOT NULL,  -- the schema, definitions and rules it was approved under
    paused_for   text,           -- why it is not running, or NULL
    active_since timestamptz NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
    workflow_id uuid NOT NULL REFERENCES workflows ON DELETE CASCADE,
    slot        timestamptz NOT NULL,
    status      text NOT NULL DEFAULT 'waiting'
                CHECK (status IN ('waiting', 'running', 'done', 'failed')),
    attempts    integer NOT NULL DEFAULT 0,
    -- When it may be picked up. While running, this is when its lease ends.
    ready_at    timestamptz NOT NULL,
    result      jsonb,
    error       text,
    finished_at timestamptz,
    PRIMARY KEY (workflow_id, slot)  -- one job per scheduled time, whoever creates it
);
CREATE INDEX IF NOT EXISTS jobs_open ON jobs (ready_at) WHERE status IN ('waiting', 'running');
