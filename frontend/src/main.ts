import "./styles.css";
import { renderMarkdown } from "./markdown";
import {
  ApiError, ROLES, api, getRole, setAccessToken, setDemoAuthEnabled, setRole,
  type AuditEntry, type BudgetStatus, type ChatDone, type ConversationSummary,
  type HitlRequest, type IndexedDocument, type ModelRoute, type Provider, type SearchHit,
} from "./api";

/* --------------------------------- أدوات --------------------------------- */
const $ = <T extends HTMLElement>(selector: string): T =>
  document.querySelector(selector) as T;
const el = (tag: string, props: Partial<HTMLElement> = {}): HTMLElement => {
  const node = document.createElement(tag);
  Object.assign(node, props);
  return node;
};
const esc = (value: unknown): string =>
  String(value ?? "").replace(/[&<>"']/g, (ch) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch] as string));
const num = (value: number | string, digits = 2): string =>
  Number(value || 0).toLocaleString("ar-EG", { minimumFractionDigits: digits, maximumFractionDigits: digits });
const egp = (value: number | string): string => {
  const amount = Number(value || 0);
  const subPiaster = amount !== 0 && Math.abs(amount) < 0.01;
  return amount.toLocaleString("ar-EG", {
    minimumFractionDigits: subPiaster ? 4 : 2,
    maximumFractionDigits: subPiaster ? 6 : 2,
  });
};

let toastTimer = 0;
let editingProviderId: string | null = null;
function toast(message: string, models: string[] = [], durationMs = 3000): void {
  window.clearTimeout(toastTimer);
  document.querySelector(".toast")?.remove();

  const node = document.createElement("section");
  node.className = "toast";
  node.setAttribute("role", "status");
  node.setAttribute("aria-live", "polite");
  const header = document.createElement("div");
  header.className = "toast-header";
  const title = document.createElement("span");
  title.className = "toast-title";
  title.textContent = message;
  const close = document.createElement("button");
  close.className = "toast-close";
  close.type = "button";
  close.setAttribute("aria-label", "إغلاق الإشعار");
  close.textContent = "×";
  close.addEventListener("click", () => {
    window.clearTimeout(toastTimer);
    node.remove();
  });
  header.append(title, close);
  node.appendChild(header);

  if (models.length) {
    const list = document.createElement("ul");
    list.className = "toast-models";
    models.slice(0, 3).forEach((name) => {
      const item = document.createElement("li");
      item.textContent = name;
      list.appendChild(item);
    });
    if (models.length > 3) {
      const remaining = document.createElement("li");
      remaining.className = "toast-models-more";
      remaining.textContent = `+ ${models.length - 3} أخرى`;
      list.appendChild(remaining);
    }
    node.appendChild(list);
  }
  document.body.appendChild(node);
  toastTimer = window.setTimeout(() => node.remove(), durationMs);
}
function fail(error: unknown): void {
  toast(error instanceof ApiError ? error.message : "تعذّر إتمام العملية");
}
const MAX_UPLOAD_MB = 25;
const MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024;

function uploadErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 413) {
      return `حجم الملف يتجاوز الحد المسموح للرفع (${MAX_UPLOAD_MB} ميجابايت)`;
    }
    if (error.message === "x-demo-user is required in explicit demo-auth mode") {
      return "يرجى اختيار هوية العرض المحلي من القائمة العلوية أولاً";
    }
    return error.message;
  }
  return "تعذّر رفع المستند؛ حاول مرة أخرى";
}

/* ------------------------------- المظهر ---------------------------------- */
const THEME_STORAGE_KEY = "wosol-theme";
function applyTheme(theme: "dark" | "light"): void {
  document.documentElement.dataset.theme = theme;
  const label = document.querySelector("#theme-toggle .theme-label");
  if (label) label.textContent = theme === "dark" ? "فاتح" : "داكن";
  const btn = document.querySelector<HTMLButtonElement>("#theme-toggle");
  if (btn) btn.setAttribute("aria-pressed", String(theme === "light"));
}
(() => {
  let saved: "dark" | "light" = "dark";
  try {
    if (window.localStorage.getItem(THEME_STORAGE_KEY) === "light") saved = "light";
  } catch { /* تخزين المتصفح غير متاح */ }
  applyTheme(saved);
  document.querySelector<HTMLButtonElement>("#theme-toggle")?.addEventListener("click", () => {
    const next: "dark" | "light" = document.documentElement.dataset.theme === "light" ? "dark" : "light";
    applyTheme(next);
    try { window.localStorage.setItem(THEME_STORAGE_KEY, next); } catch { /* تجاهل */ }
  });
})();

/* ------------------------------- الهوية والتبويب -------------------------- */
$("#role-select").innerHTML = `<option value="">اختر هوية العرض المحلي</option>` +
  ROLES.map((r) => `<option value="${r.id}">${r.label}</option>`).join("");
$("#role-select").addEventListener("change", (event) => {
  clearChatSession();
  setRole((event.target as HTMLSelectElement).value);
  void refreshAll();
  void loadAdmin();
});

