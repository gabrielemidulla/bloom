CREATE TABLE notes (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  -- transcribing → summarizing → ready, or failed on the way.
  status TEXT NOT NULL
    CHECK (status IN ('transcribing', 'summarizing', 'ready', 'failed')),
  title TEXT NOT NULL DEFAULT '',
  transcript TEXT NOT NULL DEFAULT '',
  summary TEXT NOT NULL DEFAULT '',
  -- The recording, as a file in the module's data directory.
  audio_file TEXT NOT NULL,
  audio_type TEXT NOT NULL,
  -- Why it failed: a problem code, and what to tell people.
  error_code TEXT,
  error_detail TEXT,
  created_at TEXT NOT NULL
);

CREATE INDEX notes_by_user ON notes (user_id, created_at);
