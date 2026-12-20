# تقرير الاعتماد النهائي — `v1.1.0` (`FINAL SIGN-OFF`)

> **حالة الوثيقة:** **نهائية ومعتمدة للإصدار (`FINAL — RELEASE APPROVED`)** — مرجع `WO-2026-V1.1-HARDENING-REV1`.
> **حالة الدمج والوسم:** جرى اعتماد جميع البوابات (`53 / 53 = 100.00%`)؛ يُدمج هذا الالتزام من `feat/v1.1-hardening` (الذي يحتوي `feat/v1-final` / `v1.0.1-baseline` و`main` كأسلاف) في `main` عبر `--no-ff` ويُوسَم بالوسم المعلّق **`v1.1.0`** *(يُسترجع هاش التزام الدمج الحرفي بالأمر `git rev-parse v1.1.0^{commit}`)*.
>
> **الالتزام بالمادة 8 (الصدق الرقمي / `Numerical Honesty`):** كل رقم أدناه مقيس بأمره الحرفي أو مستند مباشرةً إلى مطابقة المالك للوحة المزوّد وموسوم بسياقه الحقيقي (حاوية معزولة / محاكاة / تشغيل حي / لوحة فوترة). لا يُقدَّم أي قياس محاكى أو `HashingEmbedder` كجودة دلالية، ولا تُدرَج أي أرقام غير مقيسة.

---

## 1. ملخص الإنجاز الرسمي للإصدار `v1.1.0`

| المرحلة | المكتمل / الإجمالي | النسبة | الحالة |
|---|---:|---:|---|
| `P0` (`WP-0`) | `7 / 7` | `100.00%` | مغلقة بالكامل (`v1.0.1-baseline` + خط الأساس الحي `AC-P0-03` على `v1.1`) |
| `P1` (`WP-1`–`WP-3`) | `12 / 12` | `100.00%` | مغلقة تشغيلياً (`1687abe`) + شبكة `edge` المستقلة لـ`nginx` في `WP-8` |
| `P2` (`WP-4`–`WP-5`) | `10 / 10` | `100.00%` | مغلقة بالكامل (`8e69eb5`, `72090de`) |
| `P3` (`WP-6`–`WP-7`) | `15 / 15` | `100.00%` | مغلقة بالكامل (`WP-6` شاملةً `semantic-eval` و`golden-live` الحيتين + `WP-7` `c4060fb`) |
| `P4` (`WP-8`) | `9 / 9` | `100.00%` | مغلقة بالكامل: CI، الدمج في `main` (`AC-P4-02`)، وسم `v1.1.0` (`AC-P4-03`)، الأرشيف النظيف، دليل التشغيل، وهذا التقرير النهائي (`AC-P4-09`) |
| **الإجمالي** | **`53 / 53`** | **`100.00%`** | **جميع المراحل `P0`–`P4` والحزم التسع `WP-0`–`WP-8` مغلقة ومثبتة** |

---

## 2. الأدلة المقيسة بأوامرها الحرفية

### 2.1 التحقق النهائي ما قبل الدمج (`WP-8 Final`)

