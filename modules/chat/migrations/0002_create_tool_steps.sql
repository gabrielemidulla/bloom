-- The tools the assistant called while writing a reply, kept with it so a
-- conversation shows them again when it is reopened.
CREATE TABLE tool_steps (
  id INTEGER PRIMARY KEY,
  message_id INTEGER NOT NULL
    REFERENCES messages (id) ON DELETE CASCADE,
  -- Core's id of the call, to show it in the audit log.
  call_id TEXT NOT NULL,
  name TEXT NOT NULL,
  title TEXT NOT NULL,
  args TEXT NOT NULL,
  risk TEXT NOT NULL,
  status TEXT NOT NULL,
  summary TEXT NOT NULL
);

CREATE INDEX tool_steps_by_message ON tool_steps (message_id, id);
