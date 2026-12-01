"use strict";

function toast(text) {
  const el = document.getElementById("toast");
  el.textContent = text;
  el.hidden = false;
  el.classList.remove("busy");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => { el.hidden = true; }, 3500);
}

/* A message that stays until the server answers (the server may take a few seconds). */
function busy(text) {
  const el = document.getElementById("toast");
  clearTimeout(toast._t);
  el.textContent = text;
  el.classList.add("busy");
  el.hidden = false;
  return () => { el.hidden = true; el.classList.remove("busy"); };
}

/* ---------------- Offline queue ----------------
   Without internet, lesson marks are stored on the phone and sent as soon as
   the connection is back. Other changes (students, settings) need the network. */
const QUEUE_KEY = "tl-queue";
const QUEUEABLE = ["/api/mark"];

function readQueue() {
  try { return JSON.parse(localStorage.getItem(QUEUE_KEY) || "[]"); } catch (e) { return []; }
}
function writeQueue(items) {
  try { localStorage.setItem(QUEUE_KEY, JSON.stringify(items)); } catch (e) { /* no storage */ }
  showQueueBanner();
}
function showQueueBanner() {
  const n = readQueue().length;
  let el = document.getElementById("offline-banner");
  if (!n && navigator.onLine && !el) return;
  if (!el) {
    el = document.createElement("div");
    el.id = "offline-banner";
    el.className = "banner warn offline-banner";
    document.querySelector("main")?.prepend(el);
  }
  if (n) {
    el.hidden = false;
    el.textContent = (navigator.onLine ? "Синхронізую " : "Немає інтернету. Чекають надсилання: ") +
      n + " " + (n === 1 ? "позначка" : "позначки") + ".";
  } else if (!navigator.onLine) {
    el.hidden = false;
    el.textContent = "Немає інтернету — показано збережену версію сторінки.";
  } else {
    el.hidden = true;
  }
}
let flushing = false;
async function flushQueue() {
  if (flushing || !navigator.onLine) { showQueueBanner(); return; }
  let items = readQueue();
  if (!items.length) { showQueueBanner(); return; }
  flushing = true;
  let sent = 0;
  while (items.length) {
    const item = items[0];
    try {
      const res = await fetch(item.url, {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-Requested-With": "tl" },
        body: JSON.stringify(item.body),
      });
      if (res.status === 401) break;           // sign-in needed — try later
      items.shift();                          // 2xx or a data error — do not retry
      if (res.ok) sent++;
      writeQueue(items);
    } catch (e) { break; }                     // the network is gone again
  }
  flushing = false;
  showQueueBanner();
  if (sent && !items.length) { toast("Офлайн-позначки збережено"); setTimeout(reloadKeepingScroll, 600); }
}
window.addEventListener("online", flushQueue);
window.addEventListener("offline", showQueueBanner);
document.addEventListener("DOMContentLoaded", () => { showQueueBanner(); flushQueue(); });

if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => navigator.serviceWorker.register("/sw.js").catch(() => {}));
}
document.addEventListener("submit", (ev) => {
  if (ev.target.action && ev.target.action.endsWith("/logout")) {
    try { localStorage.removeItem(QUEUE_KEY); } catch (e) { /* */ }
    if (window.caches) caches.keys().then((ks) => ks.forEach((k) => caches.delete(k)));
  }
});

async function api(url, body) {
  let res;
  try {
    res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Requested-With": "tl" },
      body: JSON.stringify(body),
      credentials: "same-origin",
    });
  } catch (e) {
    if (QUEUEABLE.includes(url)) {
      const items = readQueue().filter((i) => !(i.url === url && i.body.event_id === body.event_id));
      items.push({ url, body, at: Date.now() });
      writeQueue(items);
      return { ok: true, queued: true };
    }
    throw new Error("Немає з'єднання з сервером");
  }
  let data = {};
  try { data = await res.json(); } catch (e) { /* empty response */ }
  if (res.status === 401) { location.href = "/login"; throw new Error("login"); }
  if (!res.ok) { throw new Error(data.error || "Помилка збереження"); }
  return data;
}

function reloadKeepingScroll() {
  try { sessionStorage.setItem("tl-scroll", String(window.scrollY)); } catch (e) { /* no storage */ }
  location.reload();
}

(function restoreScroll() {
  try {
    const y = sessionStorage.getItem("tl-scroll");
    if (y !== null) {
      sessionStorage.removeItem("tl-scroll");
      window.addEventListener("load", () => window.scrollTo(0, Number(y)));
    }
  } catch (e) { /* no storage */ }
})();