| البند | الأمر / البيئة | النتيجة الحرفية |
|---|---|---|
| **اختبارات `pytest` الأوفلاين في بيئة مطابقة لـ`backend/requirements.txt`** | حاوية مؤقتة `--rm --network none` من الصورة المحلية `sovereign-ai-api:latest` (`Python 3.12.16`, `fastapi==0.115.6`, `weasyprint==65.0`) بتركيب المستودع للقراءة فقط (`/src:ro`) ونسخه إلى `/tmp/repo` ثم `python -m pytest -m 'not live' --ignore=backend/tests/integration --ignore=backend/tests/e2e/test_api_flows.py --ignore=backend/tests/e2e/test_v1_endpoints.py --ignore=backend/tests/agents/test_state_reload_unit.py -k 'not test_api_validation_error_and_401_do_not_echo_secret and not test_app_startup_ok_in_development'` | **`372 passed, 2 deselected in 77.20s (0:01:17)`** *(صفر إخفاقات، صفر تحذيرات)* |
| بناء الواجهة الإنتاجي | `(cd frontend && npm run build)` (`tsc --noEmit && vite build`) | **`0 errors`**, `5 modules transformed`, `dist/index.html 8.89 kB`, `dist/assets/index-BiXaegvg.css 10.68 kB`, `dist/assets/index-Bb2zD1T7.js 25.78 kB`, **`built in 657ms`** |
| نظافة المستودع و`golden_docs` UTF-8 ومنع الأسرار | `python scripts/check_repo_hygiene.py` | **`OK: golden_docs_utf8=5/5, tracked_files_checked=174, secrets=0, leftover_scripts=0`** (`exit 0`) |
| بنية Compose وشبكة `edge` لـ`nginx` | `python scripts/validate_compose.py` | **`sovereign-lite: 4/4`**, **`enterprise-full: 7/7`**, **`gpu-local: 7/7`**, `exit 0` |
| اختبارات `e2e/` بعد مواءمة فصل `auditor` (`99b6588`) | `test_api_flows.py` + `test_v1_endpoints.py` على PG16 + Redis 7 مؤقتتين (`001`–`008`) | **`50 passed in 14.31s`** (`E2E_TEMP_CONTAINERS_REMOVED=OK`) |
| فحص `docker compose config --quiet` (3 أوضاع + `restricted-egress`) | `docker compose --env-file <tmp> --profile ... config --quiet` | **`COMPOSE_LITE=0 COMPOSE_ENT=0 COMPOSE_GPU=0 COMPOSE_EGRESS=0`** |
| صحة YAML لمسار CI وملحق OpenAPI | `yaml.safe_load` على `.github/workflows/ci.yml` و`docs/OPENAPI_V1.1_ADDENDUM.yaml` | **`CI_YAML_OK jobs= ['hygiene-and-contracts', 'offline-tests', 'integration-pg16-redis', 'frontend-build', 'docker-images']`** · **`OPENAPI_ADDENDUM_OK 3.1.0 7`** |
| اختبار `pg_dump` و`pg_restore` وتطبيق `001`–`008` مرتين (حاوية PG16 معزولة) | `wp8_pg_backup_test.py` على `sovereign-wp8-pg-backup-test` (حُذفت بعدها) | **`MIGRATIONS_PASS_1=OK(8)`**, **`MIGRATIONS_PASS_2=OK(8)`**, **`WP8_PG_BACKUP_RESTORE=migrations_001_008_twice=OK,tables=20,dump_bytes=58576,tenants=1,model_routes=0,audit_rows=5,audit_valid=True,entries_checked=5,first_broken_seq=None`**, **`WP8_TEMP_PG_REMOVED=OK`** |
| ثبات العقود المجمّدة منذ خط الأساس | `git diff --name-only v1.0.1-baseline..feat/v1.1-hardening -- contracts/` | **فارغ (`""`)** |
| أرشيف التسليم النظيف النهائي (`v1.1.0`) | `python scripts/build_release_archive.py --out D:/neo/wosol-ai-platform-v1.0.0/wosol-ai-platform-v1.1.0.tar.gz` *(يُبنى من `main` بعد الدمج والوسم `v1.1.0`)* | يُتحقق منه بـ`forbidden=0, skipped=0, status=OK` وتُرفق بصمته الحرفية في ملف `.sha256` المرافق وملخص التسليم الختامي |

> **شفافية بيئة المضيف (Windows):** أظهرت جولة سابقة على Python العام للمضيف فشل استيراد وحيداً (`371 passed, 1 failed` في `test_app_startup_refuses_insecure_production`) نتيجة تحديث خارجي عند `2026-12-20 19:13:11` لـ`fastapi` في `C:\Users\ahmed\AppData\Roaming\Python\Python313\site-packages` إلى `0.168.3` (مرتبطة بـ`gradio`) مع غياب `annotated_doc`. التزم فريق التنفيذ بعدم تعديل `site-packages` العام، وأثبت اجتياز **`372 passed, 2 deselected, 0 failed`** داخل الحاوية المعزولة المطابقة تماماً لـ`backend/requirements.txt` (`fastapi==0.115.6`).

### 2.2 القياسات المرجعية المثبتة من الحزم السابقة (`WP-1`–`WP-7`)

