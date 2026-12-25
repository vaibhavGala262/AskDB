-- Answers that somebody said were wrong, and what a reviewer decided about them.
CREATE TABLE reports (
    report_id   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id      text NOT NULL UNIQUE,  -- one report for each answer
    reported_by text NOT NULL,
    reason      text NOT NULL,
    question    text NOT NULL,
    replies     jsonb NOT NULL,  -- what the user said when the agent asked back
    sql         text NOT NULL,   -- empty if there was no query
    params      jsonb NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    decision    text CHECK (decision IN ('confirmed', 'dismissed')),
    decided_by  text,
    decided_at  timestamptz,
    note        text NOT NULL DEFAULT '',
    correct_sql text,
    ordered     boolean NOT NULL DEFAULT false,  -- the mistake was only in the order of the rows
    CHECK ((decision IS NULL) = (decided_by IS NULL)),
    CHECK ((decision IS NOT DISTINCT FROM 'confirmed') = (correct_sql IS NOT NULL))
);
