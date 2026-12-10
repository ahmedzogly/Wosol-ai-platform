// عميل API موحّد: كل النداءات تمرّ من هنا (مسار نسبي أو VITE_API_BASE).
const BASE: string = (import.meta as unknown as { env?: Record<string, string> }).env?.VITE_API_BASE ?? "";

export interface Provider {
  id: string; slug: string; display_name: string; base_url: string;
  sovereignty_tier: string; status: string; api_key_masked: string;
  models: { model_name: string; supports_tools?: boolean }[];
}
export interface SearchHit {
  chunk_id: string; document_id: string; filename: string; page: number | null;
  section_path: string | null; snippet: string; score: number;
}
export interface AuditEntry {
  seq: number; action: string; tenant_id: string | null; model_name: string | null;
  sovereignty_tier: string | null; cost_egp: string | number | null; entry_hash: string;
}
export interface HitlRequest {
  id: string; tool: string; state: string; requested_by: string; reason: string;
  arguments: Record<string, unknown>; created_at: number;
}
export interface ChatDone {
  answer: string; citations: number; numeric_verified: boolean;
  fallback_used: boolean; cost_egp: number; provider: string | null;
}
export interface Role { id: string; label: string }

export const ROLES: Role[] = [
  { id: "hr-admin", label: "موارد بشرية (مدير قسم)" },
  { id: "fin-user", label: "مالية" },
  { id: "legal-user", label: "قانوني" },
  { id: "auditor", label: "مدير النظام / مراجع" },
];

let currentRole = "hr-admin";
export function setRole(role: string): void { currentRole = role; }
export function getRole(): string { return currentRole; }

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("X-Demo-User", currentRole);
  // FormData يحتاج أن يحدّد المتصفح حدوده (boundary) بنفسه — لا نضع Content-Type يدوياً
  const isForm = typeof FormData !== "undefined" && init.body instanceof FormData;
  if (init.body && !isForm && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const response = await fetch(`${BASE}${path}`, { ...init, headers });
  if (!response.ok) {
    let detail = `فشل الطلب (${response.status})`;
    try {
      const body = await response.json();
      const d = body?.detail;
      detail = typeof d === "string" ? d : (d?.message ?? JSON.stringify(d ?? body));
    } catch { /* body ليس JSON */ }
    throw new ApiError(response.status, detail);
  }
  const type = response.headers.get("content-type") ?? "";
  return (type.includes("application/json") ? response.json() : response) as Promise<T>;
}

export const api = {
  health: () => request<{ status: string; version: string; egress_mode: string }>("/healthz"),

  search: (query: string, topK = 6) =>
    request<SearchHit[]>("/v1/search", { method: "POST", body: JSON.stringify({ query, top_k: topK }) }),

  /** بث SSE يدوياً (EventSource لا يدعم POST). */
  async chatStream(
    message: string,
    onEvent: (event: string, data: Record<string, unknown>) => void,
    signal?: AbortSignal,
  ): Promise<void> {
    const response = await fetch(`${BASE}/v1/chat/stream`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Demo-User": currentRole },
      body: JSON.stringify({ message }),
      signal,
    });
    if (!response.ok || !response.body) {
      throw new ApiError(response.status, `تعذّر بدء البث (${response.status})`);
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const frames = buffer.split("\n\n");
      buffer = frames.pop() ?? "";
      for (const frame of frames) {
        let name = "message";
        const dataLines: string[] = [];
        for (const line of frame.split("\n")) {
          if (line.startsWith("event:")) name = line.slice(6).trim();
          else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
        }
        if (!dataLines.length) continue;
        try { onEvent(name, JSON.parse(dataLines.join("\n"))); } catch { /* تجاهل إطاراً تالفاً */ }
      }
    }
  },

  providers: () => request<Provider[]>("/v1/admin/providers"),
  createProvider: (body: Record<string, unknown>) =>
    request<Provider>("/v1/admin/providers", { method: "POST", body: JSON.stringify(body) }),
  patchProvider: (id: string, body: Record<string, unknown>) =>
    request<Provider>(`/v1/admin/providers/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  disableProvider: (id: string) =>
    request<{ id: string; status: string }>(`/v1/admin/providers/${id}`, { method: "DELETE" }),
  testProvider: (id: string) =>
    request<{ ok: boolean; latency_ms: number; models: { id?: string; model_name?: string }[] }>(
      `/v1/admin/providers/${id}/test`, { method: "POST" }),

  audit: (limit = 50) => request<AuditEntry[]>(`/v1/audit/entries?limit=${limit}`),
  verifyChain: () =>
    request<{ valid: boolean; entries_checked: number; first_broken_seq: number | null }>("/v1/audit/verify"),
  budget: () => request<{ spent_egp: number; cap_egp: number; remaining_egp: number | null }>("/v1/admin/budget"),

  hitlCreate: (tool: string, reason: string) =>
    request<HitlRequest>("/v1/hitl/requests", { method: "POST", body: JSON.stringify({ tool, reason, arguments: {} }) }),
  hitlList: () => request<HitlRequest[]>("/v1/hitl/requests"),
  hitlApprove: (id: string) =>
    request<HitlRequest>(`/v1/hitl/requests/${id}/approve`, { method: "POST", body: JSON.stringify({ note: "موافق" }) }),
  hitlReject: (id: string) =>
    request<HitlRequest>(`/v1/hitl/requests/${id}/reject`, { method: "POST", body: JSON.stringify({ note: "مرفوض" }) }),

  uploadDocument: async (file: File, aclTags: string, effectiveDate: string) => {
    const form = new FormData();
    form.append("file", file);
    form.append("acl_tags", aclTags);
    if (effectiveDate) form.append("effective_date", effectiveDate);
    form.append("status", "active");
    return request<{ document_id: string; filename: string; chunks: number }>("/v1/documents",
      { method: "POST", body: form });
  },

  exportReport: async (format: "xlsx" | "pdf", title: string, answer: string, sources: SearchHit[]) => {
    const response = await fetch(`${BASE}/v1/export`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Demo-User": currentRole },
      body: JSON.stringify({
        format, title, answer,
        columns: ["#", "المستند", "الصفحة", "المقطع"],
        rows: sources.map((s, i) => [i + 1, s.filename, s.page ?? "", s.snippet.slice(0, 180)]),
        sources: sources.map((s) => ({ filename: s.filename, page: s.page, snippet: s.snippet, score: s.score })),
      }),
    });
    if (!response.ok) throw new ApiError(response.status, "تعذّر توليد الملف");
    return response.blob();
  },
};
