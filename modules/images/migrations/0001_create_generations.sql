CREATE TABLE generations (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  -- generating → ready, or failed.
  status TEXT NOT NULL CHECK (status IN ('generating', 'ready', 'failed')),
  prompt TEXT NOT NULL,
  aspect TEXT NOT NULL,
  -- As asked: NULL lets the model pick.
  seed INTEGER,
  -- As made; set when ready.
  width INTEGER NOT NULL DEFAULT 0,
  height INTEGER NOT NULL DEFAULT 0,
  steps INTEGER NOT NULL DEFAULT 0,
  model TEXT NOT NULL DEFAULT '',
  duration_ms INTEGER NOT NULL DEFAULT 0,
  -- Why it failed: a problem code, and what to tell people.
  error_code TEXT,
  error_detail TEXT,
  created_at TEXT NOT NULL
);

CREATE INDEX generations_by_user ON generations (user_id, created_at);