$("#auth-apply").addEventListener("click", () => {
  const field = $<HTMLInputElement>("#auth-token");
  clearChatSession();
  setAccessToken(field.value);
  field.value = "";
  $("#auth-status").textContent = "حُفظ الرمز في ذاكرة الصفحة فقط.";
  void refreshAll();
  void loadAdmin();
});

document.querySelectorAll<HTMLButtonElement>(".tabs button").forEach((button) => {
  button.addEventListener("click", () => {
    const tab = button.dataset.tab ?? "workspace";
    document.querySelectorAll(".tabs button").forEach((b) =>
      b.setAttribute("aria-selected", String(b === button)));
    $("#view-workspace").hidden = tab !== "workspace";
    $("#view-admin").hidden = tab !== "admin";
    if (tab === "admin") void loadAdmin();
  });
});

/* التنقل الجانبي: المحادثة / المستندات */
document.querySelectorAll<HTMLButtonElement>(".sidenav-tabs button[data-pane]").forEach((button) => {
  button.addEventListener("click", () => {
    document.querySelectorAll(".sidenav-tabs button[data-pane]").forEach((b) => b.classList.remove("active"));
    button.classList.add("active");
    const docs = button.dataset.pane === "docs";
    $("#pane-chat").hidden = docs;
    $("#pane-docs").hidden = !docs;
  });
});

/* ============================== 1) المحادثة =============================== */
interface ChatTurn { role: "user" | "assistant"; text: string; done?: ChatDone; sources: SearchHit[] }

const chatLog = $("#chat-log");
let exportSources: SearchHit[] = [];
let exportAnswer = "";
let exportCostEgp = 0;
let exportMessageId: string | null = null;
let exportReady = false;
let activeConversationId: string | null = null;
let chatGeneration = 0;
let identityGeneration = 0;
let activeChatController: AbortController | null = null;

function setStreamStatus(label: string, kind: "idle" | "streaming" | "ok" | "err" = "idle"): void {
  const node = $("#stream-status");
  node.textContent = label;
  node.className = `chip stream-status ${kind === "idle" ? "" : kind}`.trim();
}

function setExportReady(ready: boolean): void {
  exportReady = ready;
  $<HTMLButtonElement>("#export-xlsx").disabled = !ready;
  $<HTMLButtonElement>("#export-pdf").disabled = !ready;
}

function resetActiveConversation(): void {
  chatGeneration += 1;
  activeChatController?.abort();
  activeChatController = null;
  activeConversationId = null;
  chatLog.innerHTML = "";
  $<HTMLTextAreaElement>("#chat-input").value = "";
  exportSources = [];
  exportAnswer = "";
  exportCostEgp = 0;
  exportMessageId = null;
  setExportReady(false);
  renderSources([]);
  setStreamStatus("جاهز", "idle");
  $<HTMLButtonElement>("#chat-send").disabled = false;
  document.querySelectorAll(".history-item").forEach((elItem) => elItem.classList.remove("active"));
}

function clearChatSession(): void {
  identityGeneration += 1;
  resetActiveConversation();
  $("#conversations-list").innerHTML = "<p class='empty'>لا توجد محادثات بعد.</p>";
  $("#documents-index").innerHTML = "<p class='empty'>جارٍ تحميل المستندات المتاحة...</p>";
  $("#budget-banner").hidden = true;
  $("#drawer").hidden = true;
}


function sourceCard(s: SearchHit, index: number): HTMLElement {
  const node = el("div", { className: "list-item" });
  const aclTags = (s.acl_tags ?? []).map((tag) =>
    `<span class="chip source-acl-tag">${esc(tag)}</span>`).join("");
  node.innerHTML = `
    <div class="row row-between">
      <b>${index}. ${esc(s.filename)}</b>
      <span class="chip">ص ${esc(s.page ?? "?")}</span>
    </div>
    <p dir="auto">${esc(s.snippet)}</p>
    ${aclTags ? `<div class="source-acl-tags"><small>وسوم الإتاحة:</small>${aclTags}</div>` : ""}`;
  return node;
}

function formatCitationCount(count: number): string {
  if (count === 1) return "مصدر واحد";
  if (count === 2) return "مصدران";
  return `${num(count, 0)} مصادر`;
}

function normalizeCitations(raw: unknown): SearchHit[] {
  if (!Array.isArray(raw)) return [];
  return raw
    .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === "object"))
    .map((item) => ({
      chunk_id: String(item.chunk_id ?? ""),
      document_id: String(item.document_id ?? ""),
      filename: String(item.filename ?? "مستند"),
      page: item.page == null ? null : Number(item.page),
      section_path: item.section_path == null ? null : String(item.section_path),
      snippet: String(item.snippet ?? ""),
      score: Number(item.score ?? 0),
      acl_tags: Array.isArray(item.acl_tags) ? item.acl_tags.map(String) : [],
    }));
}

function renderSources(sources: SearchHit[]): void {
  const inline = $("#sources-inline");
  const drawerBody = $(".drawer-body");
  inline.innerHTML = "";
  drawerBody.innerHTML = "";
  if (!sources.length) {
    inline.innerHTML = "<p class='empty'>لم تُستخدم مصادر بعد.</p>";
    $("#drawer-open").hidden = true;
    return;
  }
  $("#drawer-open").hidden = false;
  sources.slice(0, 2).forEach((s, i) => inline.appendChild(sourceCard(s, i + 1)));
  sources.forEach((s, i) => drawerBody.appendChild(sourceCard(s, i + 1)));
}