/* ---------------- Schedule ---------------- */
function initSchedule() {
  const dlg = document.getElementById("mark");
  const form = document.getElementById("mark-form");
  if (!dlg) return;
  let current = null;

  function setStatus(value) {
    form.querySelectorAll('input[name="status"]').forEach((r) => { r.checked = r.value === (value || ""); });
    syncBoxes();
  }

  function syncBoxes() {
    const st = form.querySelector('input[name="status"]:checked')?.value || "";
    document.getElementById("cancel-box").hidden = st !== "cancelled";
    document.getElementById("attend-box").hidden = !(current && current.group && st === "done");
    const by = form.querySelector('input[name="cancelled_by"]:checked')?.value;
    const paid = st === "cancelled" && form.late.checked && (by === "student" || by === "parents");
    document.getElementById("cancel-hint").textContent = paid
      ? "Пізнє скасування учнем або батьками — урок оплачується повністю."
      : "Скасований урок не оплачується. Пізнє скасування учнем або батьками оплачується повністю.";
  }

  function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text) e.textContent = text;
    return e;
  }

  function open(lesson, preset) {
    current = lesson;
    document.getElementById("mark-title").textContent = lesson.title;
    document.getElementById("mark-when").textContent = lesson.date + ", " + lesson.time;
    for (const f of ["topic", "note", "homework", "next_plan"]) form[f].value = lesson[f] || "";
    form.format.value = lesson.format || "";
    form.trial.checked = !!lesson.trial;
    form.late.checked = !!lesson.late;
    form.querySelectorAll('input[name="cancelled_by"]').forEach((r) => { r.checked = r.value === lesson.cancelled_by; });

    const prev = document.getElementById("prev-box");
    prev.innerHTML = "";
    const p = lesson.prev;
    const prevReports = (p && p.reports) || [];
    if (p && (p.topic || p.homework || p.next_plan || prevReports.length)) {
      prev.append(el("div", "label", "Минулого разу, " + p.date));
      if (p.topic) prev.append(el("div", "", "Тема: " + p.topic));
      if (p.homework) prev.append(el("div", "", "ДЗ: " + p.homework));
      if (p.next_plan) prev.append(el("div", "", "План на цей урок: " + p.next_plan));
      for (const r of prevReports) prev.append(el("div", "pre", r.name + ": " + r.report));
      prev.hidden = false;
    } else {
      prev.hidden = true;
    }

    const box = document.getElementById("attend");
    box.innerHTML = "";
    for (const m of lesson.members) {
      const item = el("div", "attend-item");
      const row = el("div", "row attend-row");
      row.append(el("span", "grow", m.name));
      const sel = document.createElement("select");
      sel.dataset.child = m.id;
      for (const [v, t] of [["here", "був(ла)"], ["absent", "не був(ла)"], ["late", "пізно скасував(ла) — оплачується"]]) {
        const o = document.createElement("option");
        o.value = v; o.textContent = t;
        sel.append(o);
      }
      sel.value = m.absent ? (m.absent_late ? "late" : "absent") : "here";
      row.append(sel);
      // a report per child: in a group everyone works on their own thing
      const report = document.createElement("textarea");
      report.rows = 2;
      report.maxLength = 2000;
      report.dataset.report = m.id;
      report.value = m.report || "";
      report.placeholder = "Звіт: що робив(ла), як впорався(лась)";
      report.setAttribute("aria-label", "Звіт про " + m.name);
      item.append(row, report);
      box.append(item);
    }
    setStatus(preset !== undefined ? preset : lesson.status);
    dlg.showModal();
  }

  form.addEventListener("change", syncBoxes);

  const adlg = document.getElementById("admin-cancel");
  let adLesson = null;
  function openAdminCancel(lesson) {
    if (!adlg) return;
    adLesson = lesson;
    document.getElementById("ac-title").textContent = lesson.title;
    document.getElementById("ac-when").textContent = lesson.date + ", " + lesson.time;
    adlg.querySelectorAll('input[name="cancelled_by"]').forEach((r) => { r.checked = false; });
    adlg.querySelector('input[name="late"]').checked = false;
    adlg.showModal();
  }
  adlg?.querySelector("form").addEventListener("submit", async (ev) => {
    if (ev.submitter?.value !== "save") return;
    ev.preventDefault();
    const f = ev.target;
    const by = f.querySelector('input[name="cancelled_by"]:checked')?.value;
    if (!by) { toast("Вкажіть, хто скасував урок"); return; }
    try {
      await api("/api/mark", { event_id: adLesson.event_id, status: "cancelled", cancelled_by: by, late: f.late.checked });
      adlg.close();
      reloadKeepingScroll();
    } catch (e) { toast(e.message); }
  });

  async function save(lesson, overrides) {
    const st = overrides?.status !== undefined ? overrides.status
      : (form.querySelector('input[name="status"]:checked')?.value || "");
    const body = overrides ? {
      event_id: lesson.event_id, status: st || null, topic: lesson.topic, note: lesson.note,
      homework: lesson.homework, next_plan: lesson.next_plan, format: lesson.format || null,
      trial: lesson.trial, late: false, cancelled_by: null,
    } : {
      event_id: lesson.event_id,
      status: st || null,
      topic: form.topic.value, note: form.note.value, homework: form.homework.value,
      next_plan: form.next_plan.value, format: form.format.value || null,
      trial: form.trial.checked, late: form.late.checked,
      cancelled_by: form.querySelector('input[name="cancelled_by"]:checked')?.value || null,
    };
    if (!overrides && lesson.group) {
      const sels = [...document.querySelectorAll("#attend select")];
      body.absent = sels.filter((s) => s.value !== "here").map((s) => Number(s.dataset.child));
      body.absent_late = sels.filter((s) => s.value === "late").map((s) => Number(s.dataset.child));
      body.reports = Object.fromEntries(
        [...document.querySelectorAll("#attend textarea[data-report]")].map((t) => [t.dataset.report, t.value]));
    }
    if (body.status === "cancelled" && !body.cancelled_by) {
      throw new Error("Вкажіть, хто скасував урок");
    }
    const res = await api("/api/mark", body);
    if (res.queued) {
      Object.assign(lesson, body);
      for (const m of lesson.members) {
        if (body.reports && m.id in body.reports) m.report = body.reports[m.id];
      }
      toast("Немає інтернету — позначку збережено в телефоні");
      return false;
    }
    return true;
  }

  function markCardOffline(id, status) {
    const card = document.querySelector(`.lesson[data-id="${CSS.escape(id)}"]`);
    if (!card) return;
    card.classList.remove("todo", "done", "cancelled", "overdue");
    card.classList.add(status || "todo", "queued");
  }

  form.addEventListener("submit", async (ev) => {
    if (ev.submitter?.value !== "save") return;
    ev.preventDefault();
    try {
      const online = await save(current);
      dlg.close();
      if (online) reloadKeepingScroll(); else markCardOffline(current.event_id, current.status);
    } catch (e) { toast(e.message); }
  });

  document.addEventListener("click", async (ev) => {
    const compactCard = ev.target.closest(".compact .lesson");
    if (compactCard && !ev.target.closest("a, button, summary, input, select, textarea")) {
      compactCard.classList.toggle("expanded");
      return;
    }
    const btn = ev.target.closest("[data-act]");
    if (!btn) return;
    const card = btn.closest(".lesson");
    const lesson = window.LESSONS[card.dataset.id];
    if (!lesson) return;
    const act = btn.dataset.act;
    if (act === "admin-cancel") { openAdminCancel(lesson); return; }
    if (act === "admin-restore") {
      if (!confirm("Повернути урок? Він знову стане «не позначеним».")) return;
      try { await api("/api/mark", { event_id: lesson.event_id, status: null }); reloadKeepingScroll(); }
      catch (e) { toast(e.message); }
      return;
    }
    if (act === "done" && !lesson.group) {
      btn.disabled = true;
      try {
        const online = await save(lesson, { status: "done" });
        if (online) reloadKeepingScroll(); else markCardOffline(lesson.event_id, "done");
      } catch (e) { toast(e.message); btn.disabled = false; }
    } else if (act === "done") {
      open(lesson, "done");
    } else if (act === "cancel") {
      open(lesson, "cancelled");
    } else {
      open(lesson);
    }
  });
}

