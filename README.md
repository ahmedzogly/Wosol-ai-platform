# وصول | Wosol AI — منصة الذكاء الاصطناعي المؤسسية السيادية

> **وصول** مساعد مؤسسي عربي: يسأل الموظف مستندات إدارته ويحصل على إجابة موثّقة
> بمصادرها، مع اعتماد بشري للإجراءات الحساسة وسجل تدقيق قابل للفحص.
> `SovereignEG` و`vLLM` مزوّدان للنماذج فقط — لا هوية للمنصة.
>
> **الإصدار الحالي المعتمد: `v1.1.0` (مدموج على `main` وموسوم `v1.1.0` — `53 / 53 = 100.00%`):**
> أُغلق تكليف التحصين **`WO-2026-V1.1-HARDENING-REV1`** بالكامل عبر المراحل `P0` إلى `P4`
> (الحزم `WP-0` إلى `WP-8`) مع صفر تعديل على `contracts/`.
> سجل القياس الحي الكامل: [`docs/V1.1_HARDENING_TRACKER.md`](docs/V1.1_HARDENING_TRACKER.md)
> · تقرير الاعتماد النهائي وفق الصدق الرقمي: [`docs/SIGN_OFF_v1.1.0.md`](docs/SIGN_OFF_v1.1.0.md).

## 1. ابدأ من هنا
| الملف | الغرض |
| :--- | :--- |
| [`docs/V1.1_HARDENING_TRACKER.md`](docs/V1.1_HARDENING_TRACKER.md) | سجل التحصين الحي `WO-2026-V1.1-HARDENING-REV1` والأدلة المقيسة |
| [`docs/PRODUCTION_OPERATIONS_GUIDE.md`](docs/PRODUCTION_OPERATIONS_GUIDE.md) | **دليل التشغيل الإنتاجي العربي**: إقلاع الأوضاع، الترحيلات `001`–`008`، `pg_dump`/الاستعادة، تدوير `KEK`، استكشاف الأعطال، وجدار الخروج |
| [`docs/SIGN_OFF_v1.1.0.md`](docs/SIGN_OFF_v1.1.0.md) | تقرير الاعتماد النهائي `v1.1.0` وفق الصدق الرقمي + المطابقة المحاسبية + `Veto Log` |
| [`docs/OPENAPI_V1.1_ADDENDUM.yaml`](docs/OPENAPI_V1.1_ADDENDUM.yaml) | ملحق OpenAPI 3.1.0 لمسارات `v1.1` الجديدة/الموسّعة (المحادثات، التصدير بـ`message_id`، إدارة المستندات) |
| [`docs/SECRETS_AND_KEK_ROTATION.md`](docs/SECRETS_AND_KEK_ROTATION.md) | سياسة الأسرار وتدوير `KEK` عبر `scripts/rotate_kek.py` |
| [`docs/EGRESS_ALLOWLIST.md`](docs/EGRESS_ALLOWLIST.md) | سياسة الخروج الشبكي (`air_gapped` / `restricted` / `egypt_sovereign`) وقائمة المضيفين |
| [`docs/EDGE_NGINX_TLS.md`](docs/EDGE_NGINX_TLS.md) | شهادات TLS 1.3 وترويسات الأمان عند الحافة Nginx |
| [`docs/LOCAL_RUNBOOK.md`](docs/LOCAL_RUNBOOK.md) | التشغيل المحلي مع/بدون Docker |
| [`contracts/db_schema.sql`](contracts/db_schema.sql) | العقد المرجعي لقاعدة البيانات (PostgreSQL 16 + pgvector) — **مُجمّد** |
| [`contracts/openapi.yaml`](contracts/openapi.yaml) | العقد المرجعي للـ API (OpenAPI 3.1) — **مُجمّد** |
| [`security/GUARDRAILS.md`](security/GUARDRAILS.md) | مصفوفة السيادة، SSRF، ACL، PII، HITL، وسجل التدقيق |