function renderTurn(turn: ChatTurn): HTMLElement {
  const node = el("div", { className: `msg ${turn.role}` });
  if (turn.role === "assistant") {
    renderMarkdown(node, turn.text);
  } else {
    node.textContent = turn.text || "\u2026";
  }
  chatLog.appendChild(node);
  chatLog.scrollTop = chatLog.scrollHeight;
  return node;
}

async function loadConversations(): Promise<void> {
  const list = $("#conversations-list");
  const generation = identityGeneration;
  try {
    const items: ConversationSummary[] = await api.conversations(30);
    if (generation !== identityGeneration) return;
    if (!items.length) {
      list.innerHTML = "<p class='empty'>لا توجد محادثات محفوظة.</p>";
      return;
    }
    list.innerHTML = items.map((c) => `
      <button type="button" class="history-item ${c.id === activeConversationId ? "active" : ""}" data-id="${esc(c.id)}">
        <span>${esc(c.title)}</span>
        <small>${num(c.message_count, 0)} رسالة · ${egp(c.total_cost_egp)} ج.م</small>
      </button>`).join("");
    list.querySelectorAll<HTMLButtonElement>(".history-item").forEach((btn) =>
      btn.addEventListener("click", () => void openConversation(btn.dataset.id as string)));
  } catch (error) {
    if (generation !== identityGeneration) return;
    if (error instanceof ApiError && error.status === 403) {
      list.innerHTML = "<p class='empty'>دور auditor لا يعرض محتوى المحادثات.</p>";
    } else {
      list.innerHTML = "<p class='empty'>لا توجد محادثات متاحة.</p>";
    }
  }
}

async function openConversation(conversationId: string): Promise<void> {
  const generation = identityGeneration;
  try {
    const detail = await api.conversation(conversationId);
    if (generation !== identityGeneration) return;
    resetActiveConversation();
    activeConversationId = detail.id;
    let lastAssistantSources: SearchHit[] = [];
    let lastAssistantAnswer = "";
    let lastAssistantCost = 0;
    let lastAssistantMessageId: string | null = null;
    for (const msg of detail.messages) {
      if (msg.role === "user") {
        renderTurn({ role: "user", text: msg.content, sources: [] });
      } else if (msg.role === "assistant") {
        const msgSources = normalizeCitations(msg.citations);
        const bubble = renderTurn({ role: "assistant", text: msg.content, sources: msgSources });
        const meta = el("div", { className: "meta" });
        const citationChip = `<span class="chip">${formatCitationCount(msgSources.length)}</span>`;
        const costChip = `<span class="chip">${egp(msg.cost_egp)} ج.م</span>`;
        const modelChip = msg.model_used ? `<span class="chip">${esc(msg.model_used)}</span>` : "";
        meta.innerHTML = `${citationChip}${costChip}${modelChip}`;
        bubble.appendChild(meta);
        if (msgSources.length > 0) {
          lastAssistantSources = msgSources;
        }
        lastAssistantAnswer = msg.content;
        lastAssistantCost = msg.cost_egp;
        lastAssistantMessageId = msg.id;
      }
    }
    renderSources(lastAssistantSources);
    if (lastAssistantMessageId && lastAssistantAnswer.trim()) {
      exportAnswer = lastAssistantAnswer;
      exportSources = [...lastAssistantSources];
      exportCostEgp = lastAssistantCost;
      exportMessageId = lastAssistantMessageId;
      setExportReady(true);
    }
    setStreamStatus("محادثة محفوظة", "ok");
    document.querySelectorAll<HTMLButtonElement>(".history-item").forEach((btn) =>
      btn.classList.toggle("active", btn.dataset.id === conversationId));
  } catch (error) {
    fail(error);
  }
}

$("#new-chat").addEventListener("click", () => resetActiveConversation());

