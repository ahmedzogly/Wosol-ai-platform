import "./styles.css";
import {
  ApiError, ROLES, api, getRole, setRole,
  type AuditEntry, type ChatDone, type HitlRequest, type Provider, type SearchHit,
} from "./api";

/* --------------------------------- أدوات --------------------------------- */
const $ = <T extends HTMLElement>(selector: string): T =>
  document.querySelector(selector) as T;
const el = (tag: string, props: Partial<HTMLElement> = {}, html = ""): HTMLElement => {
  const node = document.createElement(tag);
  Object.assign(node, props);
  if (html) node.innerHTML = html;
  return node;
};
const esc = (value: unknown): string =>
  String(value ?? "").replace(/[&<>"']/g, (ch) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch] as string));
const num = (value: number | string, digits = 4): string =>
  Number(value || 0).toLocaleString("ar-EG", { minimumFractionDigits: digits, maximumFractionDigits: digits });

let toastTimer = 0;
function toast(message: string): void {
  let node = document.querySelector(".toast") as HTMLElement | null;
  if (!node) { node = el("div", { className: "toast" }); document.body.appendChild(node); }
  node.textContent = message;
  window.clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => node?.remove(), 3200);
}
function fail(error: unknown): void {
  toast(error instanceof ApiError ? `${error.message} (${error.status})` : "حدث خطأ غير متوقع");
}

/* ------------------------------- الهيكل العام ----------------------------- */
$("#role-select").innerHTML = ROLES.map((r) => `<option value="${r.id}">${r.label}</option>`).join("");
$("#role-select").addEventListener("change", (event) => {
  setRole((event.target as HTMLSelectElement).value);
  toast("تم تبديل الهوية (وضع التطوير)");
  void refreshAll();
  void loadAdmin();
});

document.querySelectorAll<HTMLButtonElement>(".tabs button").forEach((button) => {
  button.addEventListener("click", () => {
    const tab = button.dataset.tab ?? "workspace";
    document.querySelectorAll(".tabs button").forEach((b) => b.setAttribute("aria-selected", String(b === button)));
    $("#view-workspace").hidden = tab !== "workspace";
    $("#view-admin").hidden = tab !== "admin";
    if (tab === "admin") void loadAdmin();
  });
});

/* ============================== 1) مساحة العمل ============================ */
interface ChatTurn { role: "user" | "assistant"; text: string; done?: ChatDone; sources: SearchHit[] }

const chatLog = $("#chat-log");
let lastSources: SearchHit[] = [];
let lastAnswer = "";

function renderTurn(turn: ChatTurn): HTMLElement {
  const node = el("div", { className: `msg ${turn.role}` });
  node.textContent = turn.text || "…";
  if (turn.done) {
    const meta = el("div", { className: "meta" });
    meta.innerHTML = [
      `<span class="chip ${turn.done.numeric_verified ? "ok" : "warn"}">${turn.done.numeric_verified ? "أرقام مسندة ✓" : "تحقق جزئي"}</span>`,
      `<span class="chip">مصادر: ${turn.done.citations}</span>`,
      `<span class="chip">${num(turn.done.cost_egp, 4)} ج.م</span>`,
      turn.done.fallback_used ? `<span class="chip warn">سقوط حتمي</span>` : "",
      turn.sources.length ? `<button class="ghost" style="padding:1px 10px;font-size:.72rem">عرض المصادر</button>` : "",
    ].join(" ");
    if (turn.sources.length) {
      meta.querySelector("button")?.addEventListener("click", () => openDrawer(turn.sources));
    }
    node.appendChild(meta);
  }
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

  const bubble = renderTurn({ role: "assistant", text: "…", sources: [] });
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
        lastSources = sources;
        bubble.textContent = lastAnswer;
        const meta = el("div", { className: "meta" });
        meta.innerHTML = [
          `<span class="chip ${done.numeric_verified ? "ok" : "warn"}">${done.numeric_verified ? "أرقام مسندة ✓" : "تحقق جزئي"}</span>`,
          `<span class="chip">مصادر: ${done.citations}</span>`,
          `<span class="chip">${num(done.cost_egp, 4)} ج.م</span>`,
          done.fallback_used ? `<span class="chip warn">سقوط حتمي</span>` : "",
          `<span class="chip">${esc(done.provider ?? "—")}</span>`,
        ].join(" ");
        if (sources.length) {
          const button = el("button", { className: "ghost" }, "عرض المصادر");
          button.style.cssText = "padding:1px 10px;font-size:.72rem;margin-inline-start:6px";
          button.addEventListener("click", () => openDrawer(sources));
          meta.appendChild(button);
        }
        bubble.appendChild(meta);
        chatLog.scrollTop = chatLog.scrollHeight;
      } else if (eventName === "error") {
        bubble.textContent = `تعذّر إكمال الطلب: ${String(data.message ?? "")}`;
        bubble.classList.add("user");
      }
    });
  } catch (error) {
    fail(error);
    bubble.textContent = "تعذّر الاتصال بالخادم.";
  } finally {
    sendButton.disabled = false;
  }
}

