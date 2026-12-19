# وصول | Wosol AI — منصة الذكاء الاصطناعي المؤسسية

> **وصول** مساعد مؤسسي عربي: يسأل الموظف مستندات إدارته ويحصل على إجابة موثّقة
> بمصادرها، مع اعتماد بشري للإجراءات الحساسة وسجل تدقيق قابل للفحص.
> `SovereignEG` و`vLLM` مزوّدان للنماذج فقط — لا هوية للمنصة.
> **المرحلة الحالية: v1.0.0-rc1 — كل الوكلاء سلّموا، والدمج تم بمراجعة Agent 00.**
> 107 اختباراً آلياً ناجحاً · Golden Set 50 سؤالاً (100% استرجاع، 0 تسريب صلاحيات) · تقرير التوقيع: `docs/SIGN_OFF.md`
> B2B AI agent platform for Arabic documents — sovereign, on-prem/air-gapped, model-agnostic.

## 1. ابدأ من هنا
| الملف | الغرض |
| :--- | :--- |
| `docs/ROLE_SPLIT.md` | **تقسيم الأدوار الرسمي** + RACI + المراحل + بروتوكول التسليم + تعريف "منتهٍ" |
| `docs/RISK_REGISTER.md` | المخاطر الهندسية وقرارات التصميم (ADR) + حدود بيئة التنفيذ |
| `contracts/db_schema.sql` | العقد الكامل لقاعدة البيانات (PostgreSQL + pgvector) — **مُجمّد** |
| `contracts/openapi.yaml` | العقد الكامل للـ API (OpenAPI 3.1) — **مُجمّد** |
| `security/GUARDRAILS.md` | مصفوفة السيادة، SSRF، ACL، PII، HITL، وسجل التدقيق + قائمة الرفض التلقائي |
| `security/zero_egress.py` | اختبار air-gapped وقياس مضيفي egress المقيّد؛ سياسة الجدار الناري في `docs/EGRESS_ALLOWLIST.md` |
| `docker-compose.yml` | `sovereign-lite`, `enterprise-full` (CPU), و`gpu-local`; egress اختياري عبر override |
| `infra/nginx/nginx.conf` | TLS 1.3 فقط + Rate limit لكل مستأجر + ترويسات أمان |
| `handoffs/` | تقارير التسليم لكل وكيل (JSON Schema + مثال Agent 02) |

## 2. هيكل المستودع
```
wosol-ai-platform/
├── contracts/            # 👑 Agent 00 — عقود مجمّدة
├── security/             # 👑 00 + 🛡️ 01
├── infra/                # 🛡️ Agent 01 (compose helpers, nginx, keycloak, seed.sql)
├── backend/
│   ├── app.py            # 👑 تجميع FastAPI (12 مساراً موثّقاً)
│   ├── web/index.html    # 🎨 Agent 05 — واجهة عربية RTL بلا موارد خارجية
│   ├── gateway/          # 🔌 Agent 02 — policy · crypto · ssrf · engine
│   ├── rag/              # 📄 Agent 03 — arabic_normalize · chunker · acl · parsers · ports · pipeline
│   ├── agents/           # 🧠 Agent 04 — pii · tools/calc · graph
│   ├── audit/            # 🔍 Agent 06 — hash_chain
│   └── tests/            # 🔍 107 اختباراً (unit + E2E + اختراق صلاحيات)
├── frontend/             # 🎨 Agent 05
├── golden_set/           # 🔍 50 سؤالاً + REPORT.md + المستندات المرجعية
├── handoffs/             # 7 تقارير تسليم + JSON Schema
└── docs/SIGN_OFF.md      # 👑 تقرير التوقيع النهائي + Veto Log
```

## 3. التشغيل والحالة
```bash
# 1) تشغيل المنصة محلياً (بلا Docker) — API + واجهة عربية RTL
test -f infra/.env || cp infra/.env.example infra/.env
chmod 600 infra/.env  # املأ القيم في infra/.env دون استبدال ملف موجود
(cd backend && pip install -r requirements.txt)
(
  cd backend
  set -a; . ../infra/.env; set +a
  python3 -m uvicorn app:app --host 0.0.0.0 --port 8420
)
#    ← افتح http://localhost:8420  (بدّل الهوية من الشريط الجانبي لرؤية عزل الصلاحيات)

# 2) الاختبارات (107)
(cd backend && python3 -m pytest tests -q)

# 3) تقييم Golden Set
(cd backend && python3 ../golden_set/build_golden_set.py)

# Docker: infra/.env هو مصدر الإعداد الوحيد لـ Compose
test -f infra/.env || cp infra/.env.example infra/.env
chmod 600 infra/.env  # املأ القيم في infra/.env دون استبدال ملف موجود
docker compose --env-file infra/.env --profile sovereign-lite up -d --build

# enterprise-full في التطوير فقط: عيّن KEYCLOAK_REALM_FILE=realm-dev.json
# وDEPLOYMENT_PROFILE=enterprise-full في عملية Compose؛ الإنتاج يستخدم realm-prod.json.
KEYCLOAK_REALM_FILE=realm-dev.json DEPLOYMENT_PROFILE=enterprise-full \\
  docker compose --env-file infra/.env --profile enterprise-full up -d --build
# gpu-local يتطلب NVIDIA GPU وأوزاناً في ./models؛ لا يدخل GPU ضمن enterprise-full
docker compose --env-file infra/.env --profile gpu-local up -d
```

## 4. حالة المراحل
| المرحلة | الحالة | المخرجات |
| :--- | :-: | :--- |
| **P0** العقود | ✅ | `contracts/openapi.yaml`, `contracts/db_schema.sql`, GUARDRAILS, ROLE_SPLIT, RISK_REGISTER |
| **P1** البنية والبوابة | ✅ | AES-256-GCM, SSRF guard, محرك توجيه سيادي, Nginx TLS1.3, offline bundle, zero-egress |
| **P2** المعرفة والذكاء | ✅ | تطبيع عربي + تجذير, تجزئة واعية بالمواد, ACL قبل الاسترجاع, PII مصرية, حساب Decimal sandbox, SSE |
| **P3** الواجهة والتدقيق | ✅ | واجهة RTL (5 شاشات), سلسلة تدقيق SHA-256, Golden Set 50 سؤالاً, E2E |
| **P4** التكامل | ✅ | 5 فروع مدموجة بمراجعة, 7 تقارير Handoff, `docs/SIGN_OFF.md` |

**الفروع:** `feat/infra-v1`, `feat/gateway-v1`, `feat/rag-v1`, `feat/agents-v1`, `feat/qa-v1` — كلها مدموجة في `main` بعد اجتياز Handoff.

## 5. مبادئ لا تُخترق
1. لا بيانات تخرج من النطاق المسموح — هندسياً، لا بالوعود.
2. لا مزوّد واحد يُحتكر: كل شيء عبر OpenAI-Compatible Gateway.
3. العربية أولاً، لا كترجمة لاحقة.
4. الأرقام تُحسب بأداة حتمية، والصلاحيات تُفلتر قبل الاسترجاع.
5. سجل تدقيق سلسلة تجزئة لا يقبل التعديل — حتى من داخل التطبيق.
