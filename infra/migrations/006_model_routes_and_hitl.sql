-- WP-5: permanent SovereignEG model_routes and atomic HITL consumption columns.
-- Safe to apply repeatedly (idempotent); never modifies frozen contracts.

-- 1) Atomic single-use consumption tracking on hitl_requests (without altering frozen hitl_state enum).
ALTER TABLE hitl_requests
    ADD COLUMN IF NOT EXISTS consumed_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS consumed_by UUID REFERENCES app_users(id);

CREATE INDEX IF NOT EXISTS ix_hitl_requests_tenant_state_expiry
    ON hitl_requests (tenant_id, state, expires_at)
    WHERE consumed_at IS NULL;

-- Backfill consumed_at for any historical rows marked consumed in JSON payload.
UPDATE hitl_requests
   SET consumed_at = COALESCE(
       CASE
           WHEN (payload->>'executed_at') ~ '^[0-9]+(\.[0-9]+)?$'
               THEN to_timestamp((payload->>'executed_at')::double precision)
           ELSE now()
       END,
       now()
   )
 WHERE consumed_at IS NULL
   AND state = 'approved'
   AND COALESCE((payload->>'_consumed')::boolean, FALSE) = TRUE;

-- 2) Normalize legacy short SovereignEG model names already persisted in model_routes.
UPDATE model_routes r
   SET model_name = 'SovereignEG/Qwen3.8-27B-FP8'
  FROM llm_providers p
 WHERE r.provider_id = p.id
   AND (
       lower(p.slug) IN ('sovereigneg', 'sovereign-eg')
       OR lower(p.display_name) LIKE '%sovereigneg%'
       OR EXISTS (
           SELECT 1 FROM provider_models pm
            WHERE pm.provider_id = p.id AND pm.model_name LIKE 'SovereignEG/%'
       )
   )
   AND r.task_profile IN ('chat_fast', 'chat_reasoning')
   AND r.model_name = 'Qwen3.8-27B-FP8';

UPDATE model_routes r
   SET model_name = 'SovereignEG/embeddinggemma-300m'
  FROM llm_providers p
 WHERE r.provider_id = p.id
   AND (
       lower(p.slug) IN ('sovereigneg', 'sovereign-eg')
       OR lower(p.display_name) LIKE '%sovereigneg%'
       OR EXISTS (
           SELECT 1 FROM provider_models pm
            WHERE pm.provider_id = p.id AND pm.model_name LIKE 'SovereignEG/%'
       )
   )
   AND r.task_profile = 'embedding'
   AND r.model_name = 'embeddinggemma-300m';

-- 3) Ensure permanent official SovereignEG routes exist in model_routes with official EGP pricing.
WITH sovereign_providers AS (
    SELECT p.id AS provider_id, p.tenant_id, p.sovereignty_tier
      FROM llm_providers p
     WHERE lower(p.slug) IN ('sovereigneg', 'sovereign-eg')
        OR lower(p.display_name) LIKE '%sovereigneg%'
        OR EXISTS (
            SELECT 1 FROM provider_models pm
             WHERE pm.provider_id = p.id AND pm.model_name LIKE 'SovereignEG/%'
        )
),
desired(task_profile, priority, model_name, cost_in_per_1k, cost_out_per_1k) AS (
    VALUES
        ('chat_reasoning'::task_profile, 0, 'SovereignEG/Qwen3.8-27B-FP8', 0.005000::numeric, 0.010000::numeric),
        ('chat_fast'::task_profile,      0, 'SovereignEG/Qwen3.8-27B-FP8', 0.005000::numeric, 0.010000::numeric),
        ('embedding'::task_profile,      0, 'SovereignEG/embeddinggemma-300m', 0.000100::numeric, 0.000000::numeric)
)
INSERT INTO model_routes (
    tenant_id, task_profile, priority, provider_id, model_name,
    min_tier, is_enabled, cost_in_per_1k, cost_out_per_1k
)
SELECT sp.tenant_id, d.task_profile, d.priority, sp.provider_id, d.model_name,
       sp.sovereignty_tier, TRUE, d.cost_in_per_1k, d.cost_out_per_1k
  FROM sovereign_providers sp
 CROSS JOIN desired d
 WHERE NOT EXISTS (
     SELECT 1 FROM model_routes existing
      WHERE existing.tenant_id IS NOT DISTINCT FROM sp.tenant_id
        AND existing.task_profile = d.task_profile
        AND existing.priority = d.priority
 );
