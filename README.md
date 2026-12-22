# وصول | Wosol AI — منصة الذكاء الاصطناعي المؤسسية السيادية

[![CI](https://github.com/ahmedzogly/Wosol-ai-platform/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/ahmedzogly/Wosol-ai-platform/actions/workflows/ci.yml)

**وصول (Wosol AI)** منصة ذكاء اصطناعي مؤسسية سيادية تُمكّن الفرق والإدارات من الاستعلام الآمن عن المستندات والبيانات الداخلية والحصول على إجابات موثّقة بمصادرها، مع عزل صارم للصلاحيات والمستأجرين، والتحقق الحتمي من الأرقام، واعتماد بشري للإجراءات الحساسة، وسجل تدقيق غير قابل للتلاعب.

تعمل المنصة عبر بوابة نماذج متوافقة مع معيار `OpenAI-Compatible` دون التقيد بمزوّد واحد، سواء عبر مزوّدات سيادية معتمدة أو عبر نماذج مستضافة محلياً بالكامل (`vLLM`).

---

## 1. القدرات والمزايا الرئيسية

### البحث والاسترجاع الهجين متعدد اللغات
- **استرجاع هجين (دلالي + معجمي):** يجمع بين البحث المتجهي (`pgvector` بأبعاد `768`) والبحث المعجمي مع تطبيع لغوي مخصّص للعربية ودعم كامل للاستعلامات العربية والإنجليزية.
- **معالجة المستندات والـ OCR المحلي:** يدعم استيعاب ملفات `PDF` و`DOCX` و`XLSX` و`XLS` و`CSV` و`TSV` و`TXT` و`MD` مع ترقيم دقيق للصفحات والأقسام، ومحرّك OCR محلي للمستندات المصوّرة (`Tesseract ara+eng` على المعالج المركزي افتراضياً، أو خدمة `PaddleOCR` على بطاقات الرسوميات).
- **إعادة الترتيب (Reranking):** يدعم طبقة إعادة ترتيب محلية أو عبر البوابة السيادية لرفع دقة النتائج قبل التوليد.

### العزل الصارم وحوكمة المستندات
- **تصفية الصلاحيات قبل الاسترجاع (`Pre-Retrieval ACL`):** يُطبَّق العزل على مستوى المستأجر والأقسام والأدوار داخل استعلام قاعدة البيانات قبل وصول أي مقطع إلى النموذج اللغوي.
- **دورة حياة المستندات وتواريخ السريان:** يدعم تحديد الأقسام المصرّح لها، وتواريخ السريان، وإدارة حالة المستندات، مع عزل دور المدقق (`auditor`) عن محتوى الإدارات.

### الدقة الرقمية والوكلاء الحتميون
- **حارس البث الفوري والتحقق الرقمي:** يعمل `NumberGateStream` و`NumericVerifier` على فحص الأرقام أثناء البث الحي (`SSE`) ومنع تمرير أي رقم غير مسند إلى مصدر أو عملية حسابية معتمدة.
- **الحاسبة الحتمية والاستعلام المقروء فقط:** تُنفَّذ العمليات الحسابية عبر أداة حتمية منفصلة، مع دعم استعلامات `SQL` للقراءة فقط المعزولة حسب المستأجر، ومسار مخصّص لجرد المستندات المصرّح بها.
- **حماية البيانات الشخصية (`PII`):** فحص وتنقيح البيانات الحساسة ضمن مسار المعالجة والوكيل.

### الحوكمة، التدقيق، والميزانيات
- **اعتماد الإجراءات البشرية (`HITL`):** مسار ذرّي لاعتماد أو رفض الإجراءات الحساسة قبل تنفيذها، مع تزامن فوري عبر `Redis Pub/Sub`.
- **سجل تدقيق بسلسلة تجزئة (`Hash Chain`):** تسجيل متسلسل محصّن بتجزئة تشفيرية لكل حدث وتكلفة، مع نقطة فحص مستقلة (`GET /v1/audit/verify`) للتحقق من سلامة السلسلة بالكامل.
- **إدارة الميزانيات والتوجيه السيادي:** حجوزات ميزانية ذرّية بمهلة انتهاء (`TTL`)، وتحديد معدل مشترك حسب المستأجر، وتوجيه مرن للمهام بين المزوّدين، وتشفير مفاتيح المزوّدين بـ `AES-256-GCM` مع حماية `SSRF` وتدوير مفتاح التشفير الرئيسي (`KEK`).

### الواجهة الثنائية اللغة ولوحة الإدارة
- **واجهة مؤسسية متكاملة (`RTL/LTR`):** تدعم العربية والإنجليزية بهوية «وصول» البصرية المعتمدة، مع تبديل فوري بين الوضع الداكن والفاتح، وسجل محادثات مستمر، وبث حي للإجابات، وعرض المصادر المعتمدة، ورفع المستندات وإدارتها.
- **تصدير تقارير أوفلاين:** تصدير إجابات المحادثات والتقارير محلياً بصيغتي `PDF` (عبر `WeasyPrint` بدعم كامل للعربية) و`Excel` (`.xlsx`).
- **لوحة الإدارة:** إدارة مزوّدي الذكاء الاصطناعي، وتوجيه النماذج حسب المهمة، ومراقبة مؤشرات الميزانية، وفحص سلامة سجل التدقيق.

---

## 2. البنية المعمارية وأوضاع التشغيل

تعتمد المنصة على `FastAPI` و`PostgreSQL 16` (`pgvector`) و`Redis 7` وواجهة `TypeScript + Vite`، مع شبكة داخلية معزولة (`internal: true`) لا تسمح بأي خروج شبكي افتراضياً.

### أوضاع Docker Compose
| الوضع (`--profile`) | الخدمات | الشبكات | الاستخدام |
| :--- | :--- | :--- | :--- |
| `sovereign-lite` | `postgres`، `redis`، `api`، `frontend` | `internal` | تشغيل خفيف على المعالج المركزي فقط (`4` خدمات) |
| `enterprise-full` | `postgres`، `redis`، `keycloak`، `langfuse`، `api`، `frontend`، `nginx` | `internal` للجميع + `edge` لـ `nginx` وحدها | تشغيل مؤسسي كامل مع بوابة `TLS 1.3` ومصادقة `OIDC` وتتبع `Langfuse` (`7` خدمات) |
| `gpu-local` | `postgres`، `redis`، `api`، `frontend`، `vllm`، `ocr-local`، `reranker-local` | `internal` | استضافة محلية كاملة للنماذج وOCR وإعادة الترتيب على GPU معزول (`7` خدمات) |

### ملفات Compose المتاحة
- [`docker-compose.yml`](docker-compose.yml): التعريف الأساسي لجميع الأوضاع والشبكة الداخلية المعزولة.
- [`docker-compose.egress.yml`](docker-compose.egress.yml): طبقة اختيارية للوضع المقيّد بالخروج (`restricted` / `egypt_sovereign`) عبر شبكة خارجية محكومة بجدار ناري (`EGRESS_NETWORK_NAME`).
- [`docker-compose.local.yml`](docker-compose.local.yml): طبقة محلية لربط منافذ `api` و`frontend` على المضيف المحلي (`127.0.0.1`).

---

## 3. هيكل المستودع

```text
sovereign-ai-platform/
├── backend/
│   ├── app.py                 # تطبيق FastAPI، البث SSE، المحادثات، التصدير، والصلاحيات
│   ├── pg_state.py            # مستودعات PostgreSQL وتطبيق الترحيلات
│   ├── security_boot.py       # حارس الإقلاع (Fail-Fast) وتنقيح الأسرار
│   ├── agents/                # المخطط الحتمي، PII، HITL، السرد، وتصدير PDF/Excel
│   ├── audit/                 # محرك سجل التدقيق
│   ├── auth/                  # مصادقة OIDC / JWT ووضع العرض المحلي
│   ├── common/                # عميل Redis، مزامنة Pub/Sub، ومحدّد المعدل المشترك
│   ├── db/                    # مستودعات Audit وBudget وHITL وConversations وProviders
│   ├── gateway/               # بوابة النماذج، تشفير AES-256-GCM، سياسة السيادة، وحماية SSRF
│   ├── rag/                   # التطبيع العربي، Pre-Retrieval ACL، OCR، التقطيع، Reranker، وpgvector
│   ├── verification/          # حارس البث الرقمي NumberGateStream وNumericVerifier
│   └── tests/                 # اختبارات الوحدة، الأمن، التكامل، والواجهات
├── frontend/                  # واجهة TypeScript + Vite (RTL/LTR، الوضع الداكن/الفاتح، لوحة الإدارة)
├── contracts/                 # العقود المرجعية المجمّدة (openapi.yaml، db_schema.sql)
├── infra/
│   ├── .env.example           # قالب المتغيرات البيئية الآمن (infra/.env مستثنى من Git)
│   ├── keycloak/              # إعدادات Realm (realm-prod.json افتراضياً وrealm-dev.json للتطوير)
│   ├── migrations/            # الترحيلات التسلسلية المتكررة 001..010
│   ├── nginx/nginx.conf       # بوابة الحافة TLS 1.3 وترويسات الأمان وحدود المعدل
│   └── postgres/              # تهيئة قواعد البيانات المؤسسية
├── security/                  # ضوابط السيادة والأمان (GUARDRAILS.md، zero_egress.py)
├── scripts/                   # أدوات التحقق والصيانة (validate_compose، check_repo_hygiene، rotate_kek، gen_dev_certs، build_release_archive)
└── docs/                      # الأدلة التشغيلية والأمنية (التشغيل الإنتاجي، الخروج الشبكي، TLS، وتدوير KEK)
```

---

## 4. دليل التشغيل السريع والتحقق

> **`infra/.env` هو ملف الإعداد المحلي الوحيد لـ Docker Compose وهو مستثنى من Git.** ابدأ دائماً بنسخ القالب الآمن [`infra/.env.example`](infra/.env.example) وتعبئة القيم محلياً.

### 1) تجهيز البيئة والتحقق البنيوي
```bash
cp infra/.env.example infra/.env
chmod 600 infra/.env   # اضبط كلمات المرور وPROVIDER_KEY_ENC_KEY محلياً

# لتوليد شهادات TLS للتطوير المحلي عند استخدام enterprise-full
sh scripts/gen_dev_certs.sh

# التحقق من سلامة ملفات Compose ونظافة المستودع
python scripts/validate_compose.py
python scripts/check_repo_hygiene.py
```

### 2) تشغيل المنصة
```bash
# وضع sovereign-lite (CPU فقط، معزول داخل الشبكة الداخلية)
docker compose --env-file infra/.env --profile sovereign-lite up -d --build

# وضع sovereign-lite مع ربط المنافذ المحلية (127.0.0.1:8420 و127.0.0.1:8080)
docker compose --env-file infra/.env \
  -f docker-compose.yml -f docker-compose.local.yml \
  --profile sovereign-lite up -d --build

# وضع enterprise-full (مع Keycloak وLangfuse وNginx TLS)
DEPLOYMENT_PROFILE=enterprise-full APP_ENV=production \
  docker compose --env-file infra/.env --profile enterprise-full up -d --build

# وضع الخروج المقيّد (يتطلب شبكة خارجية محكومة بجدار ناري على TCP/443)
EGRESS_MODE=restricted docker compose --env-file infra/.env \
  -f docker-compose.yml -f docker-compose.egress.yml \
  --profile enterprise-full up -d --build

# وضع gpu-local (يتطلب أوزان النماذج المحلية داخل ./models)
docker compose --env-file infra/.env --profile gpu-local up -d
```

> **الفصل بين وضع العرض المحلي والنشر الإنتاجي:**
> - **وضع العرض المحلي (للتطوير والتجربة فقط):** يعتمد على `DEMO_AUTH_ENABLED=true` وتمرير هوية المستخدم عبر ترويسة `x-demo-user`.
> - **النشر الإنتاجي:** يتطلب ضبط `APP_ENV=production` و`DEMO_AUTH_ENABLED=false` وتفعيل المصادقة عبر `OIDC` مع استخدام ملف الإعداد الافتراضي `KEYCLOAK_REALM_FILE=realm-prod.json`.

### 3) التحقق من الحالة التشغيلية
عند التشغيل المحلي باستخدام طبقة `-f docker-compose.local.yml` (التي تربط المنفذين `127.0.0.1:8420` و`127.0.0.1:8080`):
```bash
# فحص صحة الخدمة الخلفية
curl -sf http://127.0.0.1:8420/healthz

# فحص استجابة الواجهة
curl -sfI http://127.0.0.1:8080/

# فحص سلامة سلسلة التجزئة لسجل التدقيق (في وضع العرض المحلي عبر x-demo-user، أو برمز Bearer صالح في الإنتاج)
curl -sf -H "x-demo-user: auditor" http://127.0.0.1:8420/v1/audit/verify
```

### 4) بناء الواجهة والاختبارات الأوفلاين
```bash
# فحص الأنواع وبناء الواجهة
cd frontend && npm ci && npm run build

# بناء صورة الخدمة الخلفية قبل تشغيل حزمة الاختبارات المعزولة
docker compose --env-file infra/.env --profile sovereign-lite build api

# تشغيل حزمة الاختبارات الأوفلاين المعزولة شبكياً
docker run --rm --network none -v "$(pwd):/workspace" -w /workspace \
  -e PYTHONPATH=/workspace sovereign-ai-api \
  python -m pytest -m "not live" \
    --ignore=backend/tests/integration \
    --ignore=backend/tests/e2e/test_api_flows.py \
    --ignore=backend/tests/e2e/test_v1_endpoints.py \
    --ignore=backend/tests/agents/test_state_reload_unit.py \
    -k "not test_api_validation_error_and_401_do_not_echo_secret and not test_app_startup_ok_in_development"
```

---

## 5. مراجع تشغيلية وأمنية
- [`docs/PRODUCTION_OPERATIONS_GUIDE.md`](docs/PRODUCTION_OPERATIONS_GUIDE.md): دليل التشغيل الإنتاجي، الترحيلات، النسخ الاحتياطي، واستكشاف الأعطال.
- [`docs/SECRETS_AND_KEK_ROTATION.md`](docs/SECRETS_AND_KEK_ROTATION.md): سياسة الأسرار وتدوير مفتاح التشفير الرئيسي عبر `scripts/rotate_kek.py`.
- [`docs/EGRESS_ALLOWLIST.md`](docs/EGRESS_ALLOWLIST.md): أوضاع الخروج الشبكي (`air_gapped` / `restricted` / `egypt_sovereign`) وقائمة المضيفين المسموح بها.
- [`docs/EDGE_NGINX_TLS.md`](docs/EDGE_NGINX_TLS.md): إعدادات `TLS 1.3` وترويسات الأمان عند الحافة `Nginx`.
- [`docs/LOCAL_RUNBOOK.md`](docs/LOCAL_RUNBOOK.md): دليل التشغيل المحلي مع أو بدون Docker.
- [`security/GUARDRAILS.md`](security/GUARDRAILS.md): ضوابط السيادة، `SSRF`، `ACL`، `PII`، `HITL`، وسجل التدقيق.
- [`contracts/openapi.yaml`](contracts/openapi.yaml) و[`contracts/db_schema.sql`](contracts/db_schema.sql): العقود المرجعية المجمّدة للواجهة البرمجية وقاعدة البيانات.
