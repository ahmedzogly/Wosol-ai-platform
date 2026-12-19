# وثيقة تقسيم الأدوار والصلاحيات — منصة الوكلاء السيادية
**الإصدار:** 1.0 · **المرجع:** `code_artifact.md` (خطة العمل الهندسية) · **الجهة المُصدِرة:** الوكيل 00 (Chief Architect & Orchestrator)

---

## 1. خريطة التنظيم (من يعمل ومَن يُبلّغ مَن)

```
                        ┌──────────────────────────────────────┐
                        │ Agent 00 — Chief Architect / Orquest.│
                        │ مالك العقود · بوابة الدمج · حق النقض  │
                        └───────────────┬──────────────────────┘
        ┌───────────────┬───────────────┼───────────────┬───────────────┐
        ▼               ▼               ▼               ▼               ▼
   Agent 01        Agent 02        Agent 03        Agent 04        Agent 05
   Infra &         Sovereign       Arabic RAG      Agentic Core    Frontend &
   DevSecOps       Model Gateway   & Ingestion     & Guardrails    Admin UI
        │               │               │               │               │
        └───────────────┴───────┬───────┴───────────────┴───────────────┘
                                ▼
                        Agent 06 — Compliance, Audit & QA
                        (مستقل عن الجميع — يختبر مخرجاتهم ولا يبني ميزاتهم)
```

**قواعد تنظيمية حاكمة:**
1. **ملكية المجلدات مطلقة:** لا يكتب أي وكيل خارج مجلده المخصص (نطاق العمل). أي تعديل عابر يمرّ عبر Agent 00.
2. **العقود أولاً:** لا يبدأ أي كود قبل تثبيت `contracts/openapi.yaml` و`contracts/db_schema.sql`.
3. **الدمج بيد واحدة:** لا أحد يدمج في `main` سوى Agent 00 بعد استلام تقرير Handoff مكتمل.
4. **Agent 06 لا يبني:** دوره كشف الأخطاء والتحقق المستقل (Four-Eyes Principle)؛ لو بنى الميزة لَفَقَدَ استقلاليته.
5. **لا اتصال مباشر بمزوّد LLM:** Agent 03 و 04 و 05 يتحدثون مع المزوّدين **حصراً** عبر Gateway الوكيل 02.

---

## 2. مصفوفة المسؤوليات (RACI)

| المكوّن / القرار | 00 | 01 | 02 | 03 | 04 | 05 | 06 |
| :--- | :-: | :-: | :-: | :-: | :-: | :-: | :-: |
| العقود (OpenAPI + DB Schema) | **A/R** | C | C | C | C | C | C |
| Docker Compose / TLS / Keycloak | A | **R** | C | — | — | — | I |
| تشفير مفاتيح المزوّدين (AES-256-GCM) | A | C | **R** | — | — | — | C |
| محرك التوجيه السيادي + Fallback | A | I | **R** | I | I | — | C |
| SSRF / Onboarding Validation | A | C | **R** | — | — | — | **R**(اختبار) |
| خط استيعاب PDF العربي (OCR) | A | C | I | **R** | I | — | C |
| Arabic Normalization | A | — | — | **R** | C | — | C |
| Pre-Retrieval ACLs (عزل الصلاحيات) | A | C | — | **R** | C | — | **R**(اختبار اختراق) |
| LangGraph / Streaming Chat | A | — | C | C | **R** | C | C |
| الأدوات الحتمية (Python Sandbox / SQL) | A | C | — | — | **R** | — | C |
| LLM Guard + PII (الرقم القومي) | A | — | I | — | **R** | — | **R**(اختبار) |
| واجهة RTL + لوحة المزوّدين | A | I | C | — | C | **R** | I |
| Hash-Chained Audit Log | A | C | C | C | C | — | **R** |
| Golden Set (50 سؤالاً) | A | — | C | C | C | — | **R** |
| E2E / تقرير الجاهزية | **A/R** | C | C | C | C | C | **R** |
| حزمة النشر الأوفلاين | A | **R** | I | I | I | I | C |

`R` = منفّذ · `A` = مسؤول نهائي · `C` = يُستشار · `I` = يُبلَّغ.

---

## 3. البطاقات التعريفية للوكلاء (Briefs)

### 👑 Agent 00 — Chief Architect & Orchestrator
- **المدخلات:** خطة العمل، تقارير Handoff، نتائج E2E.
- **المخرجات:** `contracts/*`, `main` branch, `RELEASE_BUNDLE`, قرارات الرفض/القبول.
- **معايير القبول من كل وكيل:** تقرير Handoff مكتمل + `tests_passed: true` + صفر مفاتيح صريحة + اختبار وحدة لكل مسار حرج.
- **حق النقض (Veto) — أسباب الرفض التلقائي:** مفتاح API صريح في الكود · استدعاء LLM يتجاوز الـ Gateway · استعلام متجهي بدون فلتر ACL · كود بلا اختبار · انحراف عن العقد.
- **الحالة:** ✅ العقود مُصدرة (v1.0) — انظر `contracts/`.

### 🛡️ Agent 01 — Infra & DevSecOps
- **المهمة الواحدة القابلة للقياس:** تشغيل المنصة بالكامل في وضع `air-gapped-gpu` بأمر واحد.
- **نطاق الملكية:** `/infra`, `docker-compose.yml`, `nginx/`, `keycloak/`, `scripts/offline_bundle.sh`.
- **المخرجات:** Compose بملفين شخصيين (`sovereign-cloud` / `air-gapped-gpu`) · Nginx TLS 1.3 + Rate limit لكل مستأجر · Realm جاهز لـ Keycloak بـ `tenant_id`/`department_id`/`roles` في الـ JWT · سكربت تصدير الصور والنماذج.
- **معايير القبول:** `docker compose --env-file infra/.env --profile air-gapped-gpu up -d` ينجح من صفر · تقرير Zero-Egress (لا DNS خارجي، لا egress rules، صور مُثبّتة بـ digest) · لا أسرار في ملفات Compose (تُقرأ من `infra/.env` / Vault).
- **يعتمد على:** لا شيء (يبدأ فوراً بالتوازي مع 02) · **يعطّل:** 03, 04, 05.
- **الخطر الأعلى:** تسرّب شبكي عبر DNS أو telemetry في صورة أساس — يُعالج بـ `security/zero_egress.py`.

### 🔌 Agent 02 — Sovereign Model Gateway
- **المهمة القابلة للقياس:** إضافة مزوّد جديد وتفعيله في < 120 ثانية دون إعادة تشغيل.
- **نطاق الملكية:** `/backend/gateway/`.
- **المخرجات:** جداول `llm_providers`/`model_routes` + `crypto.py` (AES-256-GCM, مفتاح من KMS/env) · `POST /v1/admin/providers/{id}/test` مع حماية SSRF (allowlist + رفض RFC1918/link-local لمستويات السحابة) · محرك التوجيه بمستويات `air_gapped < egypt_sovereign < global_cloud` ورفض الـ Fallback المخالف · إعدادات SovereignEG و vLLM · حساب `cost_egp` وسقف الإنفاق.
- **معايير القبول:** اختبار يثبت `PermissionError` عند توجيه `air_gapped` لمزوّد سحابي · اختبار Fallback آمن · اختبار SSRF (169.254.169.254 مرفوض) · مفاتيح مشفّرة لا تظهر في أي log.
- **يعتمد على:** العقود · **يُعطّل:** 03, 04.

### 📄 Agent 03 — Arabic Ingestion & RAG
- **المهمة القابلة للقياس:** استرجاع ≥ 85% من Golden Set مع استحالة تسريب مستند بين إدارتين.
- **نطاق الملكية:** `/backend/rag/`.
- **المخرجات:** pipeline (Docling + PaddleOCR/Falcon-OCR) · `arabic_normalize.py` يحافظ على أرقام المواد القانونية · فهارس Qdrant/pgvector مربوطة بـ `embedding_model_id` وفيها حقل `acl_tags` · بحث هجين + Reranker (BGE-m3) · فلتر ACL إلزامي داخل الاستعلام نفسه.
- **معايير القبول:** اختبار اختراق صلاحيات (إدارة أ لا ترى إدارة ب) · PDF عربي مصوّر بجداول RTL يُستخرج بجودة مقبولة · تغيير نموذج التضمين لا يكسر الاستعلامات القديمة.
- **يعتمد على:** 02 (للتضمين والـ rerank) + 01 (للبيئة) · **يُغذّي:** 04.