async function send(): Promise<void> {
  const input = $<HTMLTextAreaElement>("#chat-input");
  const sendButton = $<HTMLButtonElement>("#chat-send");
  const message = input.value.trim();
  if (!message || sendButton.disabled) return;
  input.value = "";
  renderTurn({ role: "user", text: message, sources: [] });

  const bubble = renderTurn({ role: "assistant", text: "" , sources: [] });
  let answer = "";
  const sources: SearchHit[] = [];
  const generation = chatGeneration;
  const controller = new AbortController();
  activeChatController = controller;
  sendButton.disabled = true;
  setStreamStatus("جارٍ الاتصال بالبث الحي…", "streaming");
  try {
    await api.chatStream(message, (eventName, data) => {
      if (generation !== chatGeneration) return;
      if (eventName === "tool_call") {
        const tool = String(data.tool ?? "");
        setStreamStatus(tool === "calc" ? "جارٍ الحساب الحتمي…" : "جارٍ البحث في المستندات…", "streaming");
      } else if (eventName === "token") {
        setStreamStatus("جارٍ البث الحي…", "streaming");
        answer += String(data.text ?? "");
        renderMarkdown(bubble, answer);
      } else if (eventName === "citation") {
        sources.push({
          chunk_id: String(data.chunk_id ?? ""), document_id: String(data.document_id ?? ""),
          filename: String(data.filename ?? ""), page: (data.page as number) ?? null,
          section_path: (data.section_path as string) ?? null,
          snippet: String(data.snippet ?? ""), score: Number(data.score ?? 0),
          acl_tags: Array.isArray(data.acl_tags) ? data.acl_tags.map(String) : [],
        });
      } else if (eventName === "done") {
        const done = data as unknown as ChatDone;
        const finalAnswer = done.answer || answer;
        if (done.conversation_id) activeConversationId = done.conversation_id;
        renderMarkdown(bubble, finalAnswer);
        renderSources(sources);
        if (finalAnswer.trim() && (sources.length > 0 || done.message_id)) {
          exportAnswer = finalAnswer;
          exportSources = [...sources];
          exportCostEgp = done.cost_egp;
          exportMessageId = done.message_id ?? null;
          setExportReady(true);
        }
        const meta = el("div", { className: "meta" });
        meta.innerHTML = `
          <span class="chip">${formatCitationCount(done.citations)}</span>
          <span class="chip">${egp(done.cost_egp)} ج.م</span>
          ${done.model_used ? `<span class="chip">${esc(done.model_used)}</span>` : ""}`;
        bubble.appendChild(meta);
        chatLog.scrollTop = chatLog.scrollHeight;
        setStreamStatus("اكتمل البث · مُتحقَّق رقمياً", "ok");
        void loadConversations();
      } else if (eventName === "error") {
        bubble.textContent = String(data.message ?? "تعذّر إكمال الإجابة الآن. حاول لاحقاً.");
        renderSources(exportSources);
        setStreamStatus("توقف البث", "err");
      }
    }, controller.signal, activeConversationId);
  } catch (error) {
    if (generation === chatGeneration) {
      bubble.textContent = error instanceof ApiError
        ? error.message
        : "تعذّر إكمال الإجابة الآن. حاول لاحقاً أو تواصل مع مسؤول النظام.";
      renderSources(exportSources);
      setStreamStatus("توقف البث", "err");
    }
  } finally {
    if (generation === chatGeneration) {
      activeChatController = null;
      sendButton.disabled = false;
    }
  }
}

$("#chat-send").addEventListener("click", () => void send());
$<HTMLTextAreaElement>("#chat-input").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); void send(); }
});

/* المصادر */
$("#drawer-open").addEventListener("click", () => { $("#drawer").hidden = false; });
$("#drawer-close").addEventListener("click", () => { $("#drawer").hidden = true; });

/* -------------------------------- التصدير -------------------------------- */
async function download(format: "xlsx" | "pdf"): Promise<void> {
  if (!exportReady || !exportAnswer) return;
  try {
    const blob = await api.exportReport(
      format, "ملخص الإجابة الموثّقة", exportAnswer, exportSources, exportCostEgp, exportMessageId);
    const url = URL.createObjectURL(blob);
    const link = el("a") as HTMLAnchorElement;
    link.href = url;
    link.download = `تقرير-وصول.${format}`;
    link.click();
    URL.revokeObjectURL(url);
    toast(`تم تصدير ${format.toUpperCase()}`);
  } catch (error) { fail(error); }
}
$("#export-xlsx").addEventListener("click", () => void download("xlsx"));
$("#export-pdf").addEventListener("click", () => void download("pdf"));

/* --------------------------------- الرفع --------------------------------- */
const uploadDepartmentLabels: Record<string, string> = {
  finance: "المالية (finance)", hr: "الموارد البشرية (hr)", legal: "القانونية (legal)",
};
const uploadDepartmentInputs = Array.from(
  document.querySelectorAll<HTMLInputElement>('input[name="upload-tags"]'));
function formatChunkCount(count: number): string {
  if (count === 1) return "مقطع واحد";
  if (count === 2) return "مقطعان";
  return `${num(count, 0)} مقاطع`;
}
function formatDocumentStatus(doc: IndexedDocument): { label: string; cls: string } {
  if (doc.status === "quarantined") return { label: "محجور", cls: "warn" };
  if (doc.status === "failed") return { label: "فشل", cls: "err" };
  if (doc.lifecycle === "superseded") return { label: "مؤرشف", cls: "" };
  if (doc.status === "indexed" && doc.lifecycle === "active") return { label: "مفهرس · نشط", cls: "ok" };
  return { label: `${doc.status} · ${doc.lifecycle}`, cls: "" };
}

