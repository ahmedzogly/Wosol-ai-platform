# سياسة الخروج الشبكي

## الأوضاع

- `air_gapped` هو الوضع الافتراضي: لا يُرفق `docker-compose.egress.yml`، وتبقى
  جميع الخدمات على شبكة Compose ذات `internal: true`.
- `restricted` و`egypt_sovereign` يتطلبان ملف override صريحاً وشبكة Docker خارجية
  باسم `wosol-egress` (أو `EGRESS_NETWORK_NAME` المعرّف للمشغل). يُرفق API وحده
  بهذه الشبكة بالإضافة إلى `internal`؛ لا تتلقى قواعد البيانات أو Redis أو
  Keycloak أو Langfuse أو الواجهة أو Nginx واجهة egress.
- لا تستخدم override في `air_gapped`. لا تُنشئ شبكة egress عادية على أنها
  allowlist: Docker bridge لا يقيّد الوجهات بحسب FQDN أو المنفذ. يجب أن تكون
  الشبكة الخارجية موصولة ببوابة/جدار ناري مؤسسي يطبق سياسة الرفض الافتراضي أدناه.

## قائمة المضيفين الافتراضية

يُسمح فقط بالوجهات التالية، على TCP/443:

| المضيف | الغرض |
|---|---|
| `api.openai.com` | مزود نماذج خارجي عند اعتماده للمستأجر |
| `api.anthropic.com` | مزود نماذج خارجي عند اعتماده للمستأجر |
| `api.mistral.ai` | مزود نماذج خارجي عند اعتماده للمستأجر |
| `generativelanguage.googleapis.com` | مزود Gemini عند اعتماده للمستأجر |

تُضبط القائمة صراحةً عبر `EGRESS_ALLOWLIST` كأسماء DNS مفصولة بفواصل؛ لا
تُقبل wildcards أو عناوين IP أو URLs أو منافذ مخصصة. احذف أي مضيف لا يحتاجه
النشر، ولا تضف مضيفاً إلا بموافقة مالك البيئة. لا يُضاف SovereignEG إلى
القائمة هنا، ولم تُرسل أي طلبات إليه أثناء تنفيذ WP-3.

على جدار الخروج حلّ أسماء القائمة إلى عناوينها الحالية، والسماح بـTCP/443 فقط
إلى تلك العناوين مع محلل DNS معتمد، ورفض بقية الوجهات والمنافذ افتراضياً.
يجب أن يعالج الجدار تغيّر DNS وIPv4/IPv6 وفق سياسة المؤسسة؛ قائمة Compose
وحدها لا تنفذ ذلك.

## الفحص

```sh
# air-gapped: لا يُتوقع نجاح أي اتصال عام
python security/zero_egress.py --mode air_gapped

# من API متصل بالشبكة الخارجية المقيدة، وداخل بيئة تسمح بالـ allowlist فقط
python security/zero_egress.py --mode restricted
python security/zero_egress.py --mode egypt_sovereign
```

الفحص يثبت عزل الوجهات العامة المختارة في `air_gapped`، ويختبر في الأوضاع
المقيدة أن أهداف الفحص لا تتجاوز قائمة المضيفين وTCP/443. لا يستطيع هذا الفحص
إثبات منع وجهة أخرى؛ إثبات المنع يعتمد على جدار الخروج/الشبكة الخارجية. اختبارات
الوحدة تثبت اختيار أهداف السياسة دون إجراء اتصالات شبكية حقيقية.

تشغيل override بعد تجهيز الشبكة المقيدة:

```sh
EGRESS_MODE=restricted docker compose --env-file infra/.env \
  -f docker-compose.yml -f docker-compose.egress.yml \
  --profile enterprise-full up -d --build
```

لـ`egypt_sovereign` غيّر `EGRESS_MODE` إلى القيمة نفسها. إقلاع `air_gapped`
يستخدم `docker-compose.yml` وحده ولا يمرر ملف override.
