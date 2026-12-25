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