async function loadDocuments(): Promise<void> {
  const container = $("#documents-index");
  const generation = identityGeneration;
  const canManage = getRole() !== "auditor";
  try {
    const documents: IndexedDocument[] = await api.documents();
    if (generation !== identityGeneration) return;
    if (!documents.length) {
      container.innerHTML = "<p class='empty'>لا توجد مستندات مفهرسة متاحة لهذه الهوية.</p>";
      return;
    }
    container.innerHTML = `
      <table class="compact-documents">
        <thead><tr><th>اسم الملف</th><th>الأقسام</th><th>المقاطع</th><th>الحالة والجودة</th><th>إجراءات</th></tr></thead>
        <tbody>${documents.map((doc) => {
          const departments = doc.departments
            .map((code) => uploadDepartmentLabels[code] ?? code).join("، ") || "—";
          const status = formatDocumentStatus(doc);
          const ocrBadge = doc.ocr_used
            ? `<span class="chip warn">OCR${doc.ocr_confidence != null ? ` · ${Math.round(doc.ocr_confidence * 100)}%` : ""}</span>`
            : "";
          const warnings = (doc.warnings ?? []).length
            ? `<small class="doc-warning">${esc((doc.warnings ?? []).join(" · "))}</small>`
            : "";
          const actions = canManage
            ? `<div class="doc-actions">
                <button type="button" class="ghost doc-reindex" data-id="${esc(doc.id)}">إعادة فهرسة</button>
                <button type="button" class="ghost doc-supersede" data-id="${esc(doc.id)}">أرشفة</button>
                <button type="button" class="ghost doc-delete" data-id="${esc(doc.id)}">حذف</button>
              </div>`
            : "<small class='muted'>بيانات وصفية فقط</small>";
          return `<tr>
            <td>${esc(doc.filename)}<br><small class="muted">${esc(doc.effective_date ?? "—")}</small></td>
            <td>${esc(departments)}</td>
            <td>${formatChunkCount(doc.chunks)}</td>
            <td>
              <div class="doc-badges">
                <span class="chip ${status.cls}">${esc(status.label)}</span>
                ${ocrBadge}
              </div>
              ${warnings}
            </td>
            <td>${actions}</td>
          </tr>`;
        }).join("")}</tbody>
      </table>`;

    container.querySelectorAll<HTMLButtonElement>(".doc-reindex").forEach((btn) =>
      btn.addEventListener("click", async () => {
        try {
          await api.reindexDocument(btn.dataset.id as string);
          toast("تمت إعادة فهرسة المستند");
          await loadDocuments();
        } catch (error) { fail(error); }
      }));
    container.querySelectorAll<HTMLButtonElement>(".doc-supersede").forEach((btn) =>
      btn.addEventListener("click", async () => {
        try {
          await api.supersedeDocument(btn.dataset.id as string);
          toast("تمت أرشفة المستند");
          await loadDocuments();
        } catch (error) { fail(error); }
      }));
    container.querySelectorAll<HTMLButtonElement>(".doc-delete").forEach((btn) =>
      btn.addEventListener("click", async () => {
        try {
          await api.deleteDocument(btn.dataset.id as string);
          toast("تم حذف المستند");
          await loadDocuments();
        } catch (error) { fail(error); }
      }));
  } catch {
    if (generation === identityGeneration) {
      container.innerHTML = "<p class='empty'>تعذّر تحميل المستندات المتاحة لهذه الهوية حالياً.</p>";
    }
  }
}
function selectedUploadDepartments(): string[] {
  return uploadDepartmentInputs.filter((input) => input.checked).map((input) => input.value);
}
function renderUploadDepartmentSummary(): void {
  const selected = selectedUploadDepartments();
  $("#upload-tags-summary").textContent = selected.length
    ? `الأقسام المختارة: ${selected.map((code) => uploadDepartmentLabels[code]).join("، ")}`
    : "لم يُحدّد أي قسم";
}
uploadDepartmentInputs.forEach((input) => input.addEventListener("change", renderUploadDepartmentSummary));

$("#upload-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const fileInput = $<HTMLInputElement>("#upload-file");
  const status = $("#upload-result");
  const setUploadStatus = (message: string, kind: "success" | "warn" | "error") => {
    status.textContent = message;
    status.className = `upload-result ${kind}`;
  };
  status.textContent = "";
  status.className = "upload-result";
  const file = fileInput.files?.[0];
  if (!file) { setUploadStatus("اختر ملفاً أولاً", "error"); return; }
  if (file.size > MAX_UPLOAD_BYTES) {
    const sizeMb = (file.size / (1024 * 1024)).toFixed(1);
    setUploadStatus(
      `حجم الملف «${file.name}» (${sizeMb} ميجابايت) يتجاوز الحد المسموح (${MAX_UPLOAD_MB} ميجابايت)`,
      "error",
    );
    return;
  }
  const departments = selectedUploadDepartments();
  if (!departments.length) {
    setUploadStatus("اختر قسماً واحداً على الأقل قبل رفع المستند", "error");
    return;
  }
  try {
    const result = await api.uploadDocument(file, departments, $<HTMLInputElement>("#upload-date").value);
    const labels = result.departments.map((code) => uploadDepartmentLabels[code] ?? code).join("، ");
    const warnings = Array.isArray(result.warnings) ? result.warnings.filter(Boolean) : [];
    const ocrSuffix = result.ocr_used
      ? ` · OCR${result.ocr_confidence != null ? ` (${Math.round(result.ocr_confidence * 100)}%)` : ""}`
      : "";
    const summary = `تم رفع «${result.filename}» وفهرسته (${formatChunkCount(result.chunks)})${ocrSuffix} للأقسام: ${labels}`;
    if (warnings.length) {
      setUploadStatus(`${summary} — تنبيهات: ${warnings.join(" · ")}`, "warn");
    } else {
      setUploadStatus(summary, "success");
    }
    fileInput.value = "";
    uploadDepartmentInputs.forEach((input) => { input.checked = false; });
    renderUploadDepartmentSummary();
    await loadDocuments();
  } catch (error) {
    setUploadStatus(uploadErrorMessage(error), "error");
  }
});

