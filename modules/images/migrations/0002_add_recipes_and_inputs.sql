-- What the person chose to make a picture, as JSON (`Recipe` in main.py),
-- and what the model drew it with (`Made`), once ready. Pictures made
-- before were made with the model's defaults: their recipe is the prompt,
-- shape, seed and model, and they say nothing of what the model used.
ALTER TABLE generations ADD COLUMN recipe TEXT NOT NULL DEFAULT '{}';
ALTER TABLE generations ADD COLUMN made TEXT;

UPDATE generations SET recipe = json_object(
  'version', 1,
  'model', nullif(model, ''),
  'variant', NULL,
  'prompt', prompt,
  'aspect', aspect,
  'seed', seed,
  'ref_images', json('[]')
);

-- Pictures people gave to start from or take after, kept as PNG under
-- `inputs/<id>.png`; the id is the file's SHA-256, so the same picture is
-- kept once. A row says whose it is: recipes name inputs by id. A row goes
-- when no picture of its user's uses it (after a day, if none ever did),
-- and the file when no row names it.
CREATE TABLE inputs (
  id TEXT NOT NULL,
  user_id TEXT NOT NULL,
  width INTEGER NOT NULL,
  height INTEGER NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (user_id, id)
);