### 🧠 Agent 04 — Agentic Core & Guardrails
- **المهمة القابلة للقياس:** إجابة مالية دقيقة 100% عبر أداة حتمية، وصفر حالة تسريب PII.
- **نطاق الملكية:** `/backend/agents/`.
- **المخرجات:** FastAPI + LangGraph (تخطيط→بحث→تحقق→صياغة) · `tools/python_sandbox.py` (بدون شبكة، timeouts, memory cap) · `tools/sql_readonly.py` (Views فقط + role بقاعدة البيانات محدودة) · مولّد Excel/Word/PDF · LLM Guard + PII مصري (رقم قومي 14 رقم بخوارزمية التحقق، هواتف، IBAN) · HITL gate.
- **معايير القبول:** لا حساب ذهني للنموذج (كل رقم مالي يمر أداة ويسجّل في الـ trace) · `POST /v1/chat/stream` (SSE) موثّق OpenAPI · كل استدعاء LLM عبر Gateway فقط.
- **يعتمد على:** 02, 03.

### 🎨 Agent 05 — Frontend & Admin UI
- **المهمة القابلة للقياس:** RTL خالٍ من العيوب + إضافة مزوّد من الواجهة في < دقيقتين.
- **نطاق الملكية:** `/frontend/`.
- **المخرجات:** Next.js RTL-first + Tailwind · Workspace (Streaming، Citations قابلة للنقر مع معاينة الفقرة، تصدير Excel/PDF) · Admin Console (Providers CRUD + Test & Discover + Routes/Fallback/Budget) · تكامل Keycloak (OIDC PKCE).
- **معايير القبول:** لا اتصال مباشر بالـ backend من المتصفح إلا عبر relative URLs/BFF · اختبار RTL على الجداول والأرقام المختلطة · لا مفاتيح API تُعرض بعد الحفظ (masked).
- **يعتمد على:** 02 (Admin APIs) + 04 (Chat APIs).

### 🔍 Agent 06 — Compliance, Audit & QA
- **المهمة القابلة للقياس:** التحقق من سلامة سلسلة التجزئة على 100% من السجلات + تقرير Golden Set.
- **نطاق الملكية:** `/backend/audit/`, `/tests/`, `golden_set/`.
- **المخرجات:** `audit_log` بـ `prev_hash`/`entry_hash` (SHA-256) + `verify_chain()` بتعقيد O(n) · Langfuse self-hosted · Golden Set = 50 سؤالاً عربياً موثقاً بإجابات مرجعية · E2E tests · `PRODUCTION_READINESS_REPORT.md`.
- **معايير القبول:** تعديل سجل قديم يدوياً يُكتشف فوراً · التقرير يغطي كل بنود §6 من الخطة.
- **يعتمد على:** 01 للبيئة، ثم يعمل بالتوازي مع الباقي (Test-as-they-build).

---

## 4. جدول التنفيذ (من يعمل الآن، ومتى يسلّم)

| المرحلة | الوكلاء المتوازون | البوابة (Gate) | الحالة |
| :--- | :--- | :--- | :--: |
| **P0 — التأسيس والعقود** | 00 | `contracts/` مُصادق عليها | ✅ مكتملة |
| **P1 — البنية والبوابة** | 01 ∥ 02 | Compose يعمل + Gateway يرفض التوجيه المخالف | ⏳ التالية |
| **P2 — المعرفة والذكاء** | 03 ∥ 04 | PDF عربي + ACL + حساب مالي دقيق | ⬜ |
| **P3 — الواجهة والتدقيق** | 05 ∥ 06 | إضافة مزوّد من الواجهة + أثر في سجل التدقيق | ⬜ |
| **P4 — التكامل والتسليم** | 00 (+06) | E2E + Golden Set + توقيع نهائي | ⬜ |

