# =====================================================================
# frontend/Dockerfile · WP-5
# مرحلة بناء (Node) ثم خدمة ثابتة بـ nginx خفيف. البناء لا يحتاج شبكة
# عند استخدام offline bundle (node_modules محزومة مسبقاً).
# =====================================================================
FROM node:20-alpine AS build
WORKDIR /app
COPY package.json package-lock.json* ./
RUN if [ -d node_modules ]; then true; else npm ci --no-audit --no-fund; fi
COPY . .
RUN npm run build

FROM nginx:1.27-alpine AS runtime
COPY --from=build /app/dist /usr/share/nginx/html
COPY nginx.conf /etc/nginx/conf.d/default.conf
EXPOSE 80
HEALTHCHECK --interval=15s --timeout=5s --retries=5 CMD wget -qO- http://127.0.0.1/ >/dev/null || exit 1