/* ---------------- Students ---------------- */
/* Long option lists (merge with another title / child) are sent once per page in a <template>
   and copied into a select only when its card is opened, so the page stays light with many students. */
function fillLazySelect(sel) {
  if (sel.dataset.filled) return;
  const tpl = document.getElementById(sel.dataset.fill);
  if (!tpl) return;
  for (const o of tpl.content.children) {
    if (o.value !== sel.dataset.self) sel.appendChild(o.cloneNode(true));
  }
  sel.dataset.filled = "1";
}
// "toggle" does not bubble, so listen in the capture phase
document.addEventListener("toggle", (e) => {
  if (e.target.open) e.target.querySelectorAll("select[data-fill]").forEach(fillLazySelect);
}, true);
document.addEventListener("focusin", (e) => {
  if (e.target.matches && e.target.matches("select[data-fill]")) fillLazySelect(e.target);
});

function initStudents() {
  const titleOf = (el) => el.closest("[data-title]")?.dataset.title;

  let pending = false;
  async function post(url, body, reload = true, btn = null) {
    if (pending && reload) return;            // a second click while the server is still busy
    pending = reload;
    if (btn) btn.disabled = true;
    const done = reload ? busy("Зберігаю… сторінка оновиться сама") : null;
    try {
      await api(url, body);
      if (reload) reloadKeepingScroll(); else toast("Збережено");
    } catch (e) {
      if (done) done();
      if (btn) btn.disabled = false;
      pending = false;
      toast(e.message);
    }
  }

  document.addEventListener("change", (ev) => {
    const el = ev.target;
    const tid = titleOf(el);
    if (el.dataset.field === "color" && tid) post(`/api/title/${tid}`, { color: el.value }, true);
    if (el.dataset.field === "hidden" && tid) post(`/api/title/${tid}`, { hidden: el.checked }, true);
    if (el.dataset.field === "price" && tid) post(`/api/title/${tid}`, { price: el.value }, false);
    if (["meet_url", "board_url", "format"].includes(el.dataset.field) && tid) {
      post(`/api/title/${tid}`, { [el.dataset.field]: el.value }, false);
    }
    if (el.dataset.hours && tid) post(`/api/title/${tid}`, { member_hours: { [el.dataset.hours]: el.value } }, false);
    if (el.dataset.cfield) {
      const cid = el.closest("[data-child-id]").dataset.childId;
      post(`/api/child/${cid}`, { [el.dataset.cfield]: el.value }, false);
    }
  });

  document.addEventListener("click", (ev) => {
    const el = ev.target;
    const tid = titleOf(el);
    if (el.dataset.childStatus) {
      const cid = document.querySelector("[data-child-id]")?.dataset.childId;
      if (cid) post(`/api/child/${cid}`, { status: el.dataset.childStatus }, true, el);
      return;
    }
    if (el.dataset.remove && tid) {
      if (confirm("Прибрати дитину з цієї назви?")) post(`/api/title/${tid}`, { remove_member: el.dataset.remove }, true, el);
    } else if (el.hasAttribute("data-add-btn") && tid) {
      const input = el.closest(".row").querySelector("[data-add]");
      if (input.value.trim()) post(`/api/title/${tid}`, { add_member: input.value.trim() }, true, el);
    } else if (el.hasAttribute("data-merge-btn") && tid) {
      const sel = el.closest(".row").querySelector("[data-merge]");
      if (sel.value && confirm("Об'єднати? Уроки цієї назви рахуватимуться як вибрана назва.")) {
        post(`/api/title/${tid}`, { merge_into: sel.value }, true, el);
      }
    } else if (el.dataset.unmerge) {
      post(`/api/title/${el.dataset.unmerge}`, { unmerge: true }, true, el);
    } else if (el.hasAttribute("data-cmerge-btn")) {
      const cid = el.closest("[data-child-id]").dataset.childId;
      const sel = el.closest(".row").querySelector("[data-cmerge]");
      if (sel.value && confirm("Об'єднати двох дітей в одну? ПІБ і клас збережуться.")) {
        post(`/api/child/${cid}`, { merge_into: sel.value }, true, el);
      }
    }
  });
}

