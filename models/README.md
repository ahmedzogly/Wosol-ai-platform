# models/ — أوزان vLLM المحلية (غير محزومة في git)

هذا المجلد يُركَّب للقراءة فقط داخل خدمة `vllm` في النموذج `air-gapped-gpu`.
لا يُنزَّل شيء من الإنترنت وقت التشغيل (`HF_HUB_OFFLINE=1`).

التحضير (مرة واحدة، على جهاز متصل ثم يُنقل عبر وسيط):

    ./scripts/offline_bundle.sh --with-weights Qwen/Qwen3-32B-AWQ

ثم:

    models/Qwen3-32B-AWQ/     ← محتوى المستودع كما هو
    VLLM_MODEL_DIR=Qwen3-32B-AWQ  في infra/.env

بدون هذه الأوزان: استخدم `sovereign-lite` أو `enterprise-full` مع مزوّد
SovereignEG عبر البوابة — كل ما عدا vLLM يعمل على CPU فقط.
