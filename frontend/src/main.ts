import "./styles.css";
import {
  ApiError, ROLES, api, getRole, setRole,
  type AuditEntry, type ChatDone, type HitlRequest, type Provider, type SearchHit,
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

let toastTimer = 0;
function toast(message: string): void {
  let node = document.querySelector(".toast") as HTMLElement | null;
  if (!node) { node = el("div", { className: "toast" }); document.body.appendChild(node); }
  node.textContent = message;
  window.clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => node?.remove(), 3000);
}
function fail(error: unknown): void {
  toast(error instanceof ApiError ? error.message : "تعذّر إتمام العملية");
}

/* ------------------------------- الهوية والتبويب -------------------------- */
$("#role-select").innerHTML = ROLES.map((r) => `<option value="${r.id}">${r.label}</option>`).join("");
$("#role-select").addEventListener("change", (event) => {
  setRole((event.target as HTMLSelectElement).value);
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
document.querySelectorAll<HTMLButtonElement>(".sidenav button").forEach((button) => {
  button.addEventListener("click", () => {
    document.querySelectorAll(".sidenav button").forEach((b) => b.classList.remove("active"));
    button.classList.add("active");
    const docs = button.dataset.pane === "docs";
    $("#pane-chat").hidden = docs;
    $("#pane-docs").hidden = !docs;
  });
});

/* ============================== 1) المحادثة =============================== */
interface ChatTurn { role: "user" | "assistant"; text: string; done?: ChatDone; sources: SearchHit[] }

const chatLog = $("#chat-log");
let lastSources: SearchHit[] = [];
let lastAnswer = "";

const ADMIN_ROLES = new Set(["tenant_admin", "admin", "auditor"]);

function sourceCard(s: SearchHit, index: number): HTMLElement {
  const node = el("div", { className: "list-item" });
  node.innerHTML = `
    <div class="row" style="justify-content:space-between">
      <b>${index}. ${esc(s.filename)}</b>
      <span class="chip">ص ${esc(s.page ?? "?")}</span>
    </div>
    <p>${esc(s.snippet)}</p>`;
  return node;
}

function renderSources(sources: SearchHit[]): void {
  lastSources = sources;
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
  node.textContent = turn.text || "\u2026";
  chatLog.appendChild(node);
  chatLog.scrollTop = chatLog.scrollHeight;
  return node;
}

async function send(): Promise<void> {
  const input = $<HTMLTextAreaElement>("#chat-input");
  const message = input.value.trim();
  if (!message) return;
  input.value = "";
  renderTurn({ role: "user", text: message, sources: [] });

  const bubble = renderTurn({ role: "assistant", text: "" , sources: [] });
  let answer = "";
  const sources: SearchHit[] = [];
  const sendButton = $<HTMLButtonElement>("#chat-send");
  sendButton.disabled = true;
  try {
    await api.chatStream(message, (eventName, data) => {
      if (eventName === "token") {
        answer += String(data.text ?? "");
        bubble.textContent = answer;
      } else if (eventName === "citation") {
        sources.push({
          chunk_id: String(data.chunk_id ?? ""), document_id: String(data.document_id ?? ""),
          filename: String(data.filename ?? ""), page: (data.page as number) ?? null,
          section_path: (data.section_path as string) ?? null,
          snippet: String(data.snippet ?? ""), score: Number(data.score ?? 0),
        });
      } else if (eventName === "done") {
        const done = data as unknown as ChatDone;
        lastAnswer = done.answer || answer;
        bubble.textContent = lastAnswer;
        renderSources(sources);
        const meta = el("div", { className: "meta" });
        meta.innerHTML = `
          <span class="chip">${done.citations} مصدراً</span>
          <span class="chip">${num(done.cost_egp, 2)} ج.م</span>
          ${done.fallback_used ? `<span class="chip warn">إجابة مباشرة</span>` : ""}`;
        bubble.appendChild(meta);
        chatLog.scrollTop = chatLog.scrollHeight;
      } else if (eventName === "error") {
        bubble.textContent = "تعذّر إكمال الطلب. حاول مرة أخرى.";
      }
    });
  } catch {
    bubble.textContent = "تعذّر الاتصال. تحقّق من تشغيل الخدمة.";
  } finally {
    sendButton.disabled = false;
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
  if (!lastAnswer) { toast("اطرح سؤالاً أولاً حتى يكون هناك ما يُصدَّر"); return; }
  try {
    const blob = await api.exportReport(format, "تقرير موثّق", lastAnswer, lastSources);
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
$("#upload-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const fileInput = $<HTMLInputElement>("#upload-file");
  const file = fileInput.files?.[0];
  if (!file) { toast("اختر ملفاً أولاً"); return; }
  const tags = $<HTMLInputElement>("#upload-tags").value.trim();
  if (!tags) { toast("حدّد القسم المسموح له بالاطلاع"); return; }
  try {
    const result = await api.uploadDocument(file, tags, $<HTMLInputElement>("#upload-date").value);
    toast(`تم رفع «${result.filename}»`);
    fileInput.value = "";
  } catch (error) { fail(error); }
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
      <div class="row" style="justify-content:space-between">
        <b>${esc(item.reason || "إجراء")}</b>
        <span class="chip warn">بانتظار الاعتماد</span>
      </div>
      ${canApprove ? `<div class="row" style="margin-top:8px">
        <button class="primary approve" data-id="${esc(item.id)}" style="padding:5px 16px">اعتماد</button>
        <button class="ghost reject" data-id="${esc(item.id)}" style="padding:5px 14px">رفض</button>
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
    renderHitl(items, ADMIN_ROLES.has(getRole()));
  } catch { renderHitl([], false); }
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
  if (!ADMIN_ROLES.has(getRole())) {
    adminNotice("هذه اللوحة مخصّصة لمدير النظام أو المراجع. اختر الإدارة المناسبة من الأعلى.");
    $("#providers").innerHTML = "<tr><td colspan='5' class='muted'>—</td></tr>";
    $("#routing").innerHTML = "<tr><td colspan='3' class='muted'>—</td></tr>";
    $("#audit").innerHTML = "<tr><td colspan='5' class='muted'>—</td></tr>";
    $("#kpi").innerHTML = "";
    $("#chain-result").textContent = "";
    return;
  }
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
        <td><span class="chip ${p.status === "active" ? "ok" : "warn"}">${p.status === "active" ? "مفعّل" : "موقوف"}</span></td>
        <td>
          <button class="ghost test" data-id="${esc(p.id)}" style="padding:4px 12px">اختبار الاتصال</button>
          <button class="ghost toggle" data-id="${esc(p.id)}" style="padding:4px 12px">${p.status === "active" ? "إيقاف" : "تفعيل"}</button>
        </td>
      </tr>`).join("") || "<tr><td colspan='5' class='muted'>لا مزوّدين بعد.</td></tr>";

    // بطاقة «توجيه النماذج» تُبنى من نفس المزوّدين
    $("#routing").innerHTML = providers.map((p: Provider) => `
      <tr>
        <td>${esc(p.display_name)}</td>
        <td><span class="chip">${esc(p.models[0]?.model_name ?? "—")}</span></td>
        <td class="muted">${p.status === "active" ? "تلقائي" : "موقوف"}</td>
      </tr>`).join("") || "<tr><td colspan='3' class='muted'>لا مسارات.</td></tr>";

    document.querySelectorAll<HTMLButtonElement>(".test").forEach((b) =>
      b.addEventListener("click", async () => {
        b.disabled = true; b.textContent = "جارٍ الاختبار…";
        try {
          const result = await api.testProvider(b.dataset.id as string);
          toast(result.ok ? `الاتصال ناجح · ${result.latency_ms} مللي ثانية` : "تعذّر الاتصال بالمزوّد");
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
    $("#providers").innerHTML = "<tr><td colspan='5' class='muted'>تعذّر تحميل المزوّدين.</td></tr>";
  }
}

async function loadRouting(): Promise<void> { /* تُملأ داخل loadProviders */ }

$("#provider-toggle").addEventListener("click", () => {
  const form = $("#provider-form");
  form.hidden = !form.hidden;
});

$("#provider-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await api.createProvider({
      slug: $<HTMLInputElement>("#p-slug").value.trim(),
      display_name: $<HTMLInputElement>("#p-name").value.trim(),
      base_url: $<HTMLInputElement>("#p-url").value.trim(),
      api_key: $<HTMLInputElement>("#p-key").value,
      sovereignty_tier: $<HTMLSelectElement>("#p-tier").value,
    });
    ($("#p-key") as HTMLInputElement).value = "";
    $("#provider-form").hidden = true;
    toast("تمت إضافة المزوّد");
    await loadProviders();
  } catch (error) { fail(error); }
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
        <td class="mono">${num(e.cost_egp ?? 0, 2)}</td>
      </tr>`).join("") || "<tr><td colspan='5' class='muted'>السجل فارغ.</td></tr>";
  } catch {
    $("#audit").innerHTML = "<tr><td colspan='5' class='muted'>تعذّر تحميل السجل.</td></tr>";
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

async function loadKpi(): Promise<void> {
  try {
    const [health, budget, providers] = await Promise.all([
      api.health(), api.budget(), api.providers(),
    ]);
    const active = providers.filter((p) => p.status === "active").length;
    $("#kpi").innerHTML = `
      <div class="box"><small>المزوّدون النشطون</small><b>${active}</b></div>
      <div class="box"><small>الاستهلاك الشهري (ج.م)</small><b>${num(budget.spent_egp, 2)}</b></div>
      <div class="box"><small>حالة السجل</small><b>سليم</b></div>
      <div class="box"><small>الإصدار</small><b>${esc(health.version)}</b></div>`;
  } catch { /* غير مصرّح له */ }
}

/* --------------------------------- بدء التشغيل --------------------------- */
async function refreshAll(): Promise<void> {
  await loadHitl();
  renderSources([]);
}
chatLog.innerHTML = "";
void refreshAll();
void loadAdmin();