## 2. هيكل المستودع
```text
sovereign-ai-platform/
├── .github/workflows/ci.yml   # مسار CI الإلزامي (نظافة/عقود، أوفلاين، تكامل PG16+Redis7، واجهة، صور)
├── contracts/                 # عقود مجمّدة (openapi.yaml, db_schema.sql)
├── security/                  # حراس السيادة وفحص zero_egress.py
├── infra/
│   ├── .env.example           # قالب البيئة الآمن (infra/.env مستثنى من Git)
│   ├── certs/                 # شهادات TLS (مستثناة من Git؛ توليد محلي عبر gen_dev_certs.sh)
│   ├── keycloak/              # realm-dev.json (للتطوير فقط) وrealm-prod.json (الافتراضي)
│   ├── migrations/            # الترحيلات التسلسلية المتكررة 001..008
│   ├── nginx/nginx.conf       # TLS 1.3 + حد معدل IP + إخفاء الترويسات المكررة
│   └── postgres/              # تهيئة قاعدتي keycloak وlangfuse المستقلتين
├── backend/
│   ├── app.py                 # FastAPI (البث SSE غير حاجب، المحادثات، التصدير بـmessage_id، فصل auditor)
│   ├── pg_state.py            # ربط مستودعات PostgreSQL وتطبيق الترحيلات
│   ├── security_boot.py       # حارس الإقلاع Fail-Fast وتنقيح الأسرار
│   ├── common/                # عميل Redis RESP2، مزامنة Pub/Sub، ومحدِّد المعدل المشترك
│   ├── db/                    # AuditRepo، BudgetRepo، HitlRepo، ConversationRepo، ProviderRepo
│   ├── gateway/               # البوابة السيادية (تشفير AES-256-GCM، SSRF، حجوزات ميزانية TTL، vision_ocr، rerank)
│   ├── rag/                   # تطبيع عربي، ACL قبل الاسترجاع، OCRBackend، Reranker، ترقيم DOCX/XLSX
│   ├── agents/                # المخطط العربي الحتمي، PII، SQL للقراءة فقط، HITL الذرّي، التصدير
│   ├── verification/          # NumberGateStream وNumericVerifier
│   └── tests/                 # اختبارات وحدة، أمن، تكامل PG16/Redis7، وبناء نشر
├── frontend/                  # واجهة عربية RTL (تاريخ المحادثات، SSE حي، إدارة مستندات، شريط ميزانية 80%)
├── golden_set/                # 50 سؤالاً + 15 حالة عدائية + runner_rc2a.py (فصل semantic-eval عن pipeline-sanity)
├── scripts/                   # validate_compose, check_repo_hygiene, build_release_archive, rotate_kek, gen_dev_certs, offline_bundle
├── handoffs/                  # تقارير التسليم JSON لكل حزمة عمل (WP-2..WP-8 final)
└── docs/                      # الأدلة التشغيلية والتقارير وملاحق OpenAPI
```

## 3. التشغيل السريع والتحقق
> **`infra/.env` هو مصدر الإعداد الوحيد لـ Compose.** لا تقرأ/تُدرج أسراره في Git.

### أوضاع Docker Compose الثلاثة
| الوضع | الخدمات | الشبكات | الموارد |
|---|---|---|---|
| `sovereign-lite` | `postgres`, `redis`, `api`, `frontend` | `internal` (`internal: true`) | CPU فقط (`4/4`) |
| `enterprise-full` | `postgres`, `redis`, `keycloak`, `langfuse`, `api`, `frontend`, `nginx` | `internal` للجميع + `edge` لـ`nginx` وحدها لنشر المنفذ `443` | CPU فقط (`7/7`) |
| `gpu-local` | `postgres`, `redis`, `api`, `frontend`, `vllm`, `ocr-local`, `reranker-local` | `internal` (`internal: true`) | GPU معزولة (`7/7`) |

```bash
# 1) تجهيز البيئة الآمنة والتحقق البنيوي
test -f infra/.env || cp infra/.env.example infra/.env
chmod 600 infra/.env  # املأ القيم محلياً ولا تُدرجه في Git
sh scripts/gen_dev_certs.sh  # للتطوير المحلي فقط؛ الإنتاج عبر PKI المؤسسة
python scripts/validate_compose.py
python scripts/check_repo_hygiene.py

# 2) إقلاع sovereign-lite أو enterprise-full (الإنتاج يستخدم realm-prod.json افتراضياً)
docker compose --env-file infra/.env --profile sovereign-lite up -d --build
DEPLOYMENT_PROFILE=enterprise-full APP_ENV=production \
  docker compose --env-file infra/.env --profile enterprise-full up -d --build

# 3) الوضع المقيّد بالخروج (يتطلب شبكة خارجية محكومة بجدار ناري على TCP/443 فقط)
EGRESS_MODE=restricted docker compose --env-file infra/.env \
  -f docker-compose.yml -f docker-compose.egress.yml \
  --profile enterprise-full up -d --build

# 4) وضع GPU المحلي (يتطلب أوزاناً محلية في ./models)
docker compose --env-file infra/.env --profile gpu-local up -d
```

