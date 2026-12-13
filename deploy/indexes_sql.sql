-- Index for the structured metadata path.
--
-- Every query in funcs/structured.py filters on chunk_metadata->>'key'. Without
-- an index that is a sequential scan of the whole chunk table per filter --
-- fine at 1,500 nodes, not fine at 50,000, and the structured path runs on the
-- request thread while the user waits.
--
-- jsonb_path_ops is the smaller, faster variant. It supports containment (@>)
-- but not key-existence (?), which is all these queries need.
CREATE INDEX IF NOT EXISTS ix_chunk_metadata_gin
    ON "DocumentChunk" USING GIN (chunk_metadata jsonb_path_ops);

-- The three filters that carry almost every enumerating question. B-tree on
-- the extracted text is what an equality comparison on ->> can actually use;
-- the GIN index above does not serve that operator.
CREATE INDEX IF NOT EXISTS ix_chunk_kind
    ON "DocumentChunk" ((chunk_metadata ->> 'kind'));
CREATE INDEX IF NOT EXISTS ix_chunk_semester
    ON "DocumentChunk" ((chunk_metadata ->> 'semester'));
CREATE INDEX IF NOT EXISTS ix_chunk_date
    ON "DocumentChunk" ((chunk_metadata ->> 'date'));