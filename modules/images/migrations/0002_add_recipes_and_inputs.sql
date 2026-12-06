-- Everything that made a picture, as JSON (`Recipe` in main.py): as asked
-- until it is ready, then as made. Pictures made before keep what they
-- recorded.
ALTER TABLE generations ADD COLUMN recipe TEXT NOT NULL DEFAULT '{}';

UPDATE generations SET recipe = json_object(
  'version', 1,
  'model', nullif(model, ''),
  'variant', NULL,
  'prompt', prompt,
  'aspect', aspect,
  'seed', seed,
  'width', width,
  'height', height,
  'steps', nullif(steps, 0),
  'ref_images', json('[]')
);

-- Pictures people gave to start from or take after, kept as PNG under
-- `inputs/<id>.png`; the id is the file's SHA-256, so the same picture is
-- kept once. A row says whose it is: recipes name inputs by id.
CREATE TABLE inputs (
  id TEXT NOT NULL,
  user_id TEXT NOT NULL,
  width INTEGER NOT NULL,
  height INTEGER NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (user_id, id)
);