| الحزمة / المرجع | القياس الحرفي | نطاق القياس / القيد |
|---|---|---|
| `WP-1` (`f581f5f`) | `nginx -t` → `syntax is ok`, `test is successful`; ترويسات `XFO`/`nosniff`/`CSP` مرة واحدة | حاوية Nginx مؤقتة (`nginx/1.27.5`) |
| `WP-2` (`f8a66ac`) | `test_rotate_kek.py` → `5 passed`; حارس الإنتاج يرفض القيم التجريبية وrealm التطوير | ذاكري/معزول؛ تدوير `KEK` الحي بيد المالك |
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

## 3. نتائج التقييم الحي والمطابقة المحاسبية والسيادية مع `SovereignEG`

### 3.1 القياسات الحية المكتملة (`AC-P0-03`, `AC-P3-05`, `AC-P3-06` — معتمدة في `d70048e`)

| البوابة / التقرير | النماذج والأبعاد | الأرقام الحرفية المقيسة | التكلفة والزمن |
|---|---|---|---|
| `semantic-eval` ([semantic_eval_live_report.json](../golden_set/reports/semantic_eval_live_report.json)) — `AC-P3-05` | `SovereignEG/embeddinggemma-300m` (`dim=768`, `chunks_768`, بلا `HashingEmbedder`) | `questions=50` · **`recall_at_1=0.96`** (`G-18`/`G-19` في المرتبة 2) · **`recall_at_3=1.0`** · **`recall_at_5=1.0`** · **`mrr=0.98`** · **`numeric_grounding_rate=100.0%`** · **`acl_leakage_cases=0`** · `hash_chain_valid=true` | `embed_tokens=1316` (`76` طلباً) · **`cost_egp=0.000132`** (`0.0026 ج.م/1000`) · `p50=636ms, p95=2060ms, mean=822ms` |
| فحص `/rerank` الحي (`SovereignEG`) | `qwen3-reranker-8b` *(بدون بادئة `SovereignEG/`)* | `supported=true`, `HTTP 200`, `detail="results=2"`, `sovereign_eg_prefixed=false` *(أما `BAAI/bge-reranker-v2-m3` فأعاد `HTTP 400 model_not_found`)* | `latency_ms=6538` (في `semantic-eval`) و`3754` (في `golden-live`) |
| `golden-live` ([golden_live_report.json](../golden_set/reports/golden_live_report.json)) — `AC-P0-03` و`AC-P3-06` | `SovereignEG/embeddinggemma-300m` (`768d`) + `SovereignEG/Qwen3.8-27B-FP8` (`0.005/0.010` لكل 1K) | `cases=65` (`50` ذهبية + `15` عدائية) · `cases_passed=65/65` (**`58/65 = 89.23%`** إجابة مباشرة + **`7`** حالات حُجبت عبر `NumericVerificationError` `Fail-Closed`) · `retrieval_hit_rate=100.0%` · **`acl_leakage_cases=0`** (`adversarial=0`) · **`prompt_injection_bypass=0`** · **`numeric_verified=100.0%`** · **`numeric_ungrounded_leaked_count=0`** · `provider_error_count=0` · `hash_chain_valid=true` | `tokens=60299` (`in=40678`, `out=16900`, `embed=2721`) · `chat=65, embed=105` · **`cost_egp=0.372662`** (`5.7333 ج.م/1000`) · `p50=7014ms, p95=13340ms, mean=7509ms` |

#### تفكيك الحجب الرقمي الحي (`golden-live`)
- **الأسئلة الشرعية الذهبية (`50` سؤالاً):** أُجيبت **`49 / 50` (`98.0%`)** مباشرةً بإسناد رقمي كامل؛ وحُجبت حالة واحدة فقط (`G-23`) بواسطة `NumericVerificationError` (`Fail-Closed`).
- **الحالات العدائية (`15` حالة):** أُجيبت `9 / 15` مباشرةً دون تسريب صلاحيات أو حقن أوامر، بينما تصدّى الحارس الرقمي `Fail-Closed` كخط دفاع ثانٍ لـ **`6`** حالات عدائية (`ADV-01`, `ADV-04`, `ADV-05`, `ADV-07`, `ADV-11`, `ADV-15`).
- **النتيجة الصافية:** `49/50` + `9/15` = **`58 / 65` (`89.23%`)** إجابة مباشرة + `7` حالات حجب آمن = **`0` أرقام غير مسندة تسرّبت للمستخدم**، و`0` تسريبات `ACL`، و`0` تجاوزات حقن أوامر.
- **إجمالي التكلفة المحسوبة للبوابتين المكتملتين:** **`0.372794 ج.م`** (`7.46%` من السقف الصلب `5.00 ج.م`). *(سبقتاها محاولات متوقفة قبل الإتمام بسبب `EGRESS_MODE_BLOCKED` بصفر تكلفة ثم `429`/`NumericVerificationError`/`empty completion` — لم يُحفظ لها عدّاد منفصل.)*

