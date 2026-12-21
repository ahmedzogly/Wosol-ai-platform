# =====================================================================
# backend/Dockerfile · WP-5
# صورة واحدة للواجهة البرمجية. تعمل بلا إنترنت: لا تنزيل أوزان ولا نماذج
# عند الإقلاع (الاسترجاع والتضمين محليان، والنموذج عبر البوابة فقط).
# =====================================================================
FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    OMP_THREAD_LIMIT=2

WORKDIR /app

# مكتبات نظام لازمة لـ psycopg + weasyprint (تصدير PDF عربي) + OCR محلي (Tesseract ara+eng + poppler)
# DejaVuSans.ttf (من fonts-dejavu-core) هو المرشح الأول في
# ARABIC_FONT_CANDIDATES ويغطي كتلة الحروف العربية (U+0600–U+06FF)
# لتشكيل WeasyPrint عبر HarfBuzz داخل الحاوية.
RUN apt-get update && apt-get install -y --no-install-recommends \
        libpq5 libpango-1.0-0 libpangoft2-1.0-0 libcairo2 libgdk-pixbuf-2.0-0 \
        libffi8 \
        fonts-dejavu-core curl \
        tesseract-ocr tesseract-ocr-ara tesseract-ocr-eng poppler-utils \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --default-timeout=180 --retries 5 --no-cache-dir -r requirements.txt

COPY . .

# غير جذر — لا حاجة لصلاحيات كتابة على الصورة
RUN useradd --create-home --uid 10001 sovereign && chown -R sovereign:sovereign /app
USER sovereign

EXPOSE 8420
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=5 \
    CMD curl -sf http://127.0.0.1:8420/healthz || exit 1

CMD ["python", "-m", "uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8420"]