/* ---------------- Admin: teacher ---------------- */
function initAdminTeacher() {
  const out = document.getElementById("parent-price");
  const num = (v) => Number(String(v).replace(",", ".").replace(/\s/g, ""));
  const fmt = (v) => (Math.round(v * 100) / 100).toLocaleString("uk-UA");
  function recalc() {
    const ind = num(document.querySelector('[data-rate="ind"]').value);
    const grp = num(document.querySelector('[data-rate="grp"]').value);
    const share = num(document.querySelector('[data-rate="share"]').value) / 100;
    if (!(share >= 0 && share < 1) || isNaN(ind) || isNaN(grp)) { out.textContent = ""; return; }
    const pi = Math.round(ind / (1 - share)), pg = Math.round(grp / (1 - share));
    out.textContent = `Батьки платять: інд. ${fmt(pi)} грн/год, пара/група ${fmt(pg)} грн/год з дитини. ` +
      `Школі: ${fmt(pi - ind)} та ${fmt(pg - grp)} грн.`;
  }
  document.querySelectorAll("[data-rate]").forEach((i) => i.addEventListener("input", recalc));
  recalc();

  document.querySelectorAll("[data-admin-price]").forEach((input) => {
    input.addEventListener("change", async () => {
      try {
        await api("/api/admin/title-price", { title_id: Number(input.dataset.adminPrice), user_id: Number(input.dataset.user), price: input.value });
        toast("Збережено");
      } catch (e) { toast(e.message); }
    });
  });

  const ym = document.querySelector("[data-ym]");
  if (ym) {
    ym.addEventListener("change", () => {
      const rem = ym.selectedOptions[0].dataset.remaining || "";
      const amount = ym.form.amount;
      amount.value = num(rem) > 0 ? rem : "";
    });
  }
}

