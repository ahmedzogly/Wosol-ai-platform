# دليل التشغيل المحلي — وصول | Wosol AI

**الإصدار:** `v1.0.0-final` · **آخر تحديث:** 2026-12-10

هذا الدليل يشرح تشغيل المنصة بالكامل على جهاز واحد (حاسوب محمول أو خادم صغير)
دون أي اتصال بالإنترنت، ثم تشغيلها عبر Docker، ثم ربطها بمزوّد سيادي حقيقي.

---

## 0) الطريق السريع (أمر واحد)

```bash
git clone <repo> wosol-ai-platform && cd wosol-ai-platform
bash scripts/local_quickstart.sh
```

السكربت يطلب منك أربعة قرارات فقط (كلمة مرور القاعدة، نموذج التضمين، وهكذا)،
ثم:

1. ينشئ `infra/.env` بصلاحيات `600` ومفاتيح مولَّدة عشوائياً (لا سرّ مكتوب في الكود)، بما فيها مفاتيح مشروع Langfuse وأسرار تشغيله دون طباعتها.
2. يشغّل PostgreSQL محلياً على `127.0.0.1:55432` ويطبّق المخطط والترحيلات والبذور.
3. يرفع الواجهة البرمجية على `http://localhost:8420`.
4. يفتح بناء الواجهة العربية على `http://localhost:4173`.
5. يفحص `/healthz` و`/v1/admin/providers` و**CORS** من أصل الواجهة.
6. يطبع العناوين وأمر بوابة الجودة.

وضع بلا أسئلة (مناسب للسكربتات):

```bash
bash scripts/local_quickstart.sh --yes --no-frontend
```

---

## 1) المتطلبات

| المكوّن | الإصدار | ملاحظات |
|---|---|---|
| Python | 3.12+ | `fastapi`, `psycopg`, `pypdf`, `python-docx`, `openpyxl` |
| PostgreSQL | 16 + امتداد `vector` (pgvector) | يثبّته `scripts/pg_dev.sh` محلياً |
| Node.js | 20+ | لبناء الواجهة فقط (ليست لازمة للتشغيل) |
| Docker + Compose | اختياري | لمسارات الحاويات الثلاثة |

> **لا حاجة إلى GPU** لكل ما عدا نموذج vLLM المحلي. الباقي يعمل على CPU.

---

## 2) التشغيل بلا Docker (موصى به للتطوير والعرض)

### 2.1 البيئة

```bash
python3 -m pip install -r backend/requirements.txt
```

### 2.2 قاعدة البيانات

```bash
bash scripts/pg_dev.sh                 # ينشئ عنقوداً على 127.0.0.1:55432 + البذور
psql postgresql://postgres@127.0.0.1:55432/sovereign -c "select count(*) from documents;"
```

### 2.3 الواجهة البرمجية

```bash
cd backend
set -a; . ../infra/.env; set +a        # infra/.env هو مصدر البيئة الوحيد
python3 -m uvicorn app:app --host 0.0.0.0 --port 8420
```

فحص سريع:

```bash
curl -s http://localhost:8420/healthz
# {"status":"ok","version":"1.0.0","egress_mode":"air_gapped"}
```

### 2.4 الواجهة العربية

```bash
cd frontend
npm ci
npm run build                          # tsc --noEmit + vite build
API_INTERNAL_URL=http://127.0.0.1:8420 npx vite preview --host 0.0.0.0 --port 4173
```

افتح `http://localhost:4173`. تبديل الهوية من الشريط العلوي
(موارد بشرية / مالية / قانوني / مدير النظام) — هذا **وضع تطوير فقط**
يعتمد ترويسة `X-Demo-User`، ويُرفض كلياً حين `APP_ENV=production`.

### 2.5 الاختبارات وبوابات الجودة

```bash
# الاختبارات (لاحظ قاعدة _test — إلزامية للحماية من مسح بيانات العرض)
cd backend
DATABASE_DSN=postgresql://postgres@127.0.0.1:55432/sovereign_test python3 -m pytest

# بوابة الدخان — بلا إنترنت
DATABASE_DSN=postgresql://postgres@127.0.0.1:55432/sovereign_test \
  python3 golden_set/runner_rc2a.py --gate smoke-offline

# بوابة golden-live — تحتاج مفتاح SovereignEG من البيئة
SOVEREIGNEG_API_KEY=... DATABASE_DSN=postgresql://postgres@127.0.0.1:55432/sovereign \
  python3 golden_set/runner_rc2a.py --gate golden-live
```

---

## 3) التشغيل بـ Docker (ثلاثة أوضاع)

```bash
test -f infra/.env || cp infra/.env.example infra/.env
chmod 600 infra/.env     # املأ القيم دون استبدال ملف موجود
python3 scripts/validate_compose.py  # تدقيق بنية الملف قبل التشغيل
```

