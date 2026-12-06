-- A person's workflows: the document as saved (`WorkflowIn` in
-- workflow.py), with its name apart for listing.
CREATE TABLE workflows (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  name TEXT NOT NULL,
  document TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX workflows_by_user ON workflows (user_id, updated_at);

-- A run of a workflow: the document it ran, whole or up to `target`, and
-- where it is (`queued`, `running`, `done`, `failed`, `cancelled` or
-- `interrupted`).
CREATE TABLE runs (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  workflow_id TEXT NOT NULL REFERENCES workflows (id) ON DELETE CASCADE,
  target TEXT,
  state TEXT NOT NULL,
  document TEXT NOT NULL,
  created_at TEXT NOT NULL,
  ended_at TEXT
);
CREATE INDEX runs_by_workflow ON runs (workflow_id, created_at);

-- What happened in a run, in order; a reader resumes after the last `seq`
-- it has.
CREATE TABLE run_events (
  run_id TEXT NOT NULL REFERENCES runs (id) ON DELETE CASCADE,
  seq INTEGER NOT NULL,
  type TEXT NOT NULL,
  -- The event as JSON, `type` included.
  data TEXT NOT NULL,
  at TEXT NOT NULL,
  PRIMARY KEY (run_id, seq)
) WITHOUT ROWID;

-- Nodes' outputs by the key of what made them, per person, for a day.
CREATE TABLE results (
  user_id TEXT NOT NULL,
  key TEXT NOT NULL,
  outputs TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (user_id, key)
) WITHOUT ROWID;

-- The pictures a person holds (media.py): uploads and what runs made. The
-- file is `pictures/<id>.png`, the id its SHA-256, kept once.
CREATE TABLE pictures (
  user_id TEXT NOT NULL,
  id TEXT NOT NULL,
  width INTEGER NOT NULL,
  height INTEGER NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (user_id, id)
) WITHOUT ROWID;

-- Pictures a person saved, until they delete them.
CREATE TABLE gallery (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  picture_id TEXT NOT NULL,
  workflow_id TEXT REFERENCES workflows (id) ON DELETE SET NULL,
  created_at TEXT NOT NULL,
  UNIQUE (user_id, picture_id)
);