$("#chat-send").addEventListener("click", () => void send());
$<HTMLTextAreaElement>("#chat-input").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); void send(); }
});

/* ------------------------------ Citations Drawer ------------------------- */
function openDrawer(sources: SearchHit[]): void {
  const drawer = $("#drawer");
  $(".drawer-body").innerHTML = sources.map((s, i) => `
    <div class="list-item">
      <div class="row" style="justify-content:space-between">
        <b>${i + 1}. ${esc(s.filename)}</b>
        <span class="chip">ص ${esc(s.page ?? "?")}</span>
      </div>
      <div class="muted" style="font-size:.8rem">${esc(s.section_path ?? "")}</div>
      <p style="font-size:.86rem;margin:6px 0">${esc(s.snippet)}</p>
      <span class="chip">درجة ${num(s.score, 3)}</span>
    </div>`).join("") || "<p class='muted'>لا مصادر.</p>";
  drawer.hidden = false;
}
$("#drawer-close").addEventListener("click", () => { $("#drawer").hidden = true; });

/* --------------------------------- التصدير ------------------------------- */
async function download(format: "xlsx" | "pdf"): Promise<void> {
  if (!lastAnswer) { toast("اطرح سؤالاً أولاً ليكون للإجابة ما يُصدَّر"); return; }
  try {
    const blob = await api.exportReport(format, "تقرير موثّق من مساحة العمل", lastAnswer, lastSources);
    const url = URL.createObjectURL(blob);
    const link = el("a", { href: url } as Partial<HTMLAnchorElement>) as HTMLAnchorElement;
    link.download = `تقرير.${format}`;
    link.click();
    URL.revokeObjectURL(url);
    toast(`تم توليد ملف ${format.toUpperCase()} مع ختم التدقيق`);
  } catch (error) { fail(error); }
}
$("#export-xlsx").addEventListener("click", () => void download("xlsx"));
$("#export-pdf").addEventListener("click", () => void download("pdf"));

/* ---------------------------------- الرفع --------------------------------- */
$("#upload-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const fileInput = $<HTMLInputElement>("#upload-file");
  const file = fileInput.files?.[0];
  if (!file) { toast("اختر ملفاً أولاً"); return; }
  const tags = $<HTMLInputElement>("#upload-tags").value.trim();
  if (!tags) { toast("وسوم الصلاحيات إلزامية (fail-closed)"); return; }
  try {
    const result = await api.uploadDocument(file, tags, $<HTMLInputElement>("#upload-date").value);
    toast(`تمت فهرسة «${result.filename}» — ${result.chunks} مقطعاً`);
    fileInput.value = "";
  } catch (error) { fail(error); }
});