| الوضع | الخدمات | الاستخدام | الموارد |
|---|---|---|---|
| `sovereign-lite` | postgres · redis · api · frontend | مكتب صغير، عرض محلي، CI | CPU فقط |
| `enterprise-full` | postgres · redis · keycloak · langfuse · api · frontend · nginx | هوية OIDC وتتبّع | CPU فقط (7 خدمات) |
| `gpu-local` | sovereign-lite + vllm | نموذج محلي معزول شبكياً | GPU 24GB+ |

```bash
docker compose --env-file infra/.env --profile sovereign-lite up -d --build
# للتطوير: KEYCLOAK_REALM_FILE=realm-dev.json DEPLOYMENT_PROFILE=enterprise-full
KEYCLOAK_REALM_FILE=realm-dev.json DEPLOYMENT_PROFILE=enterprise-full \\
  docker compose --env-file infra/.env --profile enterprise-full up -d --build
# الإنتاج يستخدم realm-prod.json (الافتراضي) ولا يسمح بملف realm-dev.json.
DEPLOYMENT_PROFILE=enterprise-full APP_ENV=production \\
  docker compose --env-file infra/.env --profile enterprise-full up -d --build
docker compose --env-file infra/.env --profile gpu-local up -d --build
```

العناوين: الواجهة `http://localhost:8080` · الـ API `http://localhost:8420` ·
واجهة Langfuse `http://localhost:3001` (كلها loopback، قابلة للتغيير عبر متغيرات المنافذ).

عند الإقلاع النظيف، ينشئ PostgreSQL قاعدتي `keycloak` و`langfuse` من
`infra/postgres/00_enterprise_databases.sql` قبل بقية التهيئة. للـ volume الموجود
مسبقاً، أعد تشغيل الخطوة الآمنة والمتكررة قبل تشغيل خدمات Enterprise:

```bash
bash scripts/ensure_enterprise_databases.sh
```

Keycloak يعمل بأمر الإنتاج `start` خلف TLS الذي ينهيه Nginx، ويعلن العنوان
`KEYCLOAK_PUBLIC_URL` مع المسار `/auth`. ربط LDAP/Active Directory اختياري:
بعد إقلاع Keycloak، اضبط User Federation من لوحة الإدارة (LDAP URL/TLS، bind DN
وكلمة مروره من secret store، وuser/group mappers) ثم اختبر الاتصال والمزامنة؛ لا
تُضمّن بيانات bind أو شهادات خاصة في Compose أو Git.

**قاعدة الشبكة:** كل الخدمات على شبكة `internal` الموسومة `internal: true`
(zero-egress) افتراضياً. `restricted` و`egypt_sovereign` فقط يستخدمان
`docker-compose.egress.yml` مع شبكة خارجية محكومة بجدار ناري؛ راجع
[`docs/EGRESS_ALLOWLIST.md`](EGRESS_ALLOWLIST.md). لا تستخدم override في `air_gapped`.
لا تنشر خدمة `vllm` منفذاً على المضيف، وتعمل بـ`HF_HUB_OFFLINE=1` — الأوزان
تُوضع مسبقاً في `models/`؛ `enterprise-full` لا يحتوي خدمات GPU.

**RTL والتصدير:** صورة الـ API تحتوي حزم Pango/Cairo وخطوط DejaVu اللازمة
لـ WeasyPrint، لذا يعمل تصدير PDF العربي داخل الحاوية كما يعمل محلياً.

---

## 4) متغيرات البيئة المهمة