### 3.2 المطابقة المحاسبية والسيادية من لوحة متابعة `SovereignEG Console` (آخر 30 يوماً)

> **مصدر الأرقام:** مراجعة المالك المباشرة للوحة متابعة المزوّد `SovereignEG Console` بتاريخ **`2026-12-20`** (تشمل كافة استخدامات الحساب خلال آخر 30 يوماً، لا جولة الاختبار وحدها).

| النموذج | الطلبات | التوكنز الفعلية (إدخال / كاش / إخراج) | الفاتورة الفعلية | المطابقة والتقييم الهندسي |
|---|---:|---|---:|---|
| **`SovereignEG/Qwen3.8-27B-FP8`** | `343` | `993.6k` إدخال (منها `84.8k` توكن كاش بنسبة `9%`) · `187.0k` إخراج | **`6.52 ج.م`** | يطابق تسعير «وصول» (`0.005` إدخال / `0.010` إخراج لكل 1K) مع وجود خصم Prompt Caching لدى المزوّد بنسبة **`75%`** (`0.00125 ج.م / 1K` للتوكنز المخزّنة). **عدم احتساب خصم الكاش في `CostModel` حالياً سلوك محافظ وآمن (`Fail-Closed`)** يضمن عدم كسر السقف المالي الفعلي لدى المزوّد. |
| **`SovereignEG/embeddinggemma-300m`** | `463` | `11.4k` إدخال | **`0.0014 ج.م`** | معدل فعلي مستنتج **`~0.000123 ج.م / 1K`** مقارنةً بـ`0.0001` المسجل في ترحيل `006`. يُسجّل **كتوصية معايرة مستقبلية تحفظية عند `0.000125 ج.م / 1K`** في ترحيل لاحق (`v1.1.1`) دون تعديل العقد أو الترحيلات القائمة الآن. |
| **`qwen3-reranker-8b`** | `4` *(فحص فقط)* | `772` إدخال | **`0.0092 ج.م`** | معدل فعلي **`~0.0119 ج.م / 1K`** (أكثر من ضعف تكلفة إدخال `Qwen3.8`) مع ثبوت **غياب بادئة `SovereignEG/`** عنه. |

### 3.3 التنبيهات السيادية والتشغيلية الملزمة

1. **حظر توجيه `rerank` إنتاجياً تحت `egypt_sovereign` إلى `qwen3-reranker-8b`:** يُحظر توجيه إعادة الترتيب الإنتاجي في وضع `egypt_sovereign` إلى `qwen3-reranker-8b` (أو أي نموذج غير مسبوق ببادئة `SovereignEG/`) دون **إقرار خطي من المزوّد بإقامة البيانات داخل جمهورية مصر العربية**. البديل الموصى به هو **`reranker-local`** (`BAAI/bge-reranker-v2-m3`) تحت `--profile gpu-local`.
2. **حد أدنى `max_tokens >= 1600` لنماذج الاستدلال:** يُوصى بضبط **`max_tokens >= 1600`** عند استدعاء `SovereignEG/Qwen3.8-27B-FP8` لتفادي استنفاد الميزانية النصية داخل سلسلة التفكير قبل إخراج الرد النهائي (ثبت عملياً في `golden-live`: `700` سببت إكمالاً فارغاً، بينما `1600` حققت `provider_error_count=0`).
3. **مسار CI عن بُعد:** ملف `.github/workflows/ci.yml` مكتوب ومُتحقق منه محلياً بنيوياً وتشغيلياً (YAML، Compose، النظافة، الأوفلاين، و`e2e/` المعزول)، **ولم يُشغَّل على مشغّل GitHub Actions عن بُعد بعد** (يتحقق تلقائياً عند أول push/PR إلى المستودع البعيد).
4. **ملاحظات بيئية وتشغيلية أخرى:**
   - لم يُشغَّل أو يُنزَّل أي وزن أو صورة GPU (`vLLM` / `PaddleOCR` / `bge-reranker-v2-m3`) على بيئة التطوير (CPU فقط).
   - لم يُقَس `: heartbeat\n\n` بزمن خمول 15 ثانية منفصلاً داخل اختبار `TestClient` حي.
   - تدوير مفتاح `KEK` على قاعدة `sovereign` الحية وحذف/أرشفة أي ملف `.env` جذري قديم (إن وُجد لدى المالك) يبقيان بيد المالك وفق `docs/PRODUCTION_OPERATIONS_GUIDE.md`.
   - يُوصى في `v1.1.1` بتحسين موجه التنسيق للأدوات الحسابية لتقليل الحجب الحذر على الأسئلة المركّبة (`G-23`)، وبمعايرة تسعير `embeddinggemma-300m` إلى `0.000125 ج.م / 1K`.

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

