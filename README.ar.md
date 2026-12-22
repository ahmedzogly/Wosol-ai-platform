<div align="center" dir="rtl">

<img src="docs/assets/brand/wosol-logo.jpg" alt="شعار منصة وصول" width="220" />

# وصول | Wosol AI — منصة الذكاء الاصطناعي المؤسسية السيادية

**منصة ذكاء اصطناعي مؤسسية سيادية للاستعلام الآمن والموثّق عن المستندات والبيانات الداخلية — مع عزل الصلاحيات قبل الاسترجاع، وحارس بث رقمي فوري، واعتماد بشري للإجراءات الحساسة، وسجل تدقيق بسلسلة تجزئة غير قابل للتلاعب.**

<p>
  <a href="README.ar.md"><strong>العربية</strong></a>
  &nbsp;·&nbsp;
  <a href="README.md">English</a>
</p>

<p dir="ltr">
  <a href="https://github.com/ahmedzogly/Wosol-ai-platform/actions/workflows/ci.yml">
    <img src="https://github.com/ahmedzogly/Wosol-ai-platform/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI" />
  </a>
  <a href="LICENSE">
    <img src="https://img.shields.io/badge/License-Source--Available_Evaluation-0EA5E9?style=flat-square" alt="License" />
  </a>
  <img src="https://img.shields.io/badge/Air--Gapped-Ready-10B981?style=flat-square&logo=shield&logoColor=white" alt="Air-Gapped Ready" />
  <img src="https://img.shields.io/badge/ACL-Pre--Retrieval_Enforced-0284C7?style=flat-square&logo=lock&logoColor=white" alt="Pre-Retrieval ACL" />
  <img src="https://img.shields.io/badge/Audit-SHA--256_Hash_Chain-6366F1?style=flat-square&logo=checkmarx&logoColor=white" alt="Hash-Chained Audit" />
  <img src="https://img.shields.io/badge/UI-Arabic_%26_English_(RTL%2FLTR)-14B8A6?style=flat-square" alt="Bilingual RTL/LTR" />
</p>

<p dir="ltr">
  <img src="https://img.shields.io/badge/Python-3.12-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.12" />
  <img src="https://img.shields.io/badge/FastAPI-009688?style=for-the-badge&logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/PostgreSQL_16-pgvector-4169E1?style=for-the-badge&logo=postgresql&logoColor=white" alt="PostgreSQL 16 + pgvector" />
  <img src="https://img.shields.io/badge/Redis-7-DC382D?style=for-the-badge&logo=redis&logoColor=white" alt="Redis 7" />
  <img src="https://img.shields.io/badge/TypeScript-3178C6?style=for-the-badge&logo=typescript&logoColor=white" alt="TypeScript" />
  <img src="https://img.shields.io/badge/Vite-646CFF?style=for-the-badge&logo=vite&logoColor=white" alt="Vite" />
  <img src="https://img.shields.io/badge/Docker-Compose-2496ED?style=for-the-badge&logo=docker&logoColor=white" alt="Docker Compose" />
  <img src="https://img.shields.io/badge/Nginx-TLS_1.3-009639?style=for-the-badge&logo=nginx&logoColor=white" alt="Nginx TLS 1.3" />
  <img src="https://img.shields.io/badge/Keycloak-OIDC-4D4D4D?style=for-the-badge&logo=keycloak&logoColor=white" alt="Keycloak OIDC" />
</p>

<br />

<img src="docs/assets/brand/wosol-hero-banner.jpg" alt="بانر البنية المعمارية وحراس الأمان لمنصة وصول" width="100%" />

<br />

<p>
  <a href="#1-القدرات-والمزايا-الرئيسية">القدرات</a>
  &nbsp;·&nbsp;
  <a href="#2-لقطات-الشاشة">لقطات الشاشة</a>
  &nbsp;·&nbsp;
  <a href="#3-البنية-المعمارية-وأوضاع-التشغيل">المعمارية</a>
  &nbsp;·&nbsp;
  <a href="#4-هيكل-المستودع">الهيكل</a>
  &nbsp;·&nbsp;
  <a href="#5-دليل-التشغيل-السريع-والتحقق">التشغيل السريع</a>
  &nbsp;·&nbsp;
  <a href="#6-مراجع-تشغيلية-وأمنية">المراجع</a>