### الاختبارات وبناء الواجهة والأرشيف النظيف
```bash
# بناء الواجهة (TypeScript + Vite)
(cd frontend && npm ci && npm run build)

# اختبارات أوفلاين (على Windows اضبط WEASYPRINT_DLL_DIRECTORIES وos.add_dll_directory)
python -m pytest -m "not live" \
  --ignore=backend/tests/integration \
  --ignore=backend/tests/e2e/test_api_flows.py \
  --ignore=backend/tests/e2e/test_v1_endpoints.py \
  --ignore=backend/tests/agents/test_state_reload_unit.py \
  -k "not test_api_validation_error_and_401_do_not_echo_secret and not test_app_startup_ok_in_development"

# بناء والتحقق من أرشيف تسليم نظيف واحد (بلا .env أو node_modules أو __pycache__ أو ملفات مؤقتة)
python scripts/build_release_archive.py --out dist/wosol-ai-platform-v1.1.0.tar.gz
python scripts/build_release_archive.py --verify dist/wosol-ai-platform-v1.1.0.tar.gz
```

## 4. حالة حزم `v1.1.0` النهائية (`53 / 53 = 100.00%`)
| المرحلة | الحالة | الملخص |
| :--- | :--- | :--- |
| `P0` (`WP-0`) | `7 / 7` (`100.00%`) | خط الأساس `v1.0.1-baseline`، التفريع، قرارات المالك الثلاثة، وخط الأساس الحي المعتمد على `v1.1` (`AC-P0-03`) |
| `P1` (`WP-1`–`WP-3`) | `12 / 12` (`100.00%`) | مغلقة تشغيلياً (`1687abe`): Nginx، أسرار/KEK، Keycloak، Langfuse، عزل `gpu-local`، وشبكة `edge` لـ`nginx` وحدها |
| `P2` (`WP-4`–`WP-5`) | `10 / 10` (`100.00%`) | مغلقة بالكامل (`72090de`): ميزانية ذرّية بـTTL، تدقيق متزامن (200)، SSE/Number-Gate، `model_routes`، Redis Pub/Sub ومحدِّد معدل مشترك، HITL ذرّي |
| `P3` (`WP-6`–`WP-7`) | `15 / 15` (`100.00%`) | مغلقة بالكامل (`WP-6` شاملةً التقييم الدلالي الحي و`golden-live` الكاملة 65 حالة + `WP-7` `c4060fb`) |
| `P4` (`WP-8`) | `9 / 9` (`100.00%`) | مغلقة بالكامل: CI، الدمج في `main`، الوسم المعلّق `v1.1.0`، `README`، نظافة `golden_docs` والأرشيف النظيف، دليل التشغيل، وتقرير `SIGN_OFF_v1.1.0.md` النهائي |

> **التزام الصدق الرقمي والتنبيه السيادي:** جميع قياسات `semantic-eval` (`MRR=0.98`, `Recall@3=1.0`, `acl_leakage=0`) و`golden-live` (`49/50` شرعية مباشرة + `9/15` عدائية مباشرة + `7` صدّها الحارس الرقمي `Fail-Closed` = `0` أرقام غير مسندة مسرّبة، `0` تسريب `ACL`) موثّقة حرفياً في [`docs/SIGN_OFF_v1.1.0.md`](docs/SIGN_OFF_v1.1.0.md). يُحظر توجيه `rerank` إنتاجياً تحت `egypt_sovereign` إلى `qwen3-reranker-8b` دون إقرار خطي بإقامة البيانات داخل مصر (البديل: `reranker-local` تحت `--profile gpu-local`)، ويُوصى بضبط `max_tokens >= 1600` لنماذج الاستدلال.

## 5. مبادئ لا تُخترق
1. لا بيانات تخرج من النطاق المسموح — هندسياً، لا بالوعود.
2. لا مزوّد واحد يُحتكر: كل شيء عبر OpenAI-Compatible Gateway.
3. العربية أولاً، لا كترجمة لاحقة.
4. الأرقام تُحسب بأداة حتمية وتُحجز في البث، والصلاحيات تُفلتر قبل الاسترجاع، ودور `auditor` معزول عن محتوى الإدارات.
5. سجل تدقيق سلسلة تجزئة لا يقبل التعديل — حتى من داخل التطبيق.
