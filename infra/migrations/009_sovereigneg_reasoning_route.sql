-- v1.1.1: ensure SovereignEG chat_reasoning route exists at priority >= 1
-- without modifying any existing onprem-vllm route at priority 0.
-- Safe to apply repeatedly (idempotent); never modifies frozen contracts.

WITH sovereign_providers AS (
    SELECT p.id AS provider_id, p.tenant_id
      FROM llm_providers p
     WHERE lower(p.slug) IN ('sovereigneg', 'sovereign-eg')
        OR lower(p.display_name) LIKE '%sovereigneg%'
        OR EXISTS (
            SELECT 1 FROM provider_models pm
             WHERE pm.provider_id = p.id AND pm.model_name LIKE 'SovereignEG/%'
        )
)
INSERT INTO model_routes (
    tenant_id, task_profile, priority, provider_id, model_name,
    min_tier, is_enabled, cost_in_per_1k, cost_out_per_1k
)
SELECT sp.tenant_id,
       'chat_reasoning'::task_profile,
       GREATEST(1, COALESCE((
           SELECT MAX(r.priority) + 1
             FROM model_routes r
            WHERE r.tenant_id IS NOT DISTINCT FROM sp.tenant_id
              AND r.task_profile = 'chat_reasoning'::task_profile
       ), 1)) + (ROW_NUMBER() OVER (PARTITION BY sp.tenant_id ORDER BY sp.provider_id) - 1),
       sp.provider_id,
       'SovereignEG/Qwen3.8-27B-FP8',
       'egypt_sovereign'::sovereignty_tier,
       TRUE,
       0.005000::numeric,
       0.010000::numeric
  FROM sovereign_providers sp
 WHERE NOT EXISTS (
     SELECT 1 FROM model_routes existing
      WHERE existing.tenant_id IS NOT DISTINCT FROM sp.tenant_id
        AND existing.task_profile = 'chat_reasoning'::task_profile
        AND existing.provider_id = sp.provider_id
        AND existing.model_name = 'SovereignEG/Qwen3.8-27B-FP8'
 );