</p>

</div>

---

<div dir="rtl">

**وصول (Wosol AI)** منصة ذكاء اصطناعي مؤسسية سيادية تُمكّن الفرق والإدارات من الاستعلام الآمن عن المستندات والبيانات الداخلية والحصول على إجابات موثّقة بمصادرها، مع عزل صارم للصلاحيات والمستأجرين، والتحقق الحتمي من الأرقام، واعتماد بشري للإجراءات الحساسة، وسجل تدقيق غير قابل للتلاعب.

تعمل المنصة عبر بوابة نماذج متوافقة مع معيار `OpenAI-Compatible` دون التقيد بمزوّد واحد، سواء عبر مزوّدات سيادية معتمدة أو عبر نماذج مستضافة محلياً بالكامل (`vLLM`).

---

## 1. القدرات والمزايا الرئيسية

| المجال | ما تقدّمه المنصة |
| :--- | :--- |
| **البحث والاسترجاع الهجين وOCR المحلي** | يجمع بين البحث المتجهي (`pgvector` بأبعاد `768`) والبحث المعجمي مع تطبيع لغوي للعربية ودعم الاستعلامات العربية والإنجليزية. يستوعب ملفات `PDF` و`DOCX` و`XLSX` و`XLS` و`CSV` و`TSV` و`TXT` و`MD` مع ترقيم الصفحات والأقسام، ومحرّك OCR محلي (`Tesseract ara+eng` على CPU افتراضياً أو `PaddleOCR` على GPU)، وإعادة ترتيب (`Reranking`). |
| **العزل الصارم وحوكمة المستندات** | يطبّق `Pre-Retrieval ACL` داخل استعلام قاعدة البيانات حسب المستأجر والأقسام والأدوار قبل وصول أي مقطع إلى النموذج. يدعم تواريخ السريان وإدارة دورة حياة المستندات (إعادة فهرسة، أرشفة، حذف) مع عزل دور المدقق (`auditor`) عن محتوى الإدارات. |
| **الدقة الرقمية والوكلاء الحتميون** | يعمل `NumberGateStream` و`NumericVerifier` على فحص الأرقام أثناء البث الحي (`SSE`) ومنع تمرير أي رقم غير مسند. يشمل حاسبة حتمية، واستعلامات `SQL` للقراءة فقط معزولة حسب المستأجر، وحماية البيانات الشخصية (`PII`)، ومسار جرد المستندات الحتمي (`DOC_INVENTORY`) باللغة العربية والإنجليزية والعامية. |
| **الحوكمة والتدقيق والميزانيات** | مسار اعتماد بشري ذرّي (`HITL`) متزامن عبر `Redis Pub/Sub`، وسجل تدقيق بسلسلة تجزئة تشفيرية (`Hash Chain`) قابل للفحص عبر `GET /v1/audit/verify`، وحجوزات ميزانية ذرّية بمهلة (`TTL`)، ومحدّد معدل مشترك حسب المستأجر، وتوجيه مرن للمهام، وتشفير مفاتيح المزوّدين بـ `AES-256-GCM`، وحماية `SSRF`، وتدوير `KEK`، ومهلة محادثة مستقلة `CHAT_TIMEOUT_S` مع إعادة محاولة واحدة عند `HTTP 429` قبل بدء البث. |
| **الواجهة الثنائية اللغة والتصدير الأوفلاين** | واجهة عربية/إنجليزية (`RTL/LTR`) بالوضعين الداكن والفاتح، وسجل محادثات مستمر، وبث حي `SSE`، ودرج المصادر المعتمدة، وإدارة المستندات، ولوحة الإدارة (المزوّدون، التوجيه، الميزانية، سلامة السجل)، وتصدير أوفلاين بصيغتي `PDF` (`WeasyPrint` بدعم كامل للعربية) و`Excel` (`.xlsx`). |

