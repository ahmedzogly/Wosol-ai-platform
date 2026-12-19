# الأسرار وتدوير KEK

## مصدر البيئة وصلاحيات الملف

`infra/.env` هو ملف البيئة المحلي الوحيد. استخدمه صراحةً مع Compose عبر
`--env-file infra/.env`؛ لا تعتمد على تحميل Docker Compose التلقائي لملف
`.env` من جذر المستودع. لا تضع المفاتيح أو كلمات المرور في وسيطات الأوامر أو
السجلات أو Git.

- Linux/macOS: `chmod 600 infra/.env`، ثم تحقّق من الملكية والصلاحيات دون طباعة
  محتوى الملف.
- Windows PowerShell:

  ```powershell
  icacls infra\.env /inheritance:r
  icacls infra\.env /grant:r "$($env:USERNAME):(M)"
  ```

  امنح الوصول للمستخدم التشغيلي فقط، وراجع ACL باستخدام `icacls infra\.env`.
  لا ترفق مخرجات تتضمن محتوى الملف.

يجب أن يبقى كل من `.env` الجذري و`infra/.env` خارج Git. القالب المتتبع هو
`infra/.env.example` فقط، ويجب أن يحتوي قيماً توضيحية غير سرية لا تصلح للإنتاج.

## ما الذي يفعله `scripts/rotate_kek.py`

- يقرأ `KEK_OLD` و`KEK_NEW` كـ Base64 لمفتاحين بطول 32 بايت، و`DATABASE_DSN`
  من متغيرات البيئة فقط؛ لا توجد خيارات CLI للمفاتيح أو DSN.
- يقفل كل صف يحمل حقول مفتاح في `llm_providers` باستخدام `FOR UPDATE`، ويفك
  التشفير مع AAD المكوّن من `slug` و`tenant_id`، ثم يعيد التشفير بالمفتاح الجديد.
- يتحقق من بصمة المفتاح ومن فك النسخة الجديدة قبل تحديث الصفوف. كل عمليات
  التحديث ضمن معاملة واحدة؛ أي صف تالف أو KEK قديم خاطئ يؤدي إلى rollback كامل.
- `--dry-run` ينفّذ القفل والتحقق نفسيهما، لكنه لا يصدر أي `UPDATE`.
- لا يطبع الأداة قيمة KEK أو DSN أو بيانات الصفوف؛ رسائل الفشل لا تعرض نص
  استثناء قاعدة البيانات الذي قد يحتوي معلومات اتصال.

اختبارات `backend/tests/security/test_rotate_kek.py` تستخدم مخزناً ومعاملة
ذاكريين معزولين، ولا تتصل بقاعدة `sovereign` أو بأي قاعدة حقيقية.

## إجراء التدوير — ينفذه مالك البيئة محلياً

لا تشغّل هذا الإجراء من جلسة التطوير المشتركة. نفّذه في نافذة صيانة مخططة بعد
نسخة احتياطية معتمدة، وبعد إيقاف/حصر كتابات التطبيق إلى جدول المزوّدين. لا تغيّر
`PROVIDER_KEY_ENC_KEY` قبل نجاح التدوير؛ بعد نجاحه حدّث قيمة KEK في مخزن الأسرار
المعتمد إلى `KEK_NEW` قبل إعادة إتاحة التطبيق. هذا الإجراء لا يدوّر تلقائياً أي
مفتاح في قاعدة `sovereign`.

### Linux / macOS

شغّل من جذر المستودع في جلسة محلية محمية. أدخل القيم عند المطالبات المخفية، ولا
تضعها في command line أو سجل shell:

```bash
chmod 600 infra/.env
set -a
. infra/.env
set +a
read -r -s -p 'KEK_OLD (base64): ' KEK_OLD; printf '\n'; export KEK_OLD
read -r -s -p 'KEK_NEW (base64): ' KEK_NEW; printf '\n'; export KEK_NEW
read -r -s -p 'DATABASE_DSN للقاعدة المستهدفة: ' DATABASE_DSN; printf '\n'; export DATABASE_DSN
python3 scripts/rotate_kek.py --dry-run
# بعد مراجعة عدد الصفوف ونجاح dry-run، نفّذ ضمن نافذة الصيانة:
python3 scripts/rotate_kek.py
unset KEK_OLD KEK_NEW DATABASE_DSN
```

### Windows PowerShell

```powershell
icacls infra\.env /inheritance:r
icacls infra\.env /grant:r "$($env:USERNAME):(M)"
$env:KEK_OLD = [Net.NetworkCredential]::new('', (Read-Host 'KEK_OLD (base64)' -AsSecureString)).Password
$env:KEK_NEW = [Net.NetworkCredential]::new('', (Read-Host 'KEK_NEW (base64)' -AsSecureString)).Password
$env:DATABASE_DSN = [Net.NetworkCredential]::new('', (Read-Host 'DATABASE_DSN للقاعدة المستهدفة' -AsSecureString)).Password
python scripts/rotate_kek.py --dry-run
# بعد مراجعة عدد الصفوف ونجاح dry-run، نفّذ ضمن نافذة الصيانة:
python scripts/rotate_kek.py
Remove-Item Env:KEK_OLD, Env:KEK_NEW, Env:DATABASE_DSN
```

إذا فشل الأمر، لا تبدّل KEK التطبيق؛ المعاملة تتراجع عند فشل أي صف. احتفظ
بالمفتاح القديم بأمان حتى التحقق التشغيلي الكامل، ولا تحذفه قبل تأكيد فك كل مفاتيح
المزوّدين بالمفتاح الجديد.
