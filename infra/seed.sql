-- =====================================================================
-- infra/seed.sql  ·  بيانات تطوير فقط (لا بيانات عملاء حقيقية)
-- يُنفّذ بعد db_schema.sql في حاوية postgres.
-- يستخدمه Agent 02/03/04 لاختبار البوابة والـ ACL والـ Golden Set.
-- =====================================================================

-- مستأجر واحد في وضع Air-Gapped مع مستأجر ثانٍ لاختبار العزل
INSERT INTO tenants (id, slug, name_ar, max_tier, monthly_budget_egp) VALUES
  ('11111111-1111-1111-1111-111111111111', 'bank-demo', 'بنك تجريبي',      'air_gapped',      250000.00),
  ('22222222-2222-2222-2222-222222222222', 'law-demo',  'مكتب محاماة تجريبي','egypt_sovereign', 0.00)
ON CONFLICT DO NOTHING;

INSERT INTO departments (id, tenant_id, code, name_ar) VALUES
  ('a0000000-0000-0000-0000-00000000000a', '11111111-1111-1111-1111-111111111111', 'HR',    'الموارد البشرية'),
  ('b0000000-0000-0000-0000-00000000000b', '11111111-1111-1111-1111-111111111111', 'LEGAL', 'الإدارة القانونية'),
  ('c0000000-0000-0000-0000-00000000000c', '11111111-1111-1111-1111-111111111111', 'FIN',   'الإدارة المالية')
ON CONFLICT DO NOTHING;

INSERT INTO app_users (id, tenant_id, subject, dept_id, roles) VALUES
  ('e0000000-0000-0000-0000-000000000001', '11111111-1111-1111-1111-111111111111', 'kc-hr-admin',  'a0000000-0000-0000-0000-00000000000a', '{employee,dept_admin}'),
  ('e0000000-0000-0000-0000-000000000002', '11111111-1111-1111-1111-111111111111', 'kc-legal-mgr', 'b0000000-0000-0000-0000-00000000000b', '{employee}'),
  ('e0000000-0000-0000-0000-000000000003', '11111111-1111-1111-1111-111111111111', 'kc-auditor',   NULL, '{auditor,tenant_admin}')
ON CONFLICT DO NOTHING;

-- سياسات ACL: مستندات الموارد البشرية لا تُرى من الإدارة القانونية
INSERT INTO acl_policies (tenant_id, dept_id, resource_tag, allow_roles) VALUES
  ('11111111-1111-1111-1111-111111111111', 'a0000000-0000-0000-0000-00000000000a', 'hr',              '{dept_admin,tenant_admin}'),
  ('11111111-1111-1111-1111-111111111111', 'b0000000-0000-0000-0000-00000000000b', 'legal:contracts', '{employee,dept_admin,tenant_admin}'),
  ('11111111-1111-1111-1111-111111111111', 'c0000000-0000-0000-0000-00000000000c', 'finance:2026',    '{dept_admin,tenant_admin}')
ON CONFLICT DO NOTHING;

-- ===== مزوّدون: تشفير المفاتيح يتم داخل Proxy Gateway وليس هنا.
-- هذه الصفوف للتوضيح فقط؛ الـ ciphertext الحقيقي يُولَّد عبر backend/gateway/crypto.py
INSERT INTO llm_providers (id, tenant_id, slug, display_name, base_url, sovereignty_tier, allowed_hosts, status) VALUES
  ('f0000000-0000-0000-0000-000000000001', '11111111-1111-1111-1111-111111111111', 'onprem-vllm', 'On-Prem vLLM (Qwen3-27B-FP8)',
   'http://vllm:8000/v1', 'air_gapped', '{vllm}', 'active'),
  ('f0000000-0000-0000-0000-000000000002', '11111111-1111-1111-1111-111111111111', 'sovereigneg', 'SovereignEG',
   'https://api.sovereigneg.example/v1', 'egypt_sovereign', '{api.sovereigneg.example}', 'active')
ON CONFLICT DO NOTHING;

INSERT INTO provider_models (provider_id, model_name, supports_tools, supports_json, context_window) VALUES
  ('f0000000-0000-0000-0000-000000000001', 'Qwen3.8-27B-FP8', TRUE, TRUE, 32768),
  ('f0000000-0000-0000-0000-000000000002', 'Qwen3.8-27B-FP8', TRUE, TRUE, 32768),
  ('f0000000-0000-0000-0000-000000000002', 'embeddinggemma-300m', FALSE, FALSE, 8192)
ON CONFLICT DO NOTHING;

INSERT INTO model_routes (tenant_id, task_profile, priority, provider_id, model_name, min_tier, cost_in_per_1k, cost_out_per_1k) VALUES
  ('11111111-1111-1111-1111-111111111111', 'chat_fast',      0, 'f0000000-0000-0000-0000-000000000001', 'Qwen3.8-27B-FP8', 'air_gapped',      0.00, 0.00),
  ('11111111-1111-1111-1111-111111111111', 'chat_reasoning', 0, 'f0000000-0000-0000-0000-000000000001', 'Qwen3.8-27B-FP8', 'air_gapped',      0.00, 0.00),
  ('11111111-1111-1111-1111-111111111111', 'chat_fast',      1, 'f0000000-0000-0000-0000-000000000002', 'Qwen3.8-27B-FP8', 'egypt_sovereign', 0.05, 0.15),
  -- مسار SovereignEG الافتراضي (WP-2): الاستدلال + التضمين العربي، تكلفة EGP لكل 1K توكن
  ('11111111-1111-1111-1111-111111111111', 'chat_reasoning', 0, 'f0000000-0000-0000-0000-000000000002', 'Qwen3.8-27B-FP8', 'egypt_sovereign', 0.005, 0.010),
  ('11111111-1111-1111-1111-111111111111', 'embedding',      0, 'f0000000-0000-0000-0000-000000000002', 'embeddinggemma-300m', 'egypt_sovereign', 0.0001, 0.00)
ON CONFLICT DO NOTHING;

-- مجموعة مستندات واحدة لكل إدارة (لاختبار عزل الصلاحيات) — أبعاد embeddinggemma-300m الصحيحة هي 768
INSERT INTO collections (id, tenant_id, name_ar, resource_tag, dept_id, embedding_model_id, embedding_dim) VALUES
  ('d0000000-0000-0000-0000-0000000000aa', '11111111-1111-1111-1111-111111111111', 'سياسات الموارد البشرية', 'hr', 'a0000000-0000-0000-0000-00000000000a', 'embeddinggemma-300m', 768),
  ('d0000000-0000-0000-0000-0000000000bb', '11111111-1111-1111-1111-111111111111', 'عقود الإدارة القانونية', 'legal:contracts', 'b0000000-0000-0000-0000-00000000000b', 'embeddinggemma-300m', 768)
ON CONFLICT DO NOTHING;