---

## 2. لقطات الشاشة

### مساحة العمل والاسترجاع العابر للغات

| محادثة موثّقة عابرة للغات (الوضع الداكن) | إجابة عربية موثّقة وملخص منظّم |
| :---: | :---: |
| <img src="docs/assets/screenshots/01-workspace-crosslingual-dark.jpg" alt="مساحة العمل للاسترجاع العابر للغات" width="100%" /><br /><sub>سؤال بالإنجليزية وإجابة عربية موثّقة بالمصادر ولوحة اعتماد الإجراء</sub> | <img src="docs/assets/screenshots/03-grounded-arabic-qa-dark.jpg" alt="إجابة عربية موثقة ومتحقق منها رقميا" width="100%" /><br /><sub>بث حي متحقق رقمياً مع عرض عدد المصادر والتكلفة والنموذج</sub> |

### الصدق الرقمي وOCR التلقائي

| الصدق الرقمي — رفض التخمين عند نقص الرقم | رفع المستندات وتنبيهات جودة OCR التلقائي |
| :---: | :---: |
| <img src="docs/assets/screenshots/06-numeric-honesty-dark.jpg" alt="الصدق الرقمي ورفض اختراع الأرقام" width="100%" /><br /><sub>تمييز واضح بين بيانات القطاعات المتوفرة والرقم الإجمالي غير المذكور</sub> | <img src="docs/assets/screenshots/04-chat-ocr-upload-dark.jpg" alt="رفع ملف PDF وإعادة القراءة التلقائية عبر OCR" width="100%" /><br /><sub>رصد تلف طبقة النص العربي وإعادة القراءة تلقائياً عبر OCR المحلي</sub> |

### لوحة الإدارة (الوضع الفاتح) وإدارة المستندات

| لوحة الإدارة والميزانية والمزوّدون (الوضع الفاتح) | دورة حياة المستندات والمصادر المعتمدة |
| :---: | :---: |
| <img src="docs/assets/screenshots/08-admin-dashboard-light.png" alt="لوحة الإدارة ومزودو الذكاء الاصطناعي في الوضع الفاتح" width="100%" /><br /><sub>مؤشر الميزانية الشهرية وبطاقات الأداء وإدارة المزوّدين حسب مستوى السيادة</sub> | <img src="docs/assets/screenshots/07-documents-and-sources-dark.png" alt="إدارة المستندات والمصادر المعتمدة" width="100%" /><br /><sub>إعادة فهرسة وأرشفة وحذف مع عرض وسوم الصلاحية ورقم الصفحة</sub> |

<details>
<summary><strong>لقطات إضافية (اختيار الهوية ونموذج رفع المستندات)</strong></summary>
<br />

| منتقي الهويات والأدوار (وضع العرض المحلي) | نموذج رفع المستندات وتاريخ المحادثات |
| :---: | :---: |
| <img src="docs/assets/screenshots/02-rbac-role-picker-dark.jpg" alt="منتقي الأدوار والهويات" width="100%" /><br /><sub>أدوار معزولة حسب القسم: موارد بشرية، مالية، قانوني، مدير النظام، مراجع الامتثال</sub> | <img src="docs/assets/screenshots/05-document-upload-dark.jpg" alt="نموذج رفع المستندات وتحديد الأقسام" width="100%" /><br /><sub>إلزام تحديد الأقسام المصرّح لها وتاريخ السريان مع سجل المحادثات</sub> |

</details>

---

## 3. البنية المعمارية وأوضاع التشغيل

تعتمد المنصة على `FastAPI` و`PostgreSQL 16` (`pgvector`) و`Redis 7` وواجهة `TypeScript + Vite` داخل شبكة Docker داخلية معزولة (`internal: true`) لا تسمح بأي خروج شبكي افتراضياً.

