-- Each conversation becomes a log of events, written as they happen: what
-- people said, what the assistant wrote, thought and called, and where its
-- run is. Every device shows a conversation, and reconnects to it, from
-- this log; the model's history is read from it too.
CREATE TABLE events (
  conversation_id TEXT NOT NULL
    REFERENCES conversations (id) ON DELETE CASCADE,
  -- Increases by one per event of the conversation; a reader resumes after
  -- the last it has.
  seq INTEGER NOT NULL,
  type TEXT NOT NULL,
  -- The event as JSON, `type` included.
  data TEXT NOT NULL,
  at TEXT NOT NULL,
  PRIMARY KEY (conversation_id, seq)
) WITHOUT ROWID;

-- Where its last run is (`queued`, `working`, `waiting`, `done`, `stopped`
-- or `failed`, null before the first) and, when stopped, why.
ALTER TABLE conversations ADD COLUMN state TEXT;
ALTER TABLE conversations ADD COLUMN reason TEXT;
-- The last event its user has seen.
ALTER TABLE conversations ADD COLUMN read_seq INTEGER NOT NULL DEFAULT 0;

-- The saved exchanges, as the events they were made of. A message's id
-- orders them; its events take the hundred numbers after it: its tool steps
-- 2 to 93 (two each), then its answer from 95. An answer had at most
-- `max_steps` (8) steps, a few calls each, far below the 46 steps that would
-- collide.
INSERT INTO events (conversation_id, seq, type, data, at)
SELECT conversation_id, id * 100, 'message',
  json_object('type', 'message', 'id', 'm' || id, 'text', content),
  created_at
FROM messages WHERE role = 'user';

INSERT INTO events (conversation_id, seq, type, data, at)
SELECT conversation_id, id * 100 + 1, 'reasoning',
  json_object('type', 'reasoning', 'text', reasoning),
  strftime(
    '%Y-%m-%dT%H:%M:%fZ', created_at,
    printf('-%d seconds', coalesce(thought_seconds, 0))
  )
FROM messages WHERE role = 'assistant' AND reasoning != '';

INSERT INTO events (conversation_id, seq, type, data, at)
SELECT m.conversation_id,
  m.id * 100 + 2 * row_number() OVER (PARTITION BY s.message_id ORDER BY s.id),
  'tool_call',
  json_object(
    'type', 'tool_call', 'id', s.call_id, 'name', s.name, 'title', s.title,
    'args', json(s.args), 'risk', s.risk
  ),
  m.created_at
FROM tool_steps s JOIN messages m ON m.id = s.message_id;

INSERT INTO events (conversation_id, seq, type, data, at)
SELECT m.conversation_id,
  m.id * 100 + 2 * row_number() OVER (PARTITION BY s.message_id ORDER BY s.id)
    + 1,
  'tool_result',
  json_object(
    'type', 'tool_result', 'id', s.call_id, 'status', s.status,
    'summary', s.summary, 'content', s.summary, 'preview', json(s.preview)
  ),
  m.created_at
FROM tool_steps s JOIN messages m ON m.id = s.message_id;

INSERT INTO events (conversation_id, seq, type, data, at)
SELECT conversation_id, id * 100 + 95, 'delta',
  json_object('type', 'delta', 'text', content), created_at
FROM messages WHERE role = 'assistant' AND content != '';

INSERT INTO events (conversation_id, seq, type, data, at)
SELECT conversation_id, id * 100 + 96, 'done',
  json_object('type', 'done', 'message', content), created_at
FROM messages WHERE role = 'assistant' AND NOT stopped;

INSERT INTO events (conversation_id, seq, type, data, at)
SELECT conversation_id, id * 100 + 97, 'state',
  CASE WHEN stopped
    THEN json_object('type', 'state', 'state', 'stopped', 'reason', 'person')
    ELSE json_object('type', 'state', 'state', 'done')
  END,
  created_at
FROM messages WHERE role = 'assistant';

UPDATE conversations SET
  state = (
    SELECT json_extract(data, '$.state') FROM events
    WHERE conversation_id = conversations.id AND type = 'state'
    ORDER BY seq DESC LIMIT 1
  ),
  reason = (
    SELECT json_extract(data, '$.reason') FROM events
    WHERE conversation_id = conversations.id AND type = 'state'
    ORDER BY seq DESC LIMIT 1
  ),
  read_seq = (
    SELECT coalesce(max(seq), 0) FROM events
    WHERE conversation_id = conversations.id
  );

DROP TABLE tool_steps;
DROP TABLE messages;
