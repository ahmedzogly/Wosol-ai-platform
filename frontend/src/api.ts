// عميل API موحّد: كل النداءات تمرّ من هنا (مسار نسبي أو VITE_API_BASE).
const BASE: string = (import.meta as unknown as { env?: Record<string, string> }).env?.VITE_API_BASE ?? "";

export interface Provider {
  id: string; slug: string; display_name: string; base_url: string;
  sovereignty_tier: string; status: string; api_key_masked: string;
  models: { model_name: string; supports_tools?: boolean }[];
  last_check_error?: string | null;
}
export interface ModelRoute {
  task_profile: string; priority: number; provider_id: string; provider_slug: string;
  provider_name: string; model_name: string; min_tier: string; is_enabled: boolean;
  provider_status: string;
}
export interface SearchHit {
  chunk_id: string; document_id: string; filename: string; page: number | null;
  section_path: string | null; snippet: string; score: number; acl_tags?: string[];
}
export interface IndexedDocument {
  id: string; filename: string; mime_type: string; pages: number | null;
  status: string; error?: string | null; chunks: number; departments: string[];
  effective_date: string | null; lifecycle: string;
  ocr_used?: boolean; ocr_confidence?: number | null; ocr_engine?: string | null;
  warnings?: string[];
}
export interface ConversationSummary {
  id: string; title: string; message_count: number; total_cost_egp: number;
  created_at: string | null; updated_at: string | null;
}
export interface StoredMessage {
  id: string; conversation_id: string; seq: number;
  role: "user" | "assistant" | "tool" | "system";
  content: string; citations: SearchHit[];
  tool_calls: Record<string, unknown>[];
  model_used: string | null; cost_egp: number;
  latency_ms: number | null; content_sha256: string;
  created_at: string | null;
}
export interface ConversationDetail {
  id: string; title: string; total_cost_egp: number;
  created_at: string | null; updated_at: string | null;
  messages: StoredMessage[];
}
export interface BudgetStatus {
  month?: string; spent_egp: number; reserved_egp?: number;
  cap_egp: number; remaining_egp: number | null;
  utilization_pct?: number | null; warning?: boolean; is_blocked?: boolean;
}
export interface AuditEntry {
  seq: number; action: string; tenant_id: string | null; model_name: string | null;
  sovereignty_tier: string | null; cost_egp: string | number | null; entry_hash: string;
}
export interface HitlRequest {
  id: string; tool: string; state: string; requested_by: string; reason: string;
  arguments: Record<string, unknown>; created_at: number;
}
async function responseError(response: Response, fallback: string): Promise<string> {
  try {
    const body = await response.json();
    const detail = body?.detail;
    return typeof detail === "string" ? detail
      : detail?.code && detail?.message ? `${detail.code}: ${detail.message}`
        : (detail?.message ?? JSON.stringify(detail ?? body));
  } catch {
    return fallback;
  }
}

export interface ChatDone {
  answer: string; citations: number; numeric_verified: boolean;
  cost_egp: number; provider: string | null;
  model_used?: string | null;
  conversation_id?: string | null;
  message_id?: string | null;
  content_sha256?: string | null;
}
export interface Role { id: string; label: string }

export const ROLES: Role[] = [
  { id: "hr-admin", label: "موارد بشرية (مدير قسم)" },
  { id: "fin-user", label: "مالية (مدير قسم)" },
  { id: "legal-user", label: "قانوني" },
  { id: "tenant-admin", label: "مدير النظام (tenant_admin)" },
  { id: "auditor", label: "مراجع الامتثال (auditor)" },
];

let currentRole = "";
let accessToken: string | null = null;
let demoAuthEnabled = false;
export function setRole(role: string): void { currentRole = role; }
export function getRole(): string { return currentRole; }
export function setDemoAuthEnabled(enabled: boolean): void { demoAuthEnabled = enabled; }
export function setAccessToken(token: string | null): void {
  accessToken = token ? token.trim() : null;
}
export function getAccessToken(): string | null { return accessToken; }

function applyAuthHeaders(headers: Headers): void {
  const token = getAccessToken();
  headers.delete("X-Demo-User");
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  } else {
    headers.delete("Authorization");
    if (demoAuthEnabled && currentRole) headers.set("X-Demo-User", currentRole);
  }
}

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  applyAuthHeaders(headers);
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
      detail = typeof d === "string" ? d
        : d?.code && d?.message ? `${d.code}: ${d.message}`
          : (d?.message ?? JSON.stringify(d ?? body));
    } catch { /* body ليس JSON */ }
    throw new ApiError(response.status, detail);
  }
  const type = response.headers.get("content-type") ?? "";
  return (type.includes("application/json") ? response.json() : response) as Promise<T>;
}

