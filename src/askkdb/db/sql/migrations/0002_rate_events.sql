-- Recent calls, for limits that hold across every server and worker.
CREATE TABLE rate_events (
    id     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    key    text NOT NULL,
    at     timestamptz NOT NULL,
    tokens integer NOT NULL
);
CREATE INDEX rate_events_recent ON rate_events (key, at);