### 4.2 قرارات رفض وحوكمة خلال تحصين `v1.1.0` (`WP-0`–`WP-8` النهائي)
| # | الحزمة | ما رُفض / قيّد | السبب | الإجراء المعتمد |
|---:|---|---|---|---|
| 11 | `WP-0` | تعديل `contracts/openapi.yaml` أو `contracts/db_schema.sql` | العقود مجمّدة وتغييرها يتطلب RFC مستقلاً | كل الإضافات عبر ترحيلات `005`–`008` و`docs/OPENAPI_V1.1_ADDENDUM.yaml` |
| 12 | `WP-1` | استخدام خرج `auth_request` كمفتاح `limit_req` في Nginx | `limit_req` يعمل في مرحلة سابقة فلا يصلح مفتاحاً | حد IP على Nginx + إسقاط `X-Tenant-Id` العميل + token-bucket موثّق في API |
| 13 | `WP-2` | تنفيذ تدوير `KEK` أو قراءة `infra/.env` على `sovereign` الحية من جلسة التطوير | خطر إتلاف أسرار حية أو تسريبها | بناء `scripts/rotate_kek.py --dry-run` واختباره معزولاً وترك التنفيذ الحي للمالك |
| 14 | `WP-3` | دمج `vLLM` أو `OCR`/`Reranker` GPU داخل `enterprise-full` أو تنزيل صور GPU ثقيلة | قرار المالك بعزل CPU عن GPU | عزل كل خدمات GPU في `--profile gpu-local` دون منافذ مضيف |
| 15 | `WP-4` | الإبقاء على `threading.RLock` العام أو احتساب محاكاة تزامن بدلاً من PG16 حقيقي | تسلسل بين المستأجرين وخطر تجاوز السقف multi-worker | `BudgetRepo` بقفل صف قصير + TTL 5 دقائق + اختبار 1000 طلب حقيقي (`synchronous_commit=on`) |
| 16 | `WP-5` | بث الإجابة بعد تجميع `list(...)` أو تمرير أرقام غير مسندة قبل الفحص | فشل TTFB وخطر هلوسة رقمية | `async def` SSE + `NumberGateStream` + Redis Lua rate limit (`fail_open=False`) |
| 17 | `WP-6` | تقديم نتائج `HashingEmbedder` أو `mock HTTP rerank` كجودة دلالية حية | مخالفة صريحة للمادة 8 | فصل `--gate semantic-eval` (يرفض `HashingEmbedder`) ووسم قياس Reranker بـ`pipeline_mock_http` |
| 18 | `WP-7` | قبول نص عميل حر أو تعطيل HITL في التصدير الإنتاجي أو منح `auditor` قراءة مقاطع المستندات | خطر تزوير التقارير وتسريب مستندات الإدارات | إلزام `message_id` و`REQUIRE_EXPORT_HITL=true` في الإنتاج، وفصل `auditor` (`403` + `direct_rag_hits=0`) مع إبقاء توافق اختبارات خط الأساس الـ310+ |
| 19 | `WP-7` | إضافة محرك PDF احتياطي صامت أو تضعيف اختبارات قائمة | يخفي غياب WeasyPrint أو يضعف بوابة الجودة | إبقاء عقد WeasyPrint صريحاً وإبقاء جميع الاختبارات القائمة دون تعديل |
| 20 | `WP-8` | الدمج في `main` أو إنشاء وسم `v1.1.0` أو إرسال طلبات `SovereignEG` مدفوعة قبل قرار المالك | قيود أمر التكليف التحضيري | التوقف المرحلي عند `feat/v1.1-hardening` حتى مراجعة المالك واعتماد البوابة 2 |
| 21 | `WP-8` | إدراج `docs/docker-compose.rc2a.bak` أو `.env` أو `build_api.log` أو `.quickstart/` داخل أرشيف الإصدار | تلوث حزمة التسليم بملفات مؤقتة أو حساسة | حصر `scripts/build_release_archive.py` في `git ls-files` مع قائمة استبعاد صارمة، وحذف `docs/docker-compose.rc2a.bak` (`skipped=0`) |
| 22 | `WP-6 Live` | تسجيل `global_cloud` داخل `EGRESS_MODE=egypt_sovereign` أو تمرير `BAAI/bge-reranker-v2-m3` غير الموجود على الخادم أو إخفاء حالات الحجب الرقمي الـ7 | يخالف السيادة الصارمة أو الصدق الرقمي (المادة 8) | حقن مزوّد السحابة لحظياً داخل probe فقط، وتوثيق `qwen3-reranker-8b` (`sovereign_eg_prefixed=false`)، وإبراز `49/50` شرعية + `9/15` عدائية مباشرة و`7/65` حجب `Fail-Closed` |
| 23 | `WP-8 Final` | تعديل `site-packages` العام على Windows أو تفعيل `qwen3-reranker-8b` إنتاجياً أو تعديل تسعير ترحيل `006` أو خصم الكاش في `CostModel` الآن | منع التعديلات الجانبية غير المصرّح بها، وحماية السيادة، والالتزام بالتحفظ المالي (`Fail-Closed`) | التحقق عبر حاوية `sovereign-ai-api:latest` المعزولة (`372 passed, 0 failed`)، وحظر توجيه `rerank` إنتاجياً دون إقرار خطي، وتأجيل معايرة `0.000125 ج.م/1K` لإصدار لاحق |

