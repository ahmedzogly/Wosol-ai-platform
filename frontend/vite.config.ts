import { defineConfig } from "vite";

/**
 * WP-7.3: فصل رابط الـ API الداخلي (API_INTERNAL_URL) عن الرابط الذي يفتحه
 * المتصفح. في التطوير/المعاينة نستخدم وكيلاً على نفس الأصل (لا CORS أصلاً)،
 * وفي الإنتاج يُبنى بـ VITE_API_BASE عند اختلاف الأصل.
 */
const target = process.env.API_INTERNAL_URL ?? "http://127.0.0.1:8420";
const proxy = {
  "/v1": { target, changeOrigin: true },
  "/healthz": { target, changeOrigin: true },
};

export default defineConfig({
  root: ".",
  build: { outDir: "dist", emptyOutDir: true, target: "es2022" },
  server: { host: "0.0.0.0", port: 5173, proxy },
  preview: { host: "0.0.0.0", port: 4173, proxy },
});