/* ---------------- Month: copying ---------------- */
function initMonthCopy() {
  const btn = document.getElementById("copy-month");
  const src = document.getElementById("month-data");
  if (!btn || !src) return;
  const data = JSON.parse(src.textContent);
  const num = (v) => String(Math.round(v * 100) / 100).replace(".", ",");
  const money = (v) => Math.round(v).toLocaleString("uk-UA");
  const esc = (s) => String(s).replace(/[&<>"]/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[ch]));

  function asText() {
    const lines = [`${data.title} — проведені уроки (${data.teacher})`, ""];
    let last = null;
    for (const r of data.rows) {
      if (r.name !== last) {
        lines.push(r.name + (r.grade ? `, ${r.grade} кл.` : ""));
        last = r.name;
      }
      let line = `  ${r.kind}: ${r.dates.join(", ") || "—"}`;
      if (r.late.length) line += `; пізні скасування: ${r.late.join(", ")}`;
      line += ` — ${num(r.hours)} год — ${money(r.amount)} грн`;
      lines.push(line);
    }
    lines.push("", `Разом: ${money(data.total)} грн`);
    return lines.join("\n");
  }

  function asHtml() {
    const head = ["ПІБ", "Клас", "Де", "Дати", "Пізні скасування", "Год", "Сума, грн"];
    const rows = data.rows.map((r) => [r.name, r.grade, r.kind, r.dates.join(", "), r.late.join(", "),
      num(r.hours), String(Math.round(r.amount))]);
    rows.push(["Разом", "", "", "", "", "", String(Math.round(data.total))]);
    const tr = (cells, tag) => "<tr>" + cells.map((c) => `<${tag}>${esc(c)}</${tag}>`).join("") + "</tr>";
    return "<table>" + tr(head, "th") + rows.map((r) => tr(r, "td")).join("") + "</table>";
  }

  function childLine(id) {
    const rows = data.rows.filter((r) => r.child === id);
    if (!rows.length) return "";
    const r0 = rows[0];
    const parts = rows.map((r) => {
      let s = `${r.kind}: ${r.dates.join(", ") || "—"}`;
      if (r.late.length) s += `; пізні скасування: ${r.late.join(", ")}`;
      return `${s} — ${num(r.hours)} год — ${money(r.amount)} грн`;
    });
    return `${r0.name}${r0.grade ? `, ${r0.grade} кл.` : ","} ${parts.join("; ")}`;
  }

  async function copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (e) {
      const ta = document.createElement("textarea");
      ta.value = text;
      document.body.append(ta);
      ta.select();
      const ok = document.execCommand("copy");
      ta.remove();
      return ok;
    }
  }

  document.querySelectorAll("[data-copy-child]").forEach((b) => {
    b.addEventListener("click", async () => {
      const line = childLine(Number(b.dataset.copyChild));
      toast(line && await copyText(line) ? "Скопійовано: " + line : "Не вдалося скопіювати");
    });
  });

  btn.addEventListener("click", async () => {
    if (!data.rows.length) { toast("Ще немає проведених уроків за цей місяць"); return; }
    const text = asText();
    try {
      if (window.ClipboardItem && navigator.clipboard?.write) {
        await navigator.clipboard.write([new ClipboardItem({
          "text/plain": new Blob([text], { type: "text/plain" }),
          "text/html": new Blob([asHtml()], { type: "text/html" }),
        })]);
      } else {
        await navigator.clipboard.writeText(text);
      }
      toast("Скопійовано");
    } catch (e) {
      // fallback for old browsers
      const ta = document.createElement("textarea");
      ta.value = text;
      document.body.append(ta);
      ta.select();
      const ok = document.execCommand("copy");
      ta.remove();
      toast(ok ? "Скопійовано" : "Не вдалося скопіювати");
    }
  });
}