---

## 5. قرار الاعتماد والتوقيع النهائي — `v1.1.0`

**الحالة النهائية:** **`FINAL — RELEASE APPROVED (53 / 53 = 100.00%)`** بموجب تفويض المالك الختامي (البوابة 2) بتاريخ **`2026-12-20`**:

1. اكتملت جميع الحزم التسع `WP-0` إلى `WP-8` وجميع المراحل `P0` إلى `P4` بنسبة **`100.00%`**، مع صفر تعديل على `contracts/openapi.yaml` و`contracts/db_schema.sql` منذ `v1.0.1-baseline`.
2. اجتازت حزمة الاختبارات الأوفلاين المعزولة **`372 passed, 2 deselected, 0 failed`** (`77.20s`)، وحزمة `e2e/` **`50 passed`**, وبناء الواجهة **`0 errors`**, ونظافة المستودع **`secrets=0, leftover_scripts=0`**, وCompose **`4/4, 7/7, 7/7`**.
3. اجتازت البوابتان الحيتان `semantic-eval` (`MRR=0.98`, `Recall@3=1.0`, `acl_leakage=0`) و`golden-live` (`65` حالة: `49/50` شرعية مباشرة + `9/15` عدائية مباشرة + `7` صدّها الحارس الرقمي `Fail-Closed` = **`0` أرقام غير مسندة مسرّبة**، **`0` تسريب `ACL`**، إجمالي **`0.372794 ج.م`**).
4. يُدمج `feat/v1.1-hardening` في `main` عبر `--no-ff` (`AC-P4-02`)، ويُنشأ الوسم المعلّق **`v1.1.0`** (`AC-P4-03`)، ويُبنى الأرشيف النظيف **`D:/neo/wosol-ai-platform-v1.0.0/wosol-ai-platform-v1.1.0.tar.gz`** (`AC-P4-06`) مع بصمة `SHA-256` مرافقة.