| الوضع (`--profile`) | الخدمات | الشبكات | الاستخدام |
| :--- | :--- | :--- | :--- |
| `sovereign-lite` | `postgres`، `redis`، `api`، `frontend` | `internal` | تشغيل خفيف على المعالج المركزي فقط (`4` خدمات) |
| `enterprise-full` | `postgres`، `redis`، `keycloak`، `langfuse`، `api`، `frontend`، `nginx` | `internal` للجميع + `edge` لـ `nginx` وحدها | تشغيل مؤسسي كامل مع بوابة `TLS 1.3` ومصادقة `OIDC` وتتبع `Langfuse` (`7` خدمات) |
| `gpu-local` | `postgres`، `redis`، `api`، `frontend`، `vllm`، `ocr-local`، `reranker-local` | `internal` | استضافة محلية كاملة للنماذج وOCR وإعادة الترتيب على GPU معزول (`7` خدمات) |

### ملفات Compose المتاحة
- [`docker-compose.yml`](docker-compose.yml): التعريف الأساسي لجميع الأوضاع والشبكة الداخلية المعزولة.
- [`docker-compose.egress.yml`](docker-compose.egress.yml): طبقة اختيارية للوضع المقيّد بالخروج (`restricted` / `egypt_sovereign`) عبر شبكة خارجية محكومة بجدار ناري (`EGRESS_NETWORK_NAME`).
- [`docker-compose.local.yml`](docker-compose.local.yml): طبقة محلية لربط منافذ `api` و`frontend` على المضيف المحلي (`127.0.0.1:8420` و`127.0.0.1:8080`).

---

## 4. هيكل المستودع

</div>

```text
sovereign-ai-platform/
├── backend/
│   ├── app.py                 # تطبيق FastAPI، البث SSE، المحادثات، التصدير، والصلاحيات
│   ├── pg_state.py            # مستودعات PostgreSQL وتطبيق الترحيلات
│   ├── security_boot.py       # حارس الإقلاع (Fail-Fast) وتنقيح الأسرار
│   ├── agents/                # المخطط الحتمي، DOC_INVENTORY، PII، HITL، وتصدير PDF/Excel
│   ├── audit/                 # محرك سجل التدقيق
│   ├── auth/                  # مصادقة OIDC / JWT ووضع العرض المحلي
│   ├── common/                # عميل Redis، مزامنة Pub/Sub، ومحدّد المعدل المشترك
│   ├── db/                    # مستودعات Audit وBudget وHITL وConversations وProviders
│   ├── gateway/               # بوابة النماذج، AES-256-GCM، SSRF، المهل، وإعادة المحاولة
│   ├── rag/                   # التطبيع العربي، Pre-Retrieval ACL، OCR، التقطيع، Reranker، وpgvector
│   ├── verification/          # حارس البث الرقمي NumberGateStream وNumericVerifier
│   └── tests/                 # اختبارات الوحدة، الأمن، التكامل، والواجهات
├── frontend/                  # واجهة TypeScript + Vite (RTL/LTR، الداكن/الفاتح، لوحة الإدارة)
├── contracts/                 # العقود المرجعية المجمّدة (openapi.yaml، db_schema.sql)
├── infra/
│   ├── .env.example           # قالب المتغيرات البيئية الآمن (infra/.env مستثنى من Git)
│   ├── keycloak/              # إعدادات Realm (realm-prod.json افتراضياً وrealm-dev.json للتطوير)
│   ├── migrations/            # الترحيلات التسلسلية المتكررة 001..010
│   ├── nginx/nginx.conf       # بوابة الحافة TLS 1.3 وترويسات الأمان وحدود المعدل
│   └── postgres/              # تهيئة قواعد البيانات المؤسسية
├── security/                  # ضوابط السيادة والأمان (GUARDRAILS.md، zero_egress.py)
├── scripts/                   # أدوات التحقق والصيانة (validate_compose، check_repo_hygiene، rotate_kek، gen_dev_certs، build_release_archive)
└── docs/                      # الأدلة التشغيلية والأمنية وأصول الهوية ولقطات الشاشة
```

<div dir="rtl">

---

## 5. دليل التشغيل السريع والتحقق

> **`infra/.env` هو ملف الإعداد المحلي الوحيد لـ Docker Compose وهو مستثنى من Git.** ابدأ دائماً بنسخ القالب الآمن [`infra/.env.example`](infra/.env.example) وتعبئة القيم محلياً.