export const api = {
  health: () => request<{ status: string; version: string; egress_mode: string;
    auth_mode: "oidc" | "demo" | "not_configured" }>("/healthz"),

  search: (query: string, topK = 6) =>
    request<SearchHit[]>("/v1/search", { method: "POST", body: JSON.stringify({ query, top_k: topK }) }),

  /** بث SSE يدوياً (EventSource لا يدعم POST). */
  async chatStream(
    message: string,
    onEvent: (event: string, data: Record<string, unknown>) => void,
    signal?: AbortSignal,
    conversationId?: string | null,
  ): Promise<void> {
    const headers = new Headers({ "Content-Type": "application/json" });
    applyAuthHeaders(headers);
    const payload: Record<string, unknown> = { message };
    if (conversationId) payload.conversation_id = conversationId;
    const response = await fetch(`${BASE}/v1/chat/stream`, {
      method: "POST",
      headers,
      body: JSON.stringify(payload),
      signal,
    });
    if (!response.ok || !response.body) {
      throw new ApiError(response.status, await responseError(response, `تعذّر بدء البث (${response.status})`));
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

  conversations: (limit = 50) =>
    request<ConversationSummary[]>(`/v1/conversations?limit=${limit}`),
  conversation: (id: string) =>
    request<ConversationDetail>(`/v1/conversations/${encodeURIComponent(id)}`),

  providers: () => request<Provider[]>("/v1/admin/providers"),
  routes: () => request<ModelRoute[]>("/v1/admin/routes"),
  createProvider: (body: Record<string, unknown>) =>
    request<Provider>("/v1/admin/providers", { method: "POST", body: JSON.stringify(body) }),
  patchProvider: (id: string, body: Record<string, unknown>) =>
    request<Provider>(`/v1/admin/providers/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  disableProvider: (id: string) =>
    request<{ id: string; status: string }>(`/v1/admin/providers/${id}`, { method: "DELETE" }),
  testProvider: (id: string) =>
    request<{ ok: boolean; latency_ms: number; error_code?: string | null; error?: string | null;
      models: { model_name: string; supports_tools?: boolean; dim?: number | null }[] }>(
      `/v1/admin/providers/${id}/test`, { method: "POST" }),

  audit: (limit = 50) => request<AuditEntry[]>(`/v1/audit/entries?limit=${limit}`),
  verifyChain: () =>
    request<{ valid: boolean; entries_checked: number; first_broken_seq: number | null }>("/v1/audit/verify"),
  budget: () => request<BudgetStatus>("/v1/admin/budget"),

  hitlCreate: (tool: string, reason: string) =>
    request<HitlRequest>("/v1/hitl/requests", { method: "POST", body: JSON.stringify({ tool, reason, arguments: {} }) }),
  hitlList: () => request<HitlRequest[]>("/v1/hitl/requests"),
  hitlApprove: (id: string) =>
    request<HitlRequest>(`/v1/hitl/requests/${id}/approve`, { method: "POST", body: JSON.stringify({ note: "موافق" }) }),
  hitlReject: (id: string) =>
    request<HitlRequest>(`/v1/hitl/requests/${id}/reject`, { method: "POST", body: JSON.stringify({ note: "مرفوض" }) }),

  documents: () => request<IndexedDocument[]>("/v1/documents"),

  supersedeDocument: (id: string) =>
    request<{ document_id: string; lifecycle: string }>(
      `/v1/documents/${encodeURIComponent(id)}/supersede`, { method: "POST" }),
  reindexDocument: (id: string) =>
    request<{ document_id: string; status: string; chunks: number }>(
      `/v1/documents/${encodeURIComponent(id)}/reindex`, { method: "POST" }),
  deleteDocument: (id: string) =>
    request<{ document_id: string; deleted: boolean }>(
      `/v1/documents/${encodeURIComponent(id)}`, { method: "DELETE" }),

  uploadDocument: async (file: File, departments: string[], effectiveDate: string) => {
    const form = new FormData();
    form.append("file", file);
    departments.forEach((department) => form.append("acl_tags", department));
    if (effectiveDate) form.append("effective_date", effectiveDate);
    form.append("status", "active");
    return request<{ document_id: string; filename: string; chunks: number;
      departments: string[]; acl_tags: string[];
      ocr_used?: boolean; ocr_confidence?: number | null; warnings?: string[] }>("/v1/documents",
      { method: "POST", body: form });
  },

  exportReport: async (
    format: "xlsx" | "pdf", title: string, answer: string,
    sources: SearchHit[], costEgp: number, messageId?: string | null,
  ) => {
    const headers = new Headers({ "Content-Type": "application/json" });
    applyAuthHeaders(headers);
    const body: Record<string, unknown> = {
      format, title, answer, cost_egp: costEgp,
      columns: ["#", "المستند", "الصفحة", "المقطع"],
      rows: sources.map((s, i) => [i + 1, s.filename, s.page ?? "", s.snippet]),
      sources: sources.map((s) => ({ filename: s.filename, page: s.page, snippet: s.snippet, score: s.score })),
    };
    if (messageId) body.message_id = messageId;
    const response = await fetch(`${BASE}/v1/export`, {
      method: "POST",
      headers,
      body: JSON.stringify(body),
    });
    if (!response.ok) {
      throw new ApiError(response.status, await responseError(response, `تعذّر توليد الملف (${response.status})`));
    }
    return response.blob();
  },
};