/* ---------------------------- اعتماد الإجراء ----------------------------- */
function renderHitl(items: HitlRequest[], canApprove: boolean): void {
  const box = $(".hitl-list");
  if (!items.length) {
    box.innerHTML = "<p class='empty'>لا إجراءات بانتظار الاعتماد.</p>";
    return;
  }
  box.innerHTML = items.map((item) => `
    <div class="list-item">
      <div class="row row-between">
        <b>${esc(item.reason || "إجراء")}</b>
        <span class="chip warn">بانتظار الاعتماد</span>
      </div>
      ${canApprove ? `<div class="row mt-8">
        <button class="primary btn-sm approve" data-id="${esc(item.id)}">اعتماد</button>
        <button class="ghost btn-sm reject" data-id="${esc(item.id)}">رفض</button>
      </div>` : ""}
    </div>`).join("");

  document.querySelectorAll<HTMLButtonElement>(".approve").forEach((b) =>
    b.addEventListener("click", async () => {
      try { await api.hitlApprove(b.dataset.id as string); toast("تم الاعتماد"); await loadHitl(); }
      catch (error) { fail(error); }
    }));
  document.querySelectorAll<HTMLButtonElement>(".reject").forEach((b) =>
    b.addEventListener("click", async () => {
      try { await api.hitlReject(b.dataset.id as string); toast("تم الرفض"); await loadHitl(); }
      catch (error) { fail(error); }
    }));
}

async function loadHitl(): Promise<void> {
  try {
    const items = await api.hitlList();
    renderHitl(items, true);
  } catch (error) {
    const box = $(".hitl-list");
    box.textContent = error instanceof Error ? error.message : "تعذّر تحميل طلبات الاعتماد";
  }
}

/* ============================ 2) لوحة الإدارة ============================ */
function adminNotice(message: string | null): void {
  let node = document.querySelector("#admin-notice") as HTMLElement | null;
  if (!message) { node?.remove(); return; }
  if (!node) {
    node = el("div", { className: "notice" });
    node.id = "admin-notice";
    $("#view-admin").prepend(node);
  }
  node.innerHTML = `<b>لا تملك صلاحية الوصول</b>${esc(message)}`;
}

async function loadAdmin(): Promise<void> {
  adminNotice(null);
  await Promise.allSettled([loadProviders(), loadAudit(), loadKpi(), loadRouting()]);
}

async function loadProviders(): Promise<void> {
  try {
    const providers = await api.providers();
    $("#providers").innerHTML = providers.map((p: Provider) => `
      <tr data-id="${esc(p.id)}">
        <td><b>${esc(p.display_name)}</b></td>
        <td class="mono muted">${esc(p.base_url)}</td>
        <td><span class="chip">${esc(p.sovereignty_tier)}</span></td>
        <td><span class="chip ${p.status === "active" ? "ok" : "warn"}"
          title="${esc(p.last_check_error ?? "")}">${esc(p.status === "active" ? "مفعّل" : p.status === "failed" ? "فشل الاختبار" : "موقوف")}</span>
          ${p.last_check_error ? `<small class="muted">${esc(p.last_check_error)}</small>` : ""}</td>
        <td>
          <button class="ghost btn-xs edit-provider" data-id="${esc(p.id)}">تعديل</button>
          <button class="ghost btn-xs test" data-id="${esc(p.id)}">اختبار الاتصال</button>
          <button class="ghost btn-xs toggle" data-id="${esc(p.id)}">${p.status === "active" ? "إيقاف" : "تفعيل"}</button>
        </td>
      </tr>`).join("") || "<tr><td colspan='5' class='muted'>لا مزوّدين بعد.</td></tr>";


    document.querySelectorAll<HTMLButtonElement>(".edit-provider").forEach((b) =>
      b.addEventListener("click", () => {
        const provider = providers.find((item) => item.id === b.dataset.id);
        if (provider) openProviderForm(provider);
      }));
    document.querySelectorAll<HTMLButtonElement>(".test").forEach((b) =>
      b.addEventListener("click", async () => {
        b.disabled = true; b.textContent = "جارٍ الاختبار…";
        try {
          const result = await api.testProvider(b.dataset.id as string);
          if (result.ok) {
            const modelNames = result.models.map((model) => model.model_name);
            toast(`نجح الاتصال · ${result.latency_ms} مللي ثانية · ${modelNames.length} نموذجاً`, modelNames, 8000);
          } else {
            toast(result.error || "فشل اختبار الاتصال؛ لم تُكتشف نماذج فعلية");
          }
        } catch (error) { fail(error); }
        finally { b.disabled = false; b.textContent = "اختبار الاتصال"; }
      }));
    document.querySelectorAll<HTMLButtonElement>(".toggle").forEach((b) =>
      b.addEventListener("click", async () => {
        const id = b.dataset.id as string;
        const stopping = b.textContent?.includes("إيقاف");
        try {
          if (stopping) await api.disableProvider(id);
          else await api.patchProvider(id, { status: "active" });
          toast(stopping ? "تم الإيقاف" : "تم التفعيل");
          await loadProviders();
        } catch (error) { fail(error); }
      }));
  } catch (error) {
    const message = error instanceof Error ? error.message : "تعذّر تحميل المزوّدين";
    $("#providers").innerHTML = `<tr><td colspan='5' class='error-cell'>${esc(message)}</td></tr>`;
  }
}

