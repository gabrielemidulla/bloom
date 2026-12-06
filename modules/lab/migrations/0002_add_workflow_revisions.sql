-- Each save of a workflow makes a new revision; a save or a run names the
-- one it was made from, so two pages never overwrite each other unseen.
ALTER TABLE workflows ADD COLUMN revision INTEGER NOT NULL DEFAULT 1;

-- Cleanup and the cache look up a person's runs.
CREATE INDEX runs_by_user ON runs (user_id);
