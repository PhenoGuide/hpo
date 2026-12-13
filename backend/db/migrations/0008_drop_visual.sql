-- T144 (docs/models-plan.md §2.3): the image-vector branch is removed; vl-embedding no longer runs.
-- Figures stay: their figure_model description still goes into chunk.embed_text.
DROP INDEX IF EXISTS chunk_image_idx;
ALTER TABLE chunk DROP COLUMN IF EXISTS image_embedding, DROP COLUMN IF EXISTS image_model;
DROP TABLE IF EXISTS figure_embedding;