async function loadRouting(): Promise<void> {
  const labels: Record<string, string> = {
    chat_reasoning: "تحليل واستدلال",
    chat_fast: "محادثة سريعة",
    vision_ocr: "رؤية واستخراج نص (OCR)",
    embedding: "تضمين عربي",
    rerank: "إعادة ترتيب النتائج",
  };
  try {
    const routes: ModelRoute[] = await api.routes();
    const tasks = [...new Set(routes.map((route) => route.task_profile))];
    $("#routing").innerHTML = tasks.map((task) => {
      const ordered = routes.filter((route) => route.task_profile === task && route.is_enabled)
        .sort((a, b) => a.priority - b.priority);
      const active = ordered.filter((route) => route.provider_status === "active");
      const preferred = active[0];
      const backup = active[1];
      const renderRoute = (route?: ModelRoute) => route
        ? `<b>${esc(route.provider_name)}</b><br><span class="chip">${esc(route.model_name)}</span>`
        : "—";
      return `<tr><td>${esc(labels[task] ?? task)}</td>
        <td>${renderRoute(preferred)}</td><td>${renderRoute(backup)}</td></tr>`;
    }).join("") || "<tr><td colspan='3' class='muted'>لا توجد مسارات محفوظة في قاعدة البيانات.</td></tr>";
  } catch (error) {
    $("#routing").innerHTML = `<tr><td colspan='3' class='error-cell'>${esc(error instanceof Error ? error.message : "تعذّر تحميل المسارات")}</td></tr>`;
  }
}

function providerFormError(message?: string): void {
  const node = $("#provider-form-error");
  node.textContent = message ?? "";
  node.hidden = !message;
}

function closeProviderForm(): void {
  const form = $("#provider-form") as HTMLFormElement;
  form.hidden = true;
  form.reset();
  editingProviderId = null;
  $<HTMLInputElement>("#p-slug").disabled = false;
  $<HTMLInputElement>("#p-key").required = true;
  $<HTMLInputElement>("#p-key").placeholder = "أدخل المفتاح";
  $("#provider-save").textContent = "حفظ";
  $("#provider-toggle").textContent = "إضافة مزوّد";
  providerFormError();
}

function openProviderForm(provider?: Provider): void {
  const form = $("#provider-form") as HTMLFormElement;
  form.reset();
  providerFormError();
  editingProviderId = provider?.id ?? null;
  $<HTMLInputElement>("#p-slug").value = provider?.slug ?? "";
  $<HTMLInputElement>("#p-slug").disabled = Boolean(provider);
  $<HTMLInputElement>("#p-name").value = provider?.display_name ?? "";
  $<HTMLInputElement>("#p-url").value = provider?.base_url ?? "";
  $<HTMLSelectElement>("#p-tier").value = provider?.sovereignty_tier ?? "egypt_sovereign";
  $<HTMLInputElement>("#p-key").value = "";
  $<HTMLInputElement>("#p-key").required = !provider;
  $<HTMLInputElement>("#p-key").placeholder = provider ? "اتركه فارغاً للاحتفاظ بالمفتاح الحالي" : "أدخل المفتاح";
  $("#provider-save").textContent = provider ? "حفظ التعديلات" : "حفظ";
  $("#provider-toggle").textContent = "إغلاق النموذج";
  form.hidden = false;
}

$("#provider-toggle").addEventListener("click", () => {
  if (( $("#provider-form") as HTMLFormElement).hidden) openProviderForm();
  else closeProviderForm();
});
$("#provider-cancel").addEventListener("click", closeProviderForm);

$("#provider-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  providerFormError();
  const apiKey = $<HTMLInputElement>("#p-key").value;
  const isEditing = editingProviderId !== null;
  try {
    if (editingProviderId) {
      const body: Record<string, unknown> = {
        display_name: $<HTMLInputElement>("#p-name").value.trim(),
        base_url: $<HTMLInputElement>("#p-url").value.trim(),
        sovereignty_tier: $<HTMLSelectElement>("#p-tier").value,
      };
      if (apiKey.trim()) body.api_key = apiKey;
      await api.patchProvider(editingProviderId, body);
    } else {
      await api.createProvider({
        slug: $<HTMLInputElement>("#p-slug").value.trim(),
        display_name: $<HTMLInputElement>("#p-name").value.trim(),
        base_url: $<HTMLInputElement>("#p-url").value.trim(),
        api_key: apiKey,
        sovereignty_tier: $<HTMLSelectElement>("#p-tier").value,
      });
    }
    closeProviderForm();
    toast(isEditing ? "تم تحديث المزوّد" : "تمت إضافة المزوّد");
    await loadProviders();
  } catch (error) {
    const message = error instanceof Error ? error.message : "تعذّر حفظ المزوّد";
    providerFormError(message);
  }
});

