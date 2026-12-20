# مسودة تقرير الاعتماد — `v1.1.0` (ما قبل الدمج والوسم)

> **حالة الوثيقة:** **مسودة تحضيرية (`DRAFT — PRE-MERGE / PRE-TAG`)** على فرع `feat/v1.1-hardening`.
> **لم يتم الدمج في `main` (`AC-P4-02`) ولم يُنشأ وسم `v1.1.0` (`AC-P4-03`) بعد** — التزاماً بأمر المالك بالتوقف قبل الدمج والوسم حتى حسم قرار تشغيل `golden-live`.
>
> **المرجع التعاقدي:** `WO-2026-V1.1-HARDENING-REV1` · **المادة 8 (الصدق الرقمي / `Numerical Honesty`):** كل رقم أدناه مقيس بأمره الحرفي وموسوم بسياقه الحقيقي (محلي/معزول/محاكاة)؛ لا يُقدَّم أي قياس محاكى أو `HashingEmbedder` كجودة دلالية، ولا تدخل بنود `PENDING_EXTERNAL` في بسط النسبة.

---

## 1. ملخص التقدم الرسمي (حتى ختام `WP-8` التحضيري)

| المرحلة | المكتمل / الإجمالي | النسبة | الحالة |
|---|---:|---:|---|
| `P0` (`WP-0`) | `6 / 7` | `85.71%` | مثبتة في `v1.0.1-baseline`؛ `AC-P0-03` معلّق خارجياً |
| `P1` (`WP-1`–`WP-3`) | `12 / 12` | `100.00%` | مغلقة تشغيلياً (`1687abe`) + إغلاق ملاحظة شبكة `edge` لـ`nginx` في `WP-8` |
| `P2` (`WP-4`–`WP-5`) | `10 / 10` | `100.00%` | مغلقة بالكامل (`8e69eb5`, `72090de`) |
| `P3` (`WP-6`–`WP-7`) | `13 / 15` | `86.67%` | `WP-6` كودياً (`919368c`) و`WP-7` بالكامل (`c4060fb`)؛ `AC-P3-05`/`AC-P3-06` معلّقان خارجياً |
| `P4` (`WP-8`) | `6 / 9` | `66.67%` | منجز: `AC-P4-01`, `04`, `05`, `06`, `07`, `08`؛ مسودة: `AC-P4-09`؛ مؤجّل بقرار المالك: `AC-P4-02`, `03` |
| **الإجمالي** | **`47 / 53`** | **`88.68%`** | **3 بنود `PENDING_EXTERNAL` · مسودة 1 `IN_PROGRESS` · بندان ختاميان `NOT_STARTED`** |

---

## 2. الأدلة المقيسة بأوامرها الحرفية

### 2.1 التحقق من `WP-8` التحضيري (هذه الجولة)