/* --------------------------------- HITL ---------------------------------- */
function renderHitl(items: HitlRequest[], canApprove: boolean): void {
  $(".hitl-list").innerHTML = items.map((item) => `
    <div class="list-item" data-id="${esc(item.id)}">
      <div class="row" style="justify-content:space-between">
        <b>${esc(item.tool)}</b><span class="chip warn">${esc(item.state)}</span>
      </div>
      <div class="muted" style="font-size:.82rem">${esc(item.reason || "بلا سبب مذكور")}</div>
      ${canApprove ? `<div class="row" style="margin-top:8px">
        <button class="primary approve" data-id="${esc(item.id)}" style="padding:5px 14px">موافقة</button>
        <button class="ghost reject" data-id="${esc(item.id)}" style="padding:5px 14px">رفض</button>
      </div>` : `<div class="muted" style="font-size:.78rem;margin-top:6px">بانتظار موافقة مسؤول</div>`}
    </div>`).join("") || "<p class='muted'>لا طلبات معلّقة.</p>";

  document.querySelectorAll<HTMLButtonElement>(".approve").forEach((b) =>
    b.addEventListener("click", async () => {
      try { await api.hitlApprove(b.dataset.id as string); toast("تمت الموافقة (سُجّلت في سلسلة التدقيق)"); await loadHitl(); }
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
$("#hitl-request").addEventListener("click", async () => {
  try {
    await api.hitlCreate("export_report", "تصدير تقرير مالي موثّق");
    toast("أُنشئ طلب موافقة");
    await loadHitl();
  } catch (error) { fail(error); }
});

/* ============================ 2) لوحة الإدارة ============================= */
function adminNotice(message: string | null): void {
  let node = document.querySelector("#admin-notice") as HTMLElement | null;
  if (!message) { node?.remove(); return; }
  if (!node) {
    node = el("div", { className: "card" });
    node.id = "admin-notice";
    node.style.cssText = "border-color:#f0d6ae;background:#fdf6ea";
    $("#view-admin").prepend(node);
  }
  node.innerHTML = `<b>صلاحيات غير كافية</b><div class="muted" style="font-size:.86rem">${esc(message)}</div>`;
}

const ADMIN_ROLES = new Set(["tenant_admin", "admin", "auditor"]);

async function loadAdmin(): Promise<void> {
  if (!ADMIN_ROLES.has(getRole())) {
    adminNotice("هذه اللوحة متاحة لدور «مدير النظام / مراجع» فقط. غيّر الهوية من الشريط العلوي.");
    $("#providers").innerHTML = "<tr><td colspan='6' class='muted'>—</td></tr>";
    $("#audit").innerHTML = "<tr><td colspan='6' class='muted'>—</td></tr>";
    $("#kpi").innerHTML = "";
    $("#chain-result").textContent = "";
    return;
  }
  adminNotice(null);
  await Promise.allSettled([loadProviders(), loadAudit(), loadKpi()]);
}

async function loadProviders(): Promise<void> {
  try {
    const providers = await api.providers();
    $("#providers").innerHTML = providers.map((p: Provider) => `
      <tr data-id="${esc(p.id)}">
        <td><b>${esc(p.display_name)}</b><div class="mono muted">${esc(p.slug)}</div></td>
        <td class="mono" style="font-size:.76rem">${esc(p.base_url)}</td>
        <td><span class="chip">${esc(p.sovereignty_tier)}</span></td>
        <td><span class="chip ${p.status === "active" ? "ok" : "warn"}">${esc(p.status)}</span></td>
        <td class="mono">${esc(p.api_key_masked || "••••")}</td>
        <td>
          <button class="ghost test" data-id="${esc(p.id)}" style="padding:3px 10px">اختبار</button>
          <button class="ghost toggle" data-id="${esc(p.id)}" style="padding:3px 10px">${p.status === "active" ? "تعطيل" : "تفعيل"}</button>
        </td>
      </tr>`).join("") || "<tr><td colspan='6' class='muted'>لا مزوّدون مسجّلون.</td></tr>";

    document.querySelectorAll<HTMLButtonElement>(".test").forEach((b) =>
      b.addEventListener("click", async () => {
        b.disabled = true; b.textContent = "جارٍ…";
        try {
          const result = await api.testProvider(b.dataset.id as string);
          toast(`الاتصال: ${result.ok ? "ناجح" : "فاشل"} — ${result.latency_ms}ms — ${result.models.length} نموذج`);
        } catch (error) { fail(error); }
        finally { b.disabled = false; b.textContent = "اختبار"; }
      }));
    document.querySelectorAll<HTMLButtonElement>(".toggle").forEach((b) =>
      b.addEventListener("click", async () => {
        const id = b.dataset.id as string;
        const active = b.textContent?.includes("تعطيل");
        try {
          if (active) { await api.disableProvider(id); toast("تم تعطيل المزوّد"); }
          else { await api.patchProvider(id, { status: "active" }); toast("تم تفعيل المزوّد"); }
          await loadProviders();
        } catch (error) { fail(error); }
      }));
  } catch (error) {
    $("#providers").innerHTML = `<tr><td colspan="6" class="muted">${esc((error as Error).message)} — تحتاج دور مدير/مراجع</td></tr>`;
  }
}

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
    ($("#p-key") as HTMLInputElement).value = "";   // لا نُبقي المفتاح في الصفحة
    toast("تم تسجيل المزوّد (المفتاح مختوم AES-256-GCM)");
    await loadProviders();
  } catch (error) { fail(error); }
});

async function loadAudit(): Promise<void> {
  try {
    const entries: AuditEntry[] = await api.audit(40);
    $("#audit").innerHTML = entries.map((e) => `
      <tr>
        <td class="mono">${e.seq}</td>
        <td>${esc(e.action)}</td>
        <td>${esc(e.model_name ?? "—")}</td>
        <td>${esc(e.sovereignty_tier ?? "—")}</td>
        <td class="mono">${num(e.cost_egp ?? 0, 4)}</td>
        <td class="mono muted" title="${esc(e.entry_hash)}">${esc(String(e.entry_hash).slice(0, 12))}…</td>
      </tr>`).join("") || "<tr><td colspan='6' class='muted'>السجل فارغ.</td></tr>";
  } catch (error) {
    $("#audit").innerHTML = `<tr><td colspan="6" class="muted">${esc((error as Error).message)}</td></tr>`;
  }
}

$("#verify-chain").addEventListener("click", async () => {
  try {
    const result = await api.verifyChain();
    const box = $("#chain-result");
    box.className = `chip ${result.valid ? "ok" : "err"}`;
    box.textContent = result.valid
      ? `السلسلة سليمة — ${result.entries_checked} سجلاً`
      : `كسر عند السجل ${result.first_broken_seq}`;
  } catch (error) { fail(error); }
});

async function loadKpi(): Promise<void> {
  try {
    const [health, budget] = await Promise.all([api.health(), api.budget()]);
    const noCap = !budget.cap_egp || budget.cap_egp <= 0;
    const remaining = noCap ? "بلا سقف" : num(budget.remaining_egp ?? 0, 2);
    $("#kpi").innerHTML = `
      <div class="box"><small class="muted">الإصدار</small><b>${esc(health.version)}</b></div>
      <div class="box"><small class="muted">وضع الخروج</small><b>${esc(health.egress_mode)}</b></div>
      <div class="box"><small class="muted">المصروف (ج.م)</small><b>${num(budget.spent_egp, 2)}</b></div>
      <div class="box"><small class="muted">المتبقي من السقف</small><b>${remaining}</b></div>`;
  } catch { /* لوحة القراءة قد تُحجب عن غير المدير */ }
}

/* --------------------------------- بدء التشغيل --------------------------- */
async function refreshAll(): Promise<void> {
  await loadHitl();
  try { await api.health(); } catch { toast("الخادم غير متاح — راجع LOCAL_RUNBOOK"); }
}
void refreshAll();
void loadAdmin();
