#!/usr/bin/env bash
# =====================================================================
# scripts/offline_bundle.sh · Agent 01
# حزمة نشر أوفلاين للبنوك: صور Docker + أوزان النماذج + checksums.
# لا تستخدم أي اتصال بالإنترنت على جهاز العميل — فقط نقل أقراص/USB.
#
# الاستخدام:
#   ./scripts/offline_bundle.sh export   # على جهاز متصل (مرة واحدة)
#   ./scripts/offline_bundle.sh verify   # على جهاز العميل (بلا شبكة)
#   ./scripts/offline_bundle.sh load     # تحميل الصور على جهاز العميل
# =====================================================================
set -euo pipefail

BUNDLE_DIR="${BUNDLE_DIR:-./dist/offline-bundle}"
IMAGES=(
  "pgvector/pgvector:pg16"
  "redis:7-alpine"
  "keycloak/keycloak:26.0@sha256:ecd43971114b0c764f8a3288dddab73f98cb473daccc4feaffe4dc14adeaf866"
  "langfuse/langfuse:2@sha256:e7aafd3ccf721821b40f8b2251220b4bb8af5e4877b5c5a8846af5b3318aaf1d"
  "nginx:1.27-alpine"
  "vllm/vllm-openai:v0.16.0@sha256:d940d90815c6b282337bdffb2cd2a6b32de9efa15456ae72e2633271147e4baa"
  "sovereign-ai/api:1.0.0"
  "sovereign-ai/frontend:1.0.0"
)
# Optional --profile gpu-local images (exported only when INCLUDE_GPU_EXTRAS=1):
GPU_EXTRA_IMAGES=(
  "${OCR_LOCAL_IMAGE:-paddlepaddle/paddleocr-server:ar-gpu-local}"
  "${RERANKER_LOCAL_IMAGE:-ghcr.io/huggingface/text-embeddings-inference:1.6}"
)
if [[ "${INCLUDE_GPU_EXTRAS:-0}" == "1" ]]; then
  IMAGES+=("${GPU_EXTRA_IMAGES[@]}")
fi
MODEL_DIR="${MODEL_DIR:-./models}"
LOG_PREFIX="[offline-bundle]"

die() { echo "$LOG_PREFIX ERROR: $*" >&2; exit 1; }
info() { echo "$LOG_PREFIX $*"; }

check_tools() {
  command -v docker >/dev/null || die "docker غير مثبت"
  command -v sha256sum >/dev/null || die "sha256sum غير مثبت"
}

export_bundle() {
  check_tools
  mkdir -p "$BUNDLE_DIR/images" "$BUNDLE_DIR/models"
  info "تصدير ${#IMAGES[@]} صورة..."
  for img in "${IMAGES[@]}"; do
    safe_name="${img//[:\/@]/_}"
    info "  → $img"
    docker save "$img" | gzip -9 > "$BUNDLE_DIR/images/${safe_name}.tar.gz" \
      || die "فشل تصدير $img (هل الصورة موجودة محلياً؟)"
  done

  if [[ -d "$MODEL_DIR" ]]; then
    info "نسخ أوزان النماذج من $MODEL_DIR"
    rsync -a --info=progress2 "$MODEL_DIR/" "$BUNDLE_DIR/models/" || die "فشل نسخ النماذج"
  else
    info "⚠️ مجلد النماذج غير موجود — ستحتاج وضعه يدوياً في $BUNDLE_DIR/models"
  fi

  info "توليد checksums..."
  ( cd "$BUNDLE_DIR" && find . -type f ! -name SHA256SUMS -print0 \
      | sort -z | xargs -0 sha256sum > SHA256SUMS )
  info "✅ الحزمة جاهزة: $BUNDLE_DIR (الحجم: $(du -sh "$BUNDLE_DIR" | cut -f1))"
}

verify_bundle() {
  [[ -f "$BUNDLE_DIR/SHA256SUMS" ]] || die "SHA256SUMS مفقود — الحزمة غير مكتملة"
  ( cd "$BUNDLE_DIR" && sha256sum -c SHA256SUMS --quiet ) \
    && info "✅ كل الملفات سليمة (لا تلاعب)" \
    || die "❌ فشل التحقق — لا تُثبّت هذه الحزمة"
}

load_bundle() {
  check_tools
  verify_bundle
  for f in "$BUNDLE_DIR"/images/*.tar.gz; do
    info "تحميل $(basename "$f")..."
    gunzip -c "$f" | docker load
  done
  info "✅ تم تحميل كل الصور. التالي: docker compose --env-file infra/.env --profile gpu-local up -d"
}

case "${1:-}" in
  export) export_bundle ;;
  verify) verify_bundle ;;
  load)   load_bundle ;;
  *) echo "الاستخدام: $0 {export|verify|load}"; exit 2 ;;
esac