async function loadAudit(): Promise<void> {
  try {
    const entries: AuditEntry[] = await api.audit(12);
    $("#audit").innerHTML = entries.map((e) => `
      <tr>
        <td class="mono">${e.seq}</td>
        <td>${esc(e.action)}</td>
        <td class="muted">${esc(e.model_name ?? "—")}</td>
        <td class="muted">${esc(e.sovereignty_tier ?? "—")}</td>
        <td class="mono">${egp(e.cost_egp ?? 0)}</td>
      </tr>`).join("") || "<tr><td colspan='5' class='muted'>السجل فارغ.</td></tr>";
  } catch (error) {
    const message = error instanceof Error ? error.message : "تعذّر تحميل السجل";
    $("#audit").innerHTML = `<tr><td colspan='5' class='error-cell'>${esc(message)}</td></tr>`;
  }
}

$("#verify-chain").addEventListener("click", async () => {
  try {
    const result = await api.verifyChain();
    const box = $("#chain-result");
    box.className = `chip ${result.valid ? "ok" : "err"}`;
    box.textContent = result.valid ? "سليم" : `خلل عند السجل ${result.first_broken_seq}`;
  } catch (error) { fail(error); }
});

function renderBudgetBanner(budget: BudgetStatus): void {
  const banner = $("#budget-banner");
  const cap = Number(budget.cap_egp || 0);
  if (cap <= 0) {
    banner.hidden = true;
    return;
  }
  const spent = Number(budget.spent_egp || 0);
  const reserved = Number(budget.reserved_egp || 0);
  const pct = budget.utilization_pct != null
    ? Number(budget.utilization_pct)
    : Math.round(((spent / cap) * 100) * 100) / 100;
  const isBlocked = Boolean(budget.is_blocked) || spent + reserved >= cap;
  const isWarning = Boolean(budget.warning) || pct >= 80;
  const widthPct = Math.max(0, Math.min(100, pct));
  banner.hidden = false;
  banner.className = `budget-banner ${isBlocked ? "err" : isWarning ? "warn" : ""}`.trim();
  const title = isBlocked
    ? `تجاوز سقف الميزانية الشهرية (${num(pct, 1)}%) — أُوقفت الطلبات الجديدة مؤقتاً`
    : isWarning
      ? `تنبيه ميزانية: بلغ الاستهلاك الشهري ${num(pct, 1)}% من السقف المعتمد (عتبة 80%)`
      : `حالة الميزانية الشهرية (${esc(budget.month ?? "—")}): ${num(pct, 1)}% مستخدم`;
  banner.innerHTML = `
    <div class="budget-banner-head">
      <b>${title}</b>
      <span class="mono">${egp(spent)} / ${egp(cap)} ج.م · محجوز: ${egp(reserved)} ج.م</span>
    </div>
    <div class="budget-bar" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(widthPct)}">
      <div class="budget-bar-fill" style="width:${widthPct}%"></div>
    </div>`;
}

async function loadKpi(): Promise<void> {
  try {
    const [health, budget, providers] = await Promise.all([
      api.health(), api.budget(), api.providers(),
    ]);
    renderBudgetBanner(budget);
    const active = providers.filter((p) => p.status === "active").length;
    const utilLabel = budget.utilization_pct != null ? `${num(budget.utilization_pct, 1)}%` : "بلا سقف";
    $("#kpi").innerHTML = `
      <div class="box"><small>المزوّدون النشطون</small><b>${active}</b></div>
      <div class="box"><small>الاستهلاك الشهري (ج.م)</small><b>${egp(budget.spent_egp)}</b></div>
      <div class="box"><small>المحجوز حالياً (ج.م)</small><b>${egp(budget.reserved_egp ?? 0)}</b></div>
      <div class="box"><small>نسبة الاستخدام</small><b>${utilLabel}</b></div>
      <div class="box"><small>الإصدار</small><b>${esc(health.version)}</b></div>`;
  } catch (error) {
    $("#budget-banner").hidden = true;
    const message = error instanceof Error ? error.message : "تعذّر تحميل مؤشرات الإدارة";
    $("#kpi").innerHTML = `<div class="box error">${esc(message)}</div>`;
  }
}

/* --------------------------------- بدء التشغيل --------------------------- */
async function refreshAll(): Promise<void> {
  await Promise.all([loadHitl(), loadDocuments(), loadConversations()]);
  renderSources([]);
}
chatLog.innerHTML = "";

async function initializeAuth(): Promise<void> {
  try {
    const health = await api.health();
    const demoMode = health.auth_mode === "demo";
    setDemoAuthEnabled(demoMode);
    $("#demo-auth-picker").hidden = !demoMode;
    $("#token-picker").hidden = health.auth_mode !== "oidc";
    $("#auth-status").textContent = health.auth_mode === "not_configured"
      ? "المصادقة غير مهيأة؛ لن تُقبل طلبات الواجهة المحمية."
      : demoMode ? "وضع العرض المحلي مفعّل بإعداد صريح." : "أدخل رمز OIDC صالحاً؛ لا يُخزّن بعد إغلاق الصفحة.";
    void refreshAll();
    void loadAdmin();
  } catch (error) {
    const message = error instanceof Error ? error.message : "تعذّر الاتصال بالخدمة";
    $("#auth-status").textContent = message;
  }
}

void initializeAuth();