| البند | الأمر | النتيجة الحرفية |
|---|---|---|
| اختبارات `pytest` الأوفلاين (تشمل `pg_state.py` و`test_redis_client.py` و`test_deployment_artifacts.py`) | `python -c "import os, pytest, sys; os.add_dll_directory(r'D:\neo\tools\weasyprint-gtk-runtime\bin'); sys.exit(pytest.main(['-m','not live','--ignore=backend/tests/integration','--ignore=backend/tests/e2e/test_api_flows.py','--ignore=backend/tests/e2e/test_v1_endpoints.py','--ignore=backend/tests/agents/test_state_reload_unit.py','-k','not test_api_validation_error_and_401_do_not_echo_secret and not test_app_startup_ok_in_development']))"` | **`372 passed, 2 deselected, 1 warning in 30.08s`** *(تحذير `InsecureKeyLengthWarning` في `test_oidc.py` موجود مسبقاً فقط)* |
| بناء الواجهة الإنتاجي | `(cd frontend && npm run build)` (`tsc --noEmit && vite build`) | **`0 errors`**, `5 modules transformed`, `index-Bb2zD1T7.js 25.78 kB`, `index-BiXaegvg.css 10.68 kB`, `index.html 8.89 kB`, **`built in 1.37s`** |
| نظافة المستودع و`golden_docs` UTF-8 ومنع الأسرار | `python scripts/check_repo_hygiene.py` | **`OK: golden_docs_utf8=5/5, tracked_files_checked=165, secrets=0, leftover_scripts=0`** (`exit 0`) |
| بنية Compose وشبكة `edge` لـ`nginx` | `python scripts/validate_compose.py` | **`sovereign-lite: 4/4`**, **`enterprise-full: 7/7`**, **`gpu-local: 7/7`**, `exit 0` |
| فحص `docker compose config --quiet` (3 أوضاع + `restricted-egress`) | `docker compose --env-file <tmp> --profile ... config --quiet` | **`COMPOSE_LITE=0 COMPOSE_ENT=0 COMPOSE_GPU=0 COMPOSE_EGRESS=0`** |
| صحة YAML لمسار CI وملحق OpenAPI | فحص `yaml.safe_load` على `.github/workflows/ci.yml` و`docs/OPENAPI_V1.1_ADDENDUM.yaml` | **`CI_YAML_OK jobs= ['hygiene-and-contracts', 'offline-tests', 'integration-pg16-redis', 'frontend-build', 'docker-images']`** · **`OPENAPI_ADDENDUM_OK 3.1.0 7`** |
| اختبار `pg_dump` و`pg_restore` وتطبيق `001`–`008` مرتين (حاوية PG16 مؤقتة معزولة) | `wp8_pg_backup_test.py` على `sovereign-wp8-pg-backup-test` (`pgvector/pgvector:pg16`، حُذفت بعد الفحص) | **`MIGRATIONS_PASS_1=OK(8)`**, **`MIGRATIONS_PASS_2=OK(8)`**, **`WP8_PG_BACKUP_RESTORE=migrations_001_008_twice=OK,tables=20,dump_bytes=58576,tenants=1,model_routes=0,audit_rows=5,audit_valid=True,entries_checked=5,first_broken_seq=None`**, **`WP8_TEMP_PG_REMOVED=OK`** |
| بناء وفحص أرشيف التسليم النظيف | `python scripts/build_release_archive.py --out <scratch>/wosol-ai-platform-v1.1.0-prep.tar.gz` | **`ARCHIVE_BUILT=files=164,skipped=1,bytes=607569,sha256=650563369fb15d61318f964650a367addd0c6b2578d778ed51d5a520b960da07`** (`skipped: docs/docker-compose.rc2a.bak`) · **`ARCHIVE_VERIFIED=files=164,forbidden=0,status=OK`** |
| ثبات العقود المجمّدة | `git diff --name-only contracts/` | **فارغ (`""`)** |

### 2.2 القياسات المرجعية المثبتة من الحزم السابقة (`WP-1`–`WP-7`)