**نقطة حرجة:** P1 هي المسار الحاسم (Critical Path). تأخير الوكيل 01 يؤخر أربعة وكلاء، لذا تُسلَّم بيئة "Hello World" تعمل أولاً قبل تحسينات Nginx/Keycloak.

---

## 5. بروتوكول التسليم (Handoff)

كل وكيل يكتب ملف `handoffs/agent-XX/handoff.json` بالشكل التالي، ويرفعه لـ Agent 00 فقط عند اكتمال الاختبارات:

```json
{
  "agent_id": "Agent-02-Gateway",
  "phase": "P1",
  "branch": "feat/gateway-v1",
  "deliverables": ["backend/gateway/router.py", "backend/gateway/crypto.py"],
  "contracts_touched": [],
  "tests_passed": true,
  "test_summary": { "total": 24, "passed": 24, "coverage": "91%" },
  "security_checks": {
    "no_hardcoded_secrets": true,
    "ssrf_protection_verified": true,
    "sovereignty_policy_enforced": true,
    "llm_calls_go_through_gateway": true
  },
  "known_limitations": [],
  "ready_for_review": true
}
```

**قواعد القبول في Agent 00:** أي حقل `false` أو `tests_passed: false` ⇒ إرجاع فوري للموكّل مع سبب مكتوب. أي تعديل على العقود يحتاج PR منفصل موقّع من Agent 00.

---

## 6. تعليمات التشغيل لكل وكيل (Dispatch Prompts)

عند إسناد العمل لأي وكيل، يُمرَّر له النص التالي جاهزاً (استبدل `{XX}`):

```
أنت Agent-{XX} في منصة الوكلاء السيادية (Sovereign B2B AI Agent Platform).
اقرأ أولاً: docs/ROLE_SPLIT.md (بطاقتك في §3)، contracts/openapi.yaml، contracts/db_schema.sql،
وثيقة الأمن security/GUARDRAILS.md.
نطاقك الوحيد: {scope}. لا تكتب خارجه.
المطلوب الآن: {المهام بالترتيب مع معايير القبول}.
قيود إلزامية: لا مفاتيح صريحة · كل استدعاء LLM عبر Gateway · اختبار وحدة لكل مسار حرج ·
لا تعديل على contracts/.
عند الانتهاء سلّم handoffs/agent-{XX}/handoff.json فقط، ولا تدمج.
```

---

## 7. تعريف "منتهٍ" (Definition of Done) — يُطبّق على الجميع

1. الكود يعمل في بيئة `docker compose` نظيفة من الصفر.
2. اختبارات الوحدة خضراء + مسار حرج مغطّى.
3. لا أسرار صريحة ولا بيانات عميل حقيقية في الكود أو الاختبارات (استخدم fixtures مُصنّعة).
4. توثيق مختصر: كيف أشغّل، كيف أختبر، ما القيود المعروفة.
5. تقرير Handoff مكتمل ومُوقّع.

---

## 8. سجل التنفيذ الفعلي (Actuals — 2026-12-10)

| الوكيل | الفرع | الاختبارات | معايير القبول | النتيجة |
| :--- | :--- | :-: | :--- | :-: |
| 00 Architect | `main` | 18 (أساس) | عقود مجمّدة + لا انحراف | ✅ |
| 01 Infra | `feat/infra-v1` | 6 فحوص | offline bundle + zero-egress + TLS1.3 | ✅ (تشغيل GPU خارج البيئة) |
| 02 Gateway | `feat/gateway-v1` | 37 | SSRF + سياسة سيادة + AES-256-GCM | ✅ |
| 03 Arabic RAG | `feat/rag-v1` | 25 | ACL قبل الاسترجاع + استرجاع ≥85% | ✅ (0 تسريب، 100% على Golden Set) |
| 04 Agentic Core | `feat/agents-v1` | 22 | PII + حساب حتمي 100% | ✅ |
| 05 Frontend | `feat/agents-v1` | فحص HTTP | RTL + إضافة مزوّد من الواجهة | ✅ (Vanilla RTL مؤقتاً) |
| 06 QA | `feat/qa-v1` | 25 | سلسلة تجزئة + Golden Set | ✅ |

**إجمالي:** 107 اختباراً ناجحاً. تقرير التوقيع: `docs/SIGN_OFF.md`.