### 1) تجهيز البيئة والتحقق البنيوي
</div>

```bash
cp infra/.env.example infra/.env
chmod 600 infra/.env   # اضبط كلمات المرور وPROVIDER_KEY_ENC_KEY محلياً

# لتوليد شهادات TLS للتطوير المحلي عند استخدام enterprise-full
sh scripts/gen_dev_certs.sh

# التحقق من سلامة ملفات Compose ونظافة المستودع
python scripts/validate_compose.py
python scripts/check_repo_hygiene.py
```

<div dir="rtl">

### 2) تشغيل المنصة
</div>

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

<div dir="rtl">

> **الفصل بين وضع العرض المحلي والنشر الإنتاجي:**
> - **وضع العرض المحلي (للتطوير والتجربة فقط):** يعتمد على `DEMO_AUTH_ENABLED=true` وتمرير هوية المستخدم عبر ترويسة `x-demo-user`.
> - **النشر الإنتاجي:** يتطلب ضبط `APP_ENV=production` و`DEMO_AUTH_ENABLED=false` وتفعيل المصادقة عبر `OIDC` مع استخدام ملف الإعداد الافتراضي `KEYCLOAK_REALM_FILE=realm-prod.json`.

### 3) التحقق من الحالة التشغيلية
عند التشغيل المحلي باستخدام طبقة `-f docker-compose.local.yml` (التي تربط المنفذين `127.0.0.1:8420` و`127.0.0.1:8080`):
</div>

```bash
# فحص صحة الخدمة الخلفية
curl -sf http://127.0.0.1:8420/healthz

# فحص استجابة الواجهة
curl -sfI http://127.0.0.1:8080/

# فحص سلامة سلسلة التجزئة لسجل التدقيق (x-demo-user في وضع العرض المحلي، أو رمز Bearer صالح في الإنتاج)
curl -sf -H "x-demo-user: auditor" http://127.0.0.1:8420/v1/audit/verify
```

<div dir="rtl">

### 4) بناء الواجهة والاختبارات الأوفلاين
</div>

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

<div dir="rtl">

---

## 6. مراجع تشغيلية وأمنية
- [`docs/PRODUCTION_OPERATIONS_GUIDE.md`](docs/PRODUCTION_OPERATIONS_GUIDE.md): دليل التشغيل الإنتاجي، الترحيلات، النسخ الاحتياطي، واستكشاف الأعطال.
- [`docs/SECRETS_AND_KEK_ROTATION.md`](docs/SECRETS_AND_KEK_ROTATION.md): سياسة الأسرار وتدوير مفتاح التشفير الرئيسي عبر `scripts/rotate_kek.py`.
- [`docs/EGRESS_ALLOWLIST.md`](docs/EGRESS_ALLOWLIST.md): أوضاع الخروج الشبكي (`air_gapped` / `restricted` / `egypt_sovereign`) وقائمة المضيفين المسموح بها.
- [`docs/EDGE_NGINX_TLS.md`](docs/EDGE_NGINX_TLS.md): إعدادات `TLS 1.3` وترويسات الأمان عند الحافة `Nginx`.
- [`docs/LOCAL_RUNBOOK.md`](docs/LOCAL_RUNBOOK.md): دليل التشغيل المحلي مع أو بدون Docker.
- [`security/GUARDRAILS.md`](security/GUARDRAILS.md): ضوابط السيادة، `SSRF`، `ACL`، `PII`، `HITL`، وسجل التدقيق.
- [`contracts/openapi.yaml`](contracts/openapi.yaml) و[`contracts/db_schema.sql`](contracts/db_schema.sql): العقود المرجعية المجمّدة للواجهة البرمجية وقاعدة البيانات.

---

## الترخيص
مرخّص بموجب **رخصة التقييم المتاحة المصدر لمنصة وصول** — راجع [`LICENSE`](LICENSE) للشروط الكاملة للاستخدام الشخصي والتقييمي والترخيص التجاري.

</div>