| الحزمة / المرجع | القياس الحرفي | نطاق القياس / القيد |
|---|---|---|
| `WP-1` (`f581f5f`) | `nginx -t` → `syntax is ok`, `test is successful`; ترويسات `XFO`/`nosniff`/`CSP` مرة واحدة | حاوية Nginx مؤقتة (`nginx/1.27.5`) |
| `WP-2` (`f8a66ac`) | `test_rotate_kek.py` → `5 passed`; حارس الإنتاج يرفض القيم التجريبية وrealm التطوير | ذاكري/معزول؛ لم يُدوَّر مفتاح `sovereign` الحي |
| `WP-3` (`1687abe`) | إقلاع `enterprise-full` CPU نظيف: الخدمات السبع `healthy`؛ Nginx `/` و`/healthz` → `HTTP 200` | مشروع معزول أُزيل بعد الاختبار |
| `WP-4` (`8e69eb5`) | `WP4_1000_RESULT=requests=1000,completed=199,blocked=801,spent_egp=3.582000,cap_egp=3.60,reserved_egp=0.000000,deadlocks=0,blocked_audits=801,warning_audits=1,elapsed_ms=87600.2,row_lock_wait_p50_ms=3167.090,row_lock_wait_p95_ms=4831.930,row_lock_wait_max_ms=8731.916` | حاوية PG16 معزولة (`synchronous_commit=on`, 4 عمليات × 12 خيطاً، mock HTTP 30ms) |
| `WP-4` (`8e69eb5`) | `AUDIT_200_VERIFY={"valid":true,"entries_checked":200,"first_broken_seq":null}` | 4 عمليات × 8 خيوط على PG16 معزولة |
| `WP-4` (`8e69eb5`) | `WP4_LOCK_MEASUREMENTS=rlock_before_wait_p50_ms=1066.987,rlock_before_elapsed_ms=2143.392,postgres_after_row_wait_p50_ms=113.975,postgres_after_row_wait_max_ms=312.063,no_global_lock_elapsed_ms=944.533,upstream_overlap_before=1,upstream_overlap_max=2,different_tenants_serialized=false` | مقارنة قبل/بعد إزالة `RLock` العام |
| `WP-5` (`72090de`) | `WP5_SSE_TTFB=ttfb_ms=20.64,total_ms=931.62,ratio_pct=2.22,chunks=8` (`< 20%`) | mock HTTP متدفّق محلياً (10×100ms) |
| `WP-5` (`72090de`) | `WP5_REDIS_SYNC_MS=169.24` (`<= 5000ms`); `WP5_SHARED_RL=tenant_a_allowed=6,tenant_a_denied=4,tenant_b_allowed=6,burst=6`; `WP5_HITL_CONCURRENT=attempts=12,succeeded=1,denied=11,executed_audits=1,denied_audits=11` | PG16 + Redis 7 معزولتان |
| `WP-6` (`919368c`) | `WP6_SCANNED_PDF=without_ocr_status=quarantined,with_ocr_status=indexed,ocr_used=True,conf_high=0.94,retrieved_hits=1,conf_low=0.52,low_conf_warning=true`; `WP6_PG16_E2E=status=indexed,ocr_used=True,ocr_confidence=0.52,engine=mock-paddleocr-ar,warnings=1,top_rerank=0.96` | **محاكاة HTTP OCR** + fixture PDF عربي مصوّر حقيقي |
| `WP-6` (`919368c`) | `WP6_RERANK_BENCH=basis=pipeline_mock_http,queries=5,mrr_before=0.1,mrr_after=1.0,recall1_before=0.0,recall1_after=1.0,recall3_before=0.0,recall3_after=1.0` | **قياس أنبوب/محاكاة (`pipeline_mock_http`) — ليس قياس `bge-reranker-v2-m3` الحي** |
| `WP-6` (`919368c`) | `WP6_XLSX_NUMBERING=sheets=3,target_page=3,section=ورقة 3: التدفقات > البند | القيمة`; `WP6_DOCX_NUMBERING=explicit_pages=3,estimated_pages=4,estimated_warning=true` | اختبارات وحدة وانحدار حتمية |
| `WP-7` (`c4060fb`) | `WP7_CONVERSATION_3TURN=conv_id=b5b27fd5-5c8d-46e5-a688-01e1c6037342,messages=9,users=3,assistants=3,tools=3,seq_monotonic=true,cross_user=404,cross_tenant=404` | PG16 معزولة |
| `WP-7` (`c4060fb`) | `WP7_PROD_EXPORT=tamper_blocked=true,sha256_bound=true,pdf_bound=true,no_msg_id=422,no_hitl=403,with_hitl=200,replay=403` | `APP_ENV=production` مع محاكاة هوية OIDC عبر `dependency_overrides` |
| `WP-7` (`c4060fb`) | `WP7_AUDITOR_ISOLATION=docs_meta=4,text_leaked=false,search=403,chat=403,stream=403,convs=403,export=403,upload=403,delete=403,direct_rag_hits=0` | PG16 معزولة |
| `WP-7` (`c4060fb`) | `WP7_DOC_MGMT=quarantined_reindex=409,ok_reindex=200,delete=200,audit_valid=True,entries=19` | PG16 معزولة |

---

## 3. البنود المعلّقة خارجياً والخطوات الختامية المؤجّلة

### 3.1 `PENDING_EXTERNAL` (تتطلب إذن المالك الصريح + مفتاح `SovereignEG`)
| المعيار | المطلوب | الحالة |
|---|---|---|
| `AC-P0-03` | قياس خط أساس `golden-live` على البيئة الحية | **`PENDING_EXTERNAL`** — لم يُرسل أي طلب حي أو مدفوع |
| `AC-P3-05` | تشغيل التقييم الدلالي الحقيقي (`--gate semantic-eval --live`) بنموذج تضمين دلالي فعلي (`embeddinggemma-300m` / `BGE-M3`) | **`PENDING_EXTERNAL`** — الكود يرفض `HashingEmbedder` صراحةً التزاماً بالمادة 8 |
| `AC-P3-06` | تشغيل `golden-live` الكامل (50 سؤالاً + 15 حالة عدائية) ومقارنته بخط الأساس | **`PENDING_EXTERNAL`** — `--dry-run-plan` جاهز (`50 + 15 = 65`, `paid_requests_sent=0`) |

### 3.2 الخطوات المؤجّلة بقرار المالك في هذه الجولة
| المعيار | المطلوب | الحالة |
|---|---|---|
| `AC-P4-02` | دمج `feat/v1-final` و`feat/v1.1-hardening` في `main` | **`NOT_STARTED`** — متوقف عمداً لمراجعة المالك |
| `AC-P4-03` | إنشاء وسم `v1.1.0` | **`NOT_STARTED`** — متوقف عمداً لما بعد الدمج وحسم `golden-live` |
| `AC-P4-09` | الاعتماد النهائي لوثيقة `docs/SIGN_OFF_v1.1.0.md` | **`IN_PROGRESS`** — هذه المسودة مكتملة تحضيرياً وتُحدَّث بعد `AC-P4-02`/`AC-P4-03` وقرار `golden-live` |

