/* Safe, zero-dependency, DOM-only Markdown renderer (zero innerHTML / zero XSS). */

const INLINE_SOURCE =
  "(`[^`\\n]+`)|(\\[([^\\]\\n]+)\\]\\(((?:[^()\\s]+|\\([^()\\s]*\\))+)\\))|(\\*\\*(?=\\S)(.+?)(?<=\\S)\\*\\*|__(?=\\S)(.+?)(?<=\\S)__)|((?<!\\*)\\*(?=\\S)([^\\*\\n]+?)(?<=\\S)\\*(?!\\*))";
const SAFE_URL_RE = /^https?:\/\/[^\s<>"']+$/i;
const TABLE_SEP_RE = /^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?\s*$/;
const HEADING_RE = /^(#{1,6})\s+(.+)$/;
const UL_RE = /^\s*[-*•]\s+(.+)$/;
const OL_RE = /^\s*(?:\*\*)?(\d+)[.)](?:\*\*)?\s+(.+)$/;
const HR_RE = /^\s*(?:---+|\*\*\*+)\s*$/;

function splitTableRow(line: string): string[] {
  let s = line.trim();
  if (s.startsWith("|")) s = s.slice(1);
  if (s.endsWith("|")) s = s.slice(0, -1);
  return s.split("|").map((cell) => cell.trim());
}

function appendInline(parent: HTMLElement, text: string): void {
  const inlineRe = new RegExp(INLINE_SOURCE, "g");
  let offset = 0;
  let match: RegExpExecArray | null;
  while ((match = inlineRe.exec(text)) !== null) {
    if (match.index > offset) {
      parent.appendChild(document.createTextNode(text.slice(offset, match.index)));
    }
    if (match[1]) {
      const code = document.createElement("code");
      code.dir = "ltr";
      code.textContent = match[1].slice(1, -1);
      parent.appendChild(code);
    } else if (match[2]) {
      const label = match[3] ?? "";
      const url = match[4] ?? "";
      if (SAFE_URL_RE.test(url)) {
        const a = document.createElement("a");
        a.href = url;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        appendInline(a, label);
        parent.appendChild(a);
      } else {
        appendInline(parent, label);
      }
    } else if (match[5]) {
      const strong = document.createElement("strong");
      appendInline(strong, match[5].slice(2, -2));
      parent.appendChild(strong);
    } else if (match[8]) {
      const em = document.createElement("em");
      appendInline(em, match[8].slice(1, -1));
      parent.appendChild(em);
    }
    offset = match.index + match[0].length;
  }
  if (offset < text.length) {
    parent.appendChild(document.createTextNode(text.slice(offset)));
  }
}

export function renderMarkdown(container: HTMLElement, markdown: string): void {
  const frag = document.createDocumentFragment();
  const normalized = (markdown ?? "").replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  if (!normalized.trim()) {
    container.replaceChildren(document.createTextNode("\u2026"));
    return;
  }

  const lines = normalized.split("\n");
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();
    if (!trimmed) {
      i += 1;
      continue;
    }

    if (trimmed.startsWith("```")) {
      const codeLines: string[] = [];
      i += 1;
      while (i < lines.length && !lines[i].trim().startsWith("```")) {
        codeLines.push(lines[i]);
        i += 1;
      }
      if (i < lines.length) i += 1;
      const pre = document.createElement("pre");
      pre.dir = "ltr";
      const code = document.createElement("code");
      code.textContent = codeLines.join("\n");
      pre.appendChild(code);
      frag.appendChild(pre);
      continue;
    }

    if (HR_RE.test(line)) {
      frag.appendChild(document.createElement("hr"));
      i += 1;
      continue;
    }

    const hm = HEADING_RE.exec(trimmed);
    if (hm) {
      const tag = hm[1].length <= 2 ? "h3" : "h4";
      const heading = document.createElement(tag);
      appendInline(heading, hm[2].trim());
      frag.appendChild(heading);
      i += 1;
      continue;
    }

    if (line.includes("|") && i + 1 < lines.length && TABLE_SEP_RE.test(lines[i + 1])) {
      const headers = splitTableRow(line);
      i += 2;
      const table = document.createElement("table");
      table.className = "md-table";
      const thead = document.createElement("thead");
      const htr = document.createElement("tr");
      headers.forEach((h) => {
        const th = document.createElement("th");
        appendInline(th, h);
        htr.appendChild(th);
      });
      thead.appendChild(htr);
      table.appendChild(thead);
      const tbody = document.createElement("tbody");
      while (i < lines.length && lines[i].includes("|") && lines[i].trim()) {
        const tr = document.createElement("tr");
        splitTableRow(lines[i]).forEach((cell) => {
          const td = document.createElement("td");
          appendInline(td, cell);
          tr.appendChild(td);
        });
        tbody.appendChild(tr);
        i += 1;
      }
      table.appendChild(tbody);
      frag.appendChild(table);
      continue;
    }

    if (UL_RE.test(line)) {
      const ul = document.createElement("ul");
      while (i < lines.length) {
        const um = UL_RE.exec(lines[i]);
        if (!um) break;
        const li = document.createElement("li");
        appendInline(li, um[1]);
        ul.appendChild(li);
        i += 1;
      }
      frag.appendChild(ul);
      continue;
    }

    const omFirst = OL_RE.exec(line);
    if (omFirst) {
      const ol = document.createElement("ol");
      const start = Number(omFirst[1]);
      if (start !== 1) ol.start = start;
      while (i < lines.length) {
        const om = OL_RE.exec(lines[i]);
        if (!om) break;
        const li = document.createElement("li");
        appendInline(li, om[2]);
        ol.appendChild(li);
        i += 1;
      }
      frag.appendChild(ol);
      continue;
    }

    const para = document.createElement("p");
    let first = true;
    while (i < lines.length) {
      const cur = lines[i];
      const curTrim = cur.trim();
      if (
        !curTrim ||
        curTrim.startsWith("```") ||
        HR_RE.test(cur) ||
        HEADING_RE.test(curTrim) ||
        UL_RE.test(cur) ||
        OL_RE.test(cur) ||
        (cur.includes("|") && i + 1 < lines.length && TABLE_SEP_RE.test(lines[i + 1]))
      ) {
        break;
      }
      if (!first) para.appendChild(document.createElement("br"));
      appendInline(para, curTrim);
      first = false;
      i += 1;
    }
    if (!first) frag.appendChild(para);
  }

  container.replaceChildren(frag);
}
