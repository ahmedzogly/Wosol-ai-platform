# Sovereign B2B AI Agent Platform — منصة الوكلاء السيادية
> **المرحلة الحالية: P0 مكتملة — التأسيس والعقود جاهزة.**
> B2B AI agent platform for Arabic documents — sovereign, on-prem/air-gapped, model-agnostic.

## 1. ابدأ من هنا
| الملف | الغرض |
| :--- | :--- |
| `docs/ROLE_SPLIT.md` | **تقسيم الأدوار الرسمي** + RACI + المراحل + بروتوكول التسليم + تعريف "منتهٍ" |
| `docs/RISK_REGISTER.md` | المخاطر الهندسية وقرارات التصميم (ADR) + حدود بيئة التنفيذ |
| `contracts/db_schema.sql` | العقد الكامل لقاعدة البيانات (PostgreSQL + pgvector) — **مُجمّد** |
| `contracts/openapi.yaml` | العقد الكامل للـ API (OpenAPI 3.1) — **مُجمّد** |
| `security/GUARDRAILS.md` | مصفوفة السيادة، SSRF، ACL، PII، HITL، وسجل التدقيق + قائمة الرفض التلقائي |
| `security/zero_egress.py` | أداة إثبات عزل الشبكة في وضع air-gapped |
| `docker-compose.yml` | ملفان شخصيان: `sovereign-cloud` / `air-gapped-gpu` |
| `infra/nginx/nginx.conf` | TLS 1.3 فقط + Rate limit لكل مستأجر + ترويسات أمان |
| `handoffs/` | تقارير التسليم لكل وكيل (JSON Schema + مثال Agent 02) |

## 2. هيكل المستودع
```
sovereign-ai-platform/
├── contracts/            # 👑 Agent 00 — عقود مجمّدة
├── security/             # 👑 00 + 🛡️ 01
├── infra/                # 🛡️ Agent 01 (compose helpers, nginx, keycloak, seed.sql)
├── backend/
│   ├── gateway/          # 🔌 Agent 02  (policy.py ✅ | crypto.py ⏳ | router.py ⏳)
│   ├── rag/              # 📄 Agent 03  (arabic_normalize.py ⏳ | ingest ⏳ | acl_search ⏳)
│   ├── agents/           # 🧠 Agent 04  (tools/calc ⏳ | pii ⏳ | graph ⏳)
│   ├── audit/            # 🔍 Agent 06  (hash_chain.py ✅)
│   └── tests/            # 🔍 Agent 06 + كل وكيل
├── frontend/             # 🎨 Agent 05
├── golden_set/           # 🔍 Agent 06 — 50 سؤالاً عربياً
└── handoffs/             # بروتوكول التسليم
```

## 3. التشغيل والحالة
```bash
# اختبارات المرحلة الحالية (بلا Docker، بلا شبكة)
cd backend && python3 -m pytest tests -q      # ✅ 18 passed

# حزمة الإنتاج (تحتاج Docker + سيرفر GPU للوضع المحلي)
cp infra/.env.example infra/.env   # ثم املأ الأسرار
docker compose --profile sovereign-cloud up -d
docker compose --profile air-gapped-gpu up -d    # يتطلب NVIDIA GPU + أوزان في ./models
```

## 4. حالة المراحل
- ✅ **P0 — العقود والتأسيس** (Agent 00): `openapi.yaml`، `db_schema.sql`، GUARDRAILS، تقسيم الأدوار، المخاطر، structure.
- ✅ **P1 جزئياً** (Agent 02): `gateway/policy.py` — محرك السياسة السيادية + 12 اختباراً تثبت منع الـ fallback إلى السحابة.
- ✅ **P3 جزئياً** (Agent 06): `audit/hash_chain.py` — سلسلة تجزئة SHA-256 + 6 اختبارات تثبت كشف التلاعب.
- ⏳ **التالي:** `gateway/crypto.py` + `ssrf guard` + `router.py` (Agent 02) ∥ `infra/offline_bundle.sh` (Agent 01).

## 5. مبادئ لا تُخترق
1. لا بيانات تخرج من النطاق المسموح — هندسياً، لا بالوعود.
2. لا مزوّد واحد يُحتكر: كل شيء عبر OpenAI-Compatible Gateway.
3. العربية أولاً، لا كترجمة لاحقة.
4. الأرقام تُحسب بأداة حتمية، والصلاحيات تُفلتر قبل الاسترجاع.
5. سجل تدقيق سلسلة تجزئة لا يقبل التعديل — حتى من داخل التطبيق.