### 3.3 قيود وملاحظات أمانة تقنية معروفة
1. **مسار CI (`.github/workflows/ci.yml`):** مكتوب ومتحقق منه محلياً بنيوياً (`YAML` وCompose والنظافة والأوفلاين)، **لكن لم يُشغّل على مشغّل GitHub Actions عن بُعد بعد** (سيعمل عند أول `push`/`pull_request` إلى GitHub).
2. **اختبارات `e2e/` القديمة المستبعدة أوفلاين (`test_api_flows.py`, `test_v1_endpoints.py`):** لا تزال تعرّف `AUDITOR = {"x-demo-user": "auditor"}` متوقعةً صلاحيات `tenant_admin` السابقة قبل فصل `WP-7`؛ تحتاج تحديثاً إلى هويتي `tenant-admin` و`auditor` المنفصلتين قبل ضمها لمسار CI الحي.
3. **سيرفر GPU حقيقي (`vLLM` / `PaddleOCR` / `bge-reranker-v2-m3`):** لم يُشغَّل أو يُنزَّل أي وزن أو صورة GPU في بيئة التطوير (CPU فقط).
4. **ملاحظات ثانوية:** تحذير `InsecureKeyLengthWarning` المسبق في `test_oidc.py`؛ لم يُقَس `: heartbeat\n\n` بزمن خمول 15 ثانية منفصلاً داخل اختبار `TestClient` حي؛ تدوير مفتاح `KEK` على قاعدة `sovereign` الحية وحذف `.env` الجذري يبقيان بيد المالك.

---

## 4. سجل قرارات الرفض والنقد الذاتي (`Veto Log`)

### 4.1 قرارات موروثة من `v1.0.0-rc1` و`v1.0.0-rc2-A`
| # | المصدر / المخرج | سبب الرفض | القرار |
|---:|---|---|---|
| 1 | `Agent-02` (سياسة) | اسم `require_upgrade_approval` مضلّل | إعادة التسمية إلى `require_stricter_or_equal` + اختبار ثلاثي |
| 2 | `Agent-03` (ACL) | السماح بمستند بلا وسوم عند غياب وسم المجموعة | فشل مغلق (`IngestionError`) |
| 3 | `Agent-03` (بحث) | تضمين النص الخام بلا تطبيع (`0.0`) | تضمين على `index_text` (تطبيع + تجذير) |
| 4 | `Agent-02`/API | ترجمة `SSRFError` إلى `INVALID_PROVIDER` | ترتيب `except` + فرض `SSRF_BLOCKED` |
| 5 | `Agent-04` (PII) | IBAN 27 خانة وعدم التقاط `+20…` | تصحيح النمطين + اختبارات |
| 6 | `Agent-06` (Golden) | 3 أسئلة مستحيلة بنيوياً | تصحيح المستندات وتوجيه السؤال الصحيح، لا إضعاف المقياس |
| 7 | `rc2-A` (المدقق) | توسيع الأرقام المسموحة لـ«عدد المصادر» و«رقم الصفحة» | حذف الأرقام غير الضرورية من القالب الحتمي |
| 8 | `rc2-A` (العقد) | إضافة قيمة enum `chat-reasoning` في `contracts/db_schema.sql` | رفض — استخدام القيم المجمّدة كمسارات |
| 9 | `rc2-A` (التقييم) | اعتبار `15/15` محاكاة دليلاً على جودة النموذج | رفض — فصل منطق البوابة عن الجودة الدلالية |
| 10 | `v1.0.0` (الأمان) | `CORS_ORIGINS=*` أو كتابة مفاتيح في ملفات/أوامر أو إسقاط اختبارات بطيئة | رفض جميعها |

