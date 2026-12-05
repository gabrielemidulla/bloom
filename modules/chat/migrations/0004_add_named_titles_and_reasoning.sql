-- 1 once the model or the user named the conversation: the start of its
-- first question titles it until then.
ALTER TABLE conversations ADD COLUMN named INTEGER NOT NULL DEFAULT 0;

UPDATE conversations SET named = 1 WHERE title != '';

UPDATE conversations SET title = (
  SELECT substr(trim(content), 1, 40) FROM messages
  WHERE conversation_id = conversations.id AND role = 'user'
  ORDER BY id LIMIT 1
) WHERE title = '' AND id IN (SELECT conversation_id FROM messages);

-- What a reasoning model thought before it answered, and for how long.
ALTER TABLE messages ADD COLUMN reasoning TEXT NOT NULL DEFAULT '';
ALTER TABLE messages ADD COLUMN thought_seconds INTEGER;
