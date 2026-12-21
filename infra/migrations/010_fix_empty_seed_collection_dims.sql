-- v1.2.1: align empty legacy seed.sql collections ('embeddinggemma-300m', 1024 -> 768).
-- Strictly updates ONLY empty collections (zero documents and zero 1024d vectors in chunks)
-- so real indexed 1024d collections are never silently altered.
-- Idempotent and safe to run repeatedly; never touches frozen contracts/ or audit_log.

UPDATE collections c
   SET embedding_dim = 768
 WHERE c.embedding_model_id = 'embeddinggemma-300m'
   AND c.embedding_dim = 1024
   AND NOT EXISTS (
       SELECT 1
         FROM documents d
        WHERE d.collection_id = c.id
   )
   AND NOT EXISTS (
       SELECT 1
         FROM documents d
         JOIN chunks ch ON ch.document_id = d.id
        WHERE d.collection_id = c.id
          AND ch.embedding IS NOT NULL
   );