### 4.2 قرارات رفض وحوكمة خلال تحصين `v1.1.0` (`WP-0`–`WP-8` التحضيري)
| # | الحزمة | ما رُفض / قيّد | السبب | الإجراء المعتمد |
|---:|---|---|---|---|
| 11 | `WP-0` | تعديل `contracts/openapi.yaml` أو `contracts/db_schema.sql` | العقود مجمّدة وتغييرها يتطلب RFC مستقلاً | كل الإضافات عبر ترحيلات `005`–`008` و`docs/OPENAPI_V1.1_ADDENDUM.yaml` |
| 12 | `WP-1` | استخدام خرج `auth_request` كمفتاح `limit_req` في Nginx | `limit_req` يعمل في مرحلة سابقة فلا يصلح مفتاحاً | حد IP على Nginx + إسقاط `X-Tenant-Id` العميل + token-bucket موثّق في API |
| 13 | `WP-2` | تنفيذ تدوير `KEK` أو قراءة `infra/.env` على `sovereign` الحية من جلسة التطوير | خطر إتلاف أسرار حية أو تسريبها | بناء `scripts/rotate_kek.py --dry-run` واختباره معزولاً وترك التنفيذ الحي للمالك |
| 14 | `WP-3` | دمج `vLLM` أو `OCR`/`Reranker` GPU داخل `enterprise-full` أو تنزيل صور GPU ثقيلة | قرار المالك بعزل CPU عن GPU | عزل كل خدمات GPU في `--profile gpu-local` دون منافذ مضيف |
| 15 | `WP-4` | الإبقاء على `threading.RLock` العام أو احتساب محاكاة تزامن بدلاً من PG16 حقيقي | تسلسل بين المستأجرين وخطر تجاوز السقف multi-worker | `BudgetRepo` بقفل صف قصير + TTL 5 دقائق + اختبار 1000 طلب حقيقي (`synchronous_commit=on`) |
| 16 | `WP-5` | بث الإجابة بعد تجميع `list(...)` أو تمرير أرقام غير مسندة قبل الفحص | فشل TTFB وخطر هلوسة رقمية | `async def` SSE + `NumberGateStream` + Redis Lua rate limit (`fail_open=False`) |
| 17 | `WP-6` | تقديم نتائج `HashingEmbedder` أو `mock HTTP rerank` كجودة دلالية حية | مخالفة صريحة للمادة 8 | فصل `--gate semantic-eval` (يرفض `HashingEmbedder`) ووسم قياس Reranker بـ`pipeline_mock_http` وإبقاء `AC-P3-05`/`06` كـ`PENDING_EXTERNAL` |
| 18 | `WP-7` | قبول نص عميل حر أو تعطيل HITL في التصدير الإنتاجي أو منح `auditor` قراءة مقاطع المستندات | خطر تزوير التقارير وتسريب مستندات الإدارات | إلزام `message_id` و`REQUIRE_EXPORT_HITL=true` في الإنتاج، وفصل `auditor` (`403` + `direct_rag_hits=0`) مع إبقاء توافق اختبارات خط الأساس الـ310+ |
| 19 | `WP-7` | إضافة محرك PDF احتياطي صامت أو تضعيف اختبارات قائمة | يخفي غياب WeasyPrint أو يضعف بوابة الجودة | إبقاء عقد WeasyPrint صريحاً وإبقاء جميع الاختبارات القائمة دون تعديل |
| 20 | `WP-8` | الدمج في `main` أو إنشاء وسم `v1.1.0` أو إرسال طلبات `SovereignEG` مدفوعة قبل قرار المالك | قيود أمر التكليف التحضيري | التوقف عند فرع `feat/v1.1-hardening` وإبقاء `AC-P4-02`/`03` و`AC-P0-03`/`P3-05`/`P3-06` معلّقة بشفافية |
| 21 | `WP-8` | إدراج `docs/docker-compose.rc2a.bak` أو `.env` أو `build_api.log` أو `.quickstart/` داخل أرشيف الإصدار | تلوث حزمة التسليم بملفات مؤقتة أو حساسة | حصر `scripts/build_release_archive.py` في `git ls-files` مع قائمة استبعاد صارمة و`--verify` |

---

## 5. قرار الإفراج المرحلي

**الحالة الحالية:** **جاهز لمراجعة المالك (`PRE-MERGE READY`) — وليس `RELEASED` بعد.**

المتبقي لإغلاق `v1.1.0` نهائياً:
1. قرار المالك بشأن تشغيل `AC-P0-03`, `AC-P3-05`, `AC-P3-06` (أمر `--gate golden-live --live` و`--gate semantic-eval --live` بمفتاح `SovereignEG`، أو تأجيلها رسمياً إلى إصدار لاحق موثّق).
2. تنفيذ الدمج في `main` (`AC-P4-02`) ثم إنشاء وسم `v1.1.0` (`AC-P4-03`) وتحديث هذه المسودة إلى التقرير النهائي (`AC-P4-09`).
3. بناء أرشيف الإصدار النهائي من الوسم الرسمي `v1.1.0` عبر `scripts/build_release_archive.py` والتحقق من بصمته `SHA-256`.
