-- The questions before a reported follow-up. Without them it means nothing.
ALTER TABLE reports ADD COLUMN earlier jsonb NOT NULL DEFAULT '[]';