| المتغير | الافتراضي | الأثر |
|---|---|---|
| `APP_ENV` | `development` | `production` يمنع وضع العرض ويفرض `OIDC_ISSUER` عند تعطيل العرض؛ كما يمنع realm التطوير |
| `DEPLOYMENT_PROFILE` | `sovereign-lite` | اضبطه إلى `enterprise-full` حتى يرفض حارس الإقلاع غياب `OIDC_ISSUER` |
| `KEYCLOAK_REALM_FILE` | `realm-prod.json` | اختر `realm-dev.json` للتطوير فقط؛ يرفض Keycloak هذا الملف عند `APP_ENV=production` |
| `DEMO_AUTH_ENABLED` | `false` في Compose | يمكن للـ quickstart تفعيله للتطوير فقط؛ يفشل الإقلاع في الإنتاج |
| `CORS_ORIGINS` | localhost فقط | **لا `*`**؛ أضف أصل الواجهة الحقيقي |
| `EGRESS_MODE` | `air_gapped` | `air_gapped` بلا شبكة egress؛ `restricted` و`egypt_sovereign` يتطلبان override وشبكة خارجية محكومة، انظر `docs/EGRESS_ALLOWLIST.md` |
| `EMBEDDING_MODEL` / `EMBEDDING_DIM` | `embeddinggemma-300m` / `768` | `BGE-M3` = 1024. خلط الفهرسين يُرفض بـ `EMBEDDING_MODEL_MISMATCH` |
| `PROVIDER_KEY_ENC_KEY` | — | 32 بايت base64 لتشفير مفاتيح المزوّدين (AES-256-GCM) |
| `OIDC_ISSUER` / `OIDC_JWKS_URL` | فارغ | مطلوبان لوضع `enterprise-full` أو الإنتاج مع تعطيل المصادقة التجريبية |
| `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` | مولّدان في quickstart | الاثنان معاً = تفعيل التتبّع؛ غياب أحدهما يجعل API tracer no-op ولا يمنع الإقلاع |
| `LANGFUSE_NEXTAUTH_SECRET` / `LANGFUSE_SALT` / `LANGFUSE_ENCRYPTION_KEY` | مولّدة في quickstart | مفاتيح تشغيل Langfuse v2؛ استخدم قيماً مستقلة لكل بيئة |
| `LANGFUSE_HOST_PORT` | `3001` | واجهة Langfuse محصورة على loopback |
| `EGRESS_ALLOWLIST` | القائمة في `docs/EGRESS_ALLOWLIST.md` | FQDNs مفصولة بفواصل؛ السماح الخارجي TCP/443 فقط عبر firewall |
| `KEYCLOAK_PUBLIC_URL` | `https://localhost:8443/auth` | عنوان HTTPS الخارجي الذي يعلنه Keycloak خلف Nginx |

إجراء تدوير KEK الآمن (بما في ذلك `--dry-run`، صلاحيات الملفات، وتسليم تنفيذ
التدوير الحي للمالك) في [`docs/SECRETS_AND_KEK_ROTATION.md`](SECRETS_AND_KEK_ROTATION.md).

---

## 5) استكشاف الأخطاء

| العرض | السبب المرجّح | الحل |
|---|---|---|
| `CORS preflight أعاد 400` | أصل الواجهة غير مسجّل | أضفه إلى `CORS_ORIGINS` في `infra/.env` ثم أعد تشغيل الـ API |
| الواجهة تعرض «تعذّر الاتصال بالخادم» | `vite preview` بلا وكيل | شغّله عبر `npm run build` + `vite preview` (يحمل `API_INTERNAL_URL`) |
| `/v1/admin/providers` يعيد 403 | الهوية الحالية ليست مديراً | اختر «مدير النظام / مراجع» |
| `400 صيغة غير مدعومة` | امتداد غير مدرج | المدعوم: `pdf` (نصي) `docx` `xlsx` `csv` `txt` |
| مستند PDF مرفوض | مشفّر أو ممسوح ضوئياً | احفظه نصياً أو نفّذ OCR خارجياً قبل الرفع |
| `AdminShutdown` في الاختبارات | تشغيل على قاعدة العرض | استخدم دائماً `sovereign_test` |
| تراجع الأفعال بعد تعديل | خادم uvicorn قديم | أعد تشغيل الـ API بعد أي تعديل كود |

**السجلات:** `.quickstart/api.log` و`.quickstart/frontend.log` و`.quickstart/quickstart-<ts>.log`.

---

## 6) بعد التشغيل: مسارات العرض

1. **مساحة العمل:** اسأل «ما مدة إجازة الوضع؟» → إجابة بمقتطفات حرفية ومصادر قابلة للفتح، ثم «تنزيل Excel / PDF».
2. **الرفع:** ارفع ملفاً بوسم `hr` وتاريخ سريان → يظهر في البحث مباشرة.
3. **HITL:** «طلب موافقة تجريبي» ثم بدّل الهوية إلى مدير النظام ووافق — يُسجَّل في السلسلة.
4. **اللوحة:** اختبار اتصال المزوّد، تعطيله، ثم «التحقق من سلامة السلسلة».

---

## 7) ما لا يعمل بلا مفاتيح

| القدرة | الحالة محلياً | المطلوب |
|---|---|---|
| سرد عربي بنموذج حي | إجابة **استخراجية** من المصادر (مقصودة، لا أرقام مخترعة) | `SOVEREIGNEG_API_KEY` أو vLLM محلي |
| بوابة `golden-live` | غير منفّذة | نفس المفتاح |
| OIDC حقيقي | `X-Demo-User` للتطوير | `enterprise-full` + Keycloak أو IdP قائم |
| vLLM | معطّل | GPU + أوزان في `models/` |

هذا الفصل مقصود: كل ما سبق «يُفعَّل بوجود المفتاح» لا «يُبنى من جديد».
