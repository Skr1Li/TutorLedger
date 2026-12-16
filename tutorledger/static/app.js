"use strict";

/* The service worker marks a saved copy of a page with <meta name="tl-saved"> (an inline script would not run:
   the Content-Security-Policy allows only scripts with the page's nonce). */
if (document.querySelector('meta[name="tl-saved"]')) window.TL_SAVED = true;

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

/* iPadOS Safari introduces itself as a Mac; a Mac has no touch screen. The server reads this cookie
   to show the device as an iPad in the sessions list. */
(function markIpad() {
  try {
    if (/Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1 && !/(^|; )tl_ipad=1/.test(document.cookie)) {
      document.cookie = "tl_ipad=1; path=/; max-age=31536000; SameSite=Lax" + (location.protocol === "https:" ? "; Secure" : "");
    }
  } catch (e) { /* cookies disabled */ }
})();

/* Telegram's built-in browser: the server guesses it from the User-Agent, Telegram itself adds this object */
document.addEventListener("DOMContentLoaded", () => {
  const note = document.getElementById("inapp-note");
  if (note && (window.TelegramWebviewProxy || window.TelegramWebview)) note.hidden = false;
});

/* «Зв'язатися»: each child's contacts are on the page once, in <template id="ct-N"> (schedule, admin grid);
   the button copies the ones it needs into the shared dialog. Links are built on the server (contacts.py). */
document.addEventListener("click", (ev) => {
  const btn = ev.target.closest?.("[data-contact]");
  const dlg = document.getElementById("contact-sheet");
  if (!btn || !dlg) return;
  const parts = btn.dataset.contact.split(",").map((id) => document.getElementById("ct-" + id)).filter(Boolean);
  document.getElementById("contact-sheet-body").replaceChildren(...parts.map((t) => t.content.cloneNode(true)));
  dlg.showModal();
});
document.addEventListener("DOMContentLoaded", () => {
  const dlg = document.getElementById("contact-sheet");
  if (dlg) dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); });   // a tap on the backdrop
});

/* Behaviour that used to sit in inline attributes (onsubmit=…, onchange=…). The Content-Security-Policy runs no
   inline handlers, so pages declare it with data- attributes and it is handled here:
   data-confirm    — on a form: ask before sending it;
   data-require    — on a form: send it only when this field has a value (e.g. a student is picked);
   data-busy       — on a form: lock the pressed button with this text while the page is being sent, so a double
                     click does not record a payment or a lesson twice;
   data-autosubmit — on a select: send its form as soon as the choice changes;
   data-filter     — on a search field: hide the rows (this selector) whose data-key does not contain the text;
   data-nav        — on a button: "back" or "reload".
   Text in these attributes is data passed to confirm(), never code — unlike the old onsubmit="confirm('…')". */
document.addEventListener("submit", (ev) => {
  const form = ev.target;
  const need = form.dataset.require;
  if ((need && !form.elements[need]?.value) || (form.dataset.confirm && !confirm(form.dataset.confirm))) {
    ev.preventDefault();
    ev.stopImmediatePropagation();
    return;
  }
  if (form.dataset.busy) {
    // the pressed button, not the first one («Закрити», «45 хв»); after this event, because the browser collects the
    // fields once it ends and would leave out a button that is already disabled
    const btn = ev.submitter || form.querySelector('button:not([type="button"])');
    if (btn) setTimeout(() => { btn.disabled = true; btn.textContent = form.dataset.busy; });
  }
}, true);
document.addEventListener("change", (ev) => {
  const el = ev.target;
  if (el.matches?.("[data-autosubmit]") && el.form) el.form.submit();
});
document.addEventListener("input", (ev) => {
  const el = ev.target;
  if (!el.matches?.("[data-filter]")) return;
  const q = el.value.toLowerCase();
  document.querySelectorAll(el.dataset.filter).forEach((r) => { r.hidden = !!q && !r.dataset.key.includes(q); });
});
/* data-dialog="id" — a button opens that <dialog>; data-close — closes the dialog it sits in.
   ?add=1 / ?new=1 in the address (after switching the journal, or after an error) reopens the form. */
document.addEventListener("click", (ev) => {
  const open = ev.target.closest?.("[data-dialog]");
  const target = open && document.getElementById(open.dataset.dialog);
  if (target) { ev.preventDefault(); target.showModal(); }   // a link with data-dialog (the «Ще» tab) stays on the page
  if (ev.target.matches?.("dialog.menu-sheet")) ev.target.close();   // a tap on the backdrop closes the menu
  const close = ev.target.closest?.("[data-close]");
  if (close) close.closest("dialog")?.close();
});
document.addEventListener("DOMContentLoaded", () => {
  const q = new URLSearchParams(location.search);
  const id = q.has("add") ? "add-lesson" : q.has("new") ? "new-student" : "";
  const dlg = id && document.getElementById(id);
  if (!dlg) return;
  q.delete("add"); q.delete("new");
  history.replaceState(null, "", location.pathname + (q.toString() ? "?" + q : ""));
  dlg.showModal();
});
/* data-toggle="id" — a button (the (i) next to a label) shows or hides the element with that id */
document.addEventListener("click", (ev) => {
  const b = ev.target.closest?.("[data-toggle]");
  const el = b && document.getElementById(b.dataset.toggle);
  if (!el) return;
  el.hidden = !el.hidden;
  b.setAttribute("aria-expanded", String(!el.hidden));
});
/* «+ Урок»: the children sit behind one field (data-al-toggle) that opens the list; the field shows who is chosen */
function alChosen(form) {
  const names = [...form.querySelectorAll('input[name="child"]:checked')].map((x) => x.dataset.name);
  const out = form.querySelector(".al-chosen");
  if (!out) return;
  out.textContent = names.length ? names.join(", ") : "Виберіть дітей";
  out.classList.toggle("muted", !names.length);
}
function alOpen(form, open) {
  const list = form.querySelector("#al-list"), btn = form.querySelector("[data-al-toggle]");
  if (!list || !btn) return;
  list.hidden = !open;
  btn.setAttribute("aria-expanded", String(open));
  // with a mouse straight to the search; on a phone the keyboard would cover the list
  if (open && matchMedia("(pointer: fine)").matches) list.querySelector(".al-search")?.focus();
}
document.addEventListener("click", (ev) => {
  const t = ev.target.closest?.("[data-al-toggle], [data-al-done]");
  if (!t) return;
  const form = t.closest("form");
  alOpen(form, t.matches("[data-al-toggle]") ? form.querySelector("#al-list").hidden : false);
  if (t.matches("[data-al-done]")) form.querySelector("[data-al-toggle]").focus();
});
document.addEventListener("change", (ev) => {
  if (ev.target.matches?.('#add-lesson input[name="child"]')) alChosen(ev.target.form);
});
document.getElementById("add-lesson")?.addEventListener("close", (ev) => {
  const form = ev.target.querySelector('form[action="/lessons/add"]');
  if (form) { alOpen(form, false); alChosen(form); }
});

/* data-minutes — «+ Урок»: a quick length button fills the minutes field of its form */
document.addEventListener("click", (ev) => {
  const b = ev.target.closest?.("[data-minutes]");
  const field = b?.form?.elements.minutes;
  if (!field) return;
  field.value = b.dataset.minutes;
  field.dispatchEvent(new Event("input", { bubbles: true }));
});
/* data-clash — a form with a lesson's date, time and length («+ Урок», «Перенести»): warn about the teacher's other
   lessons at that time. Only a warning: the form can still be sent, and without internet it simply says nothing. */
function clashCheck(form) {
  clearTimeout(form._clash);
  const one = form.querySelector("[data-clash-one]"), rest = form.querySelector("[data-clash-rest]");
  const show = (el, text) => { if (el) { el.textContent = text; el.hidden = !text; } };
  const f = form.elements, run = form._clashRun = (form._clashRun || 0) + 1;
  form._clash = setTimeout(async () => {
    let res = { one: "", rest: "" };
    try {
      if (f.date.value && f.time.value) {
        res = await api("/api/lessons/clash", { date: f.date.value, time: f.time.value, minutes: f.minutes.value,
          event_id: f.event_id?.value || "", weekly: !!f.weekly?.checked, until: f.until?.value || "" });
      }
    } catch (e) { /* only a hint */ }
    if (run !== form._clashRun) return;                          // the fields have changed since
    show(one, res.one);
    show(rest, res.rest && "Якщо перенести й наступні — н" + res.rest.slice(1));      // «…, накладка: 24.12 о 17:00 — …»
  }, 300);
}
document.addEventListener("input", (ev) => {
  const form = ev.target.form;
  if (form?.matches("[data-clash]") && ["date", "time", "minutes", "weekly", "until"].includes(ev.target.name)) clashCheck(form);
});
/* Admin tabs on a phone scroll sideways: bring the open one into view */
document.addEventListener("DOMContentLoaded", () => {
  const nav = document.querySelector(".subnav"), on = nav?.querySelector("a.on");
  if (on && nav.scrollWidth > nav.clientWidth) nav.scrollLeft = on.offsetLeft - nav.offsetLeft - (nav.clientWidth - on.offsetWidth) / 2;
});
document.addEventListener("click", (ev) => {
  const b = ev.target.closest?.("[data-nav]");
  if (b?.dataset.nav === "back") history.back();
  else if (b?.dataset.nav === "reload") location.reload();
});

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
/* The server does not answer although there is internet: most likely the journal is being updated
   (the proxy answers 502–504 for a few minutes). TL_SAVED — the service worker served a saved copy of the page. */
let serverDown = !!window.TL_SAVED && navigator.onLine;
let downTimer = null;

function setServerDown(down) {
  serverDown = down;
  showQueueBanner();
  if (down && !downTimer) {
    downTimer = setInterval(async () => {
      try {
        const res = await fetch("/healthz", { cache: "no-store", credentials: "same-origin" });
        if (!res.ok) return;
      } catch (e) { return; }
      clearInterval(downTimer);
      downTimer = null;
      serverDown = false;
      if (window.TL_SAVED) { reloadKeepingScroll(); return; }   // replace the old copy with the real page
      showQueueBanner();
      flushQueue();
    }, 15000);
  }
}

/* The server may be switched off for the night (NIGHT_OFF, e.g. "01:00-07:00" in data-night on <body>):
   inside that window, Kyiv time, say so instead of "an update is going on". Returns the end time or "". */
function nightOffUntil() {
  const m = /^(\d\d:\d\d)-(\d\d:\d\d)$/.exec(document.body?.dataset.night || "");
  if (!m) return "";
  let now;
  try {
    now = new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/Kyiv", hour: "2-digit", minute: "2-digit",
                                             hourCycle: "h23" }).format(new Date());
  } catch (e) { return ""; }
  const [from, to] = [m[1], m[2]];
  const inside = from <= to ? now >= from && now < to : now >= from || now < to;
  return inside ? to : "";
}

function showQueueBanner() {
  const n = readQueue().length;
  let el = document.getElementById("offline-banner");
  if (!n && navigator.onLine && !serverDown && !el) return;
  if (!el) {
    el = document.createElement("div");
    el.id = "offline-banner";
    el.className = "banner warn offline-banner";
    document.querySelector("main")?.prepend(el);
  }
  const waiting = n ? " Чекають надсилання: " + n + " " + (n === 1 ? "позначка" : "позначки") + "." : "";
  if (!navigator.onLine) {
    el.textContent = n ? "Немає інтернету." + waiting : "Немає інтернету — показано збережену версію сторінки.";
  } else if (serverDown) {
    const until = nightOffUntil();
    el.textContent = (until ? "Журнал вимкнено на ніч, увімкнеться о " + until + ". "
                            : "Журнал зараз не відповідає — найімовірніше, йде оновлення (кілька хвилин). ") +
      (window.TL_SAVED ? "Показано збережену версію сторінки, вона оновиться сама. " : "") +
      "Позначки збережуться в телефоні й надішлються, щойно журнал запрацює." + waiting;
  } else if (n) {
    el.textContent = "Синхронізую " + n + " " + (n === 1 ? "позначка" : "позначки") + ".";
  } else {
    el.hidden = true;
    return;
  }
  el.hidden = false;
}
let flushing = false;
async function flushQueue() {
  if (flushing || !navigator.onLine) { showQueueBanner(); return; }
  let items = readQueue();
  if (!items.length) { showQueueBanner(); return; }
  flushing = true;
  let sent = 0, refused = 0;
  while (items.length) {
    const item = items[0];
    try {
      const res = await fetch(item.url, {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-Requested-With": "tl" },
        body: JSON.stringify(item.body),
      });
      if (res.status === 401) break;           // sign-in needed — try later
      if (res.status >= 500) { setServerDown(true); break; }   // the server is down or busy — try later
      items.shift();                          // 2xx or a data error — do not retry
      if (res.ok) sent++; else refused++;
      writeQueue(items);
    } catch (e) {                              // the network is gone again
      if (navigator.onLine) setServerDown(true);
      break;
    }
  }
  flushing = false;
  showQueueBanner();
  if (refused) {
    // the server refused them (the lesson was moved or deleted in the calendar, no rights…): say so, do not drop quietly
    toast("Не збереглося офлайн-позначок: " + refused + ". Позначте ці уроки ще раз.");
    if (sent && !items.length) setTimeout(reloadKeepingScroll, 3500);
  } else if (sent && !items.length) { toast("Офлайн-позначки збережено"); setTimeout(reloadKeepingScroll, 600); }
}
window.addEventListener("online", flushQueue);
window.addEventListener("offline", showQueueBanner);
document.addEventListener("DOMContentLoaded", () => {
  // a saved copy may have been saved during an update — its notice is stale
  if (window.TL_SAVED) document.querySelector(".update-notice")?.remove();
  if (serverDown) setServerDown(true); else showQueueBanner();
  flushQueue();
});

if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => navigator.serviceWorker.register("/sw.js").catch(() => {}));
}
document.addEventListener("submit", (ev) => {
  if (ev.target.getAttribute("action") === "/logout") {          // not .action: a field named «action» hides it
    try { localStorage.removeItem(QUEUE_KEY); } catch (e) { /* */ }
    if (window.caches) caches.keys().then((ks) => ks.forEach((k) => caches.delete(k)));
  }
});

function enqueue(url, body) {
  const items = readQueue().filter((i) => !(i.url === url && i.body.event_id === body.event_id));
  items.push({ url, body, at: Date.now() });
  writeQueue(items);
  return { ok: true, queued: true };
}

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
    if (navigator.onLine) setServerDown(true);
    if (QUEUEABLE.includes(url)) return enqueue(url, body);
    throw new Error("Немає з'єднання з сервером");
  }
  let data = {};
  try { data = await res.json(); } catch (e) { /* empty response */ }
  if (res.status >= 502 && res.status <= 504) {
    // the journal is being updated (proxy error) or its database is busy (our own 503) — keep the mark for later
    setServerDown(true);
    if (QUEUEABLE.includes(url)) return enqueue(url, body);
    throw new Error(data.error || "Журнал зараз не відповідає — найімовірніше, йде оновлення. Спробуйте за кілька хвилин.");
  }
  if (res.status === 401) { location.href = "/login"; throw new Error("login"); }
  if (!res.ok) { throw new Error(data.error || "Помилка збереження"); }
  return data;
}

/* «Увійти через Google»: one tap is enough — a second one starts another sign-in while the first is still going */
document.addEventListener("click", (ev) => {
  const a = ev.target.closest('a[href="/auth/start"]');
  if (!a) return;
  if (a.dataset.busy) { ev.preventDefault(); return; }
  a.dataset.busy = "1";
  a.classList.add("loading");
  setTimeout(() => { delete a.dataset.busy; a.classList.remove("loading"); }, 20000);
});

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
    // one child left and nobody else paid → the lesson counts as individual (ledger.Lesson.alone)
    const att = [...document.querySelectorAll("#attend select")].map((x) => x.value);
    document.getElementById("solo-hint").hidden = document.getElementById("attend-box").hidden ||
      att.filter((v) => v === "here").length !== 1 || att.includes("late");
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
    if (form.subject) {
      form.subject.options[0].textContent = "як у назви" + (lesson.title_subject ? " (" + lesson.title_subject + ")" : "");
      form.subject.value = lesson.subject || "";
    }
    form.trial.checked = !!lesson.trial;
    form.late.checked = !!lesson.late;
    // rare fields stay folded unless this lesson already has something in them
    document.getElementById("mark-more").open = !!(lesson.note || lesson.format || lesson.subject || lesson.trial);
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
    manage(lesson);
    dlg.showModal();
  }

  form.addEventListener("change", syncBoxes);

  /* Under the mark form: delete a lesson added in the journal, hand an unmarked lesson to another teacher (admin),
     give a handed-over lesson back. The server checks all of it again (lessons.py). */
  function manage(lesson) {
    const box = document.getElementById("lesson-manage");
    if (!box) return;
    const free = !lesson.status;
    box.querySelectorAll('input[name="event_id"]').forEach((i) => { i.value = lesson.event_id; });
    box.querySelectorAll('input[name="next"]').forEach((i) => { i.value = location.pathname + location.search; });
    const del = document.getElementById("lm-delete");
    const mv = document.getElementById("lm-move");
    const rt = document.getElementById("lm-return");
    del.hidden = !(free && lesson.source === "manual");
    document.getElementById("lm-following").hidden = !lesson.series;
    const when = document.getElementById("lm-when");
    when.hidden = del.hidden;
    when.open = false;
    const wf = when.querySelector("form");
    wf.date.value = lesson.day;
    wf.time.value = lesson.time.slice(0, 5);
    wf.minutes.value = lesson.minutes;
    clearTimeout(wf._clash);                                     // an answer about the lesson opened before is not for this one
    wf._clashRun = (wf._clashRun || 0) + 1;
    wf.querySelectorAll("[data-clash-one], [data-clash-rest]").forEach((x) => { x.hidden = true; });
    for (const id of ["lm-when-following", "lm-when-hint"]) document.getElementById(id).hidden = !lesson.series;
    if (mv) { mv.hidden = !free; mv.querySelector("select").value = ""; }
    if (rt) {
      rt.hidden = !(free && lesson.source === "moved");
      document.getElementById("lm-return-btn").textContent = "Повернути" + (lesson.origin ? ": " + lesson.origin : "");
    }
    box.hidden = del.hidden && (!mv || mv.hidden) && (!rt || rt.hidden);
  }

  // the default time of «+ Урок» may be taken already: check it when the form opens (by the button or by ?add=1)
  const addDlg = document.getElementById("add-lesson");
  const checkAdd = () => { if (addDlg?.open) clashCheck(addDlg.querySelector("[data-clash]")); };
  document.addEventListener("click", (ev) => { if (ev.target.closest?.('[data-dialog="add-lesson"]')) checkAdd(); });
  document.addEventListener("DOMContentLoaded", checkAdd);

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
    // quick marks do not send it, so the lesson keeps the subject chosen earlier
    if (!overrides && form.subject) body.subject = form.subject.value;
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
      toast((navigator.onLine ? "Журнал зараз не відповідає" : "Немає інтернету") + " — позначку збережено в телефоні");
      return false;
    }
    return true;
  }

  function markCardOffline(id, status) {
    // today's lessons are on the page twice: in the «Сьогодні» block and in the day list
    for (const card of document.querySelectorAll(`.lesson[data-id="${CSS.escape(id)}"]`)) {
      card.classList.remove("todo", "done", "cancelled", "overdue");
      card.classList.add(status || "todo", "queued");
    }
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

/* «Додати дитину»: a list of the children already in the journal opens under the field (Safari hardly shows
   <datalist>). Typing filters it; the last line adds a new child with the typed name. */
function initChildPicker(onPick) {
  const dataEl = document.getElementById("children-data");
  if (!dataEl) return;
  let children = [];
  try { children = JSON.parse(dataEl.textContent); } catch (e) { return; }
  const norm = (t) => (t || "").toLocaleLowerCase("uk").replace(/[’ʼ`‘]/g, "'").replace(/\s+/g, " ").trim();
  for (const ch of children) ch.key = norm([ch.name, ch.full, ch.who].join(" "));
  children.sort((a, b) => a.name.localeCompare(b.name, "uk"));

  let box = null;
  let active = -1;

  function close() {
    if (box) { box.input.setAttribute("aria-expanded", "false"); box.remove(); box = null; }
    active = -1;
  }

  function choose(input, item) {
    close();
    if (item.dataset.id) {
      input.value = item.dataset.name;
      input.dataset.childId = item.dataset.id;
      onPick(input, item.dataset.id);
    } else {
      onPick(input, input.value.trim());
    }
  }

  function render(input) {
    const q = norm(input.value);
    const card = input.closest("[data-title]");
    const taken = new Set();
    for (const e of card?.querySelectorAll("[data-child]") || []) {
      taken.add(e.dataset.child);
      if (e.dataset.student) taken.add("s:" + e.dataset.student);
    }
    const found = children.filter((ch) => !taken.has(ch.v) && (!q || ch.key.includes(q)));
    if (!box) {
      box = document.createElement("div");
      box.className = "pick-list";
      box.setAttribute("role", "listbox");
      box.input = input;
      input.closest(".pick-wrap").append(box);
      input.setAttribute("aria-expanded", "true");
      // keep the focus in the field while tapping a line, so the list does not close before the tap lands
      box.addEventListener("pointerdown", (e) => e.preventDefault());
      box.addEventListener("click", (e) => {
        const item = e.target.closest(".pick-item");
        if (item) choose(box.input, item);
      });
    }
    box.innerHTML = "";
    active = -1;
    for (const ch of found.slice(0, 50)) {
      const item = document.createElement("button");
      item.type = "button";
      item.className = "pick-item";
      item.setAttribute("role", "option");
      item.dataset.id = ch.v;
      item.dataset.name = ch.name;
      const name = document.createElement("span");
      name.textContent = ch.name;
      item.append(name);
      const extra = [ch.full, ch.grade ? ch.grade + " клас" : "", ch.who].filter(Boolean).join(" · ");
      if (extra) {
        const small = document.createElement("small");
        small.textContent = extra;
        item.append(small);
      }
      box.append(item);
    }
    const typed = input.value.trim();
    if (typed && !children.some((ch) => norm(ch.name) === q)) {
      const item = document.createElement("button");
      item.type = "button";
      item.className = "pick-item new";
      item.setAttribute("role", "option");
      item.textContent = "+ Нова дитина: «" + typed + "»";
      box.append(item);
    }
    if (!box.children.length) {
      const empty = document.createElement("div");
      empty.className = "pick-empty";
      empty.textContent = taken.size && !q ? "Усі діти вже тут" : "Почніть вводити ім'я";
      box.append(empty);
    }
  }

  function move(delta) {
    const items = box ? [...box.querySelectorAll(".pick-item")] : [];
    if (!items.length) return;
    active = (active + delta + items.length) % items.length;
    items.forEach((it, i) => it.classList.toggle("active", i === active));
    items[active].scrollIntoView({ block: "nearest" });
  }

  document.addEventListener("focusin", (e) => { if (e.target.matches?.("[data-add]")) render(e.target); });
  document.addEventListener("input", (e) => {
    if (!e.target.matches?.("[data-add]")) return;
    delete e.target.dataset.childId;      // typed something else — no longer the chosen child
    render(e.target);
  });
  document.addEventListener("focusout", (e) => { if (e.target.matches?.("[data-add]")) setTimeout(close, 150); });
  document.addEventListener("keydown", (e) => {
    if (!e.target.matches?.("[data-add]") || !box) return;
    if (e.key === "ArrowDown") { e.preventDefault(); move(1); }
    else if (e.key === "ArrowUp") { e.preventDefault(); move(-1); }
    else if (e.key === "Escape") { close(); }
    else if (e.key === "Enter") {
      const items = [...box.querySelectorAll(".pick-item")];
      const item = items[active] || (items.length === 1 ? items[0] : null);
      if (item) { e.preventDefault(); choose(e.target, item); }
    }
  });
}

function initStudents() {
  const titleOf = (el) => el.closest("[data-title]")?.dataset.title;
  initChildPicker((input, value) => {
    const tid = titleOf(input);
    if (tid) post(`/api/title/${tid}`, { add_member: value }, true);
  });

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
    if (["meet_url", "board_url", "format", "subject"].includes(el.dataset.field) && tid) {
      post(`/api/title/${tid}`, { [el.dataset.field]: el.value }, false);
    }
    if (el.dataset.hours && tid) post(`/api/title/${tid}`, { member_hours: { [el.dataset.hours]: el.value } }, false);
    if (el.dataset.cfield) {
      const cid = el.closest("[data-child-id]").dataset.childId;
      post(`/api/child/${cid}`, { [el.dataset.cfield]: el.value }, false);
    }
    if (el.dataset.ct && el.closest("[data-contacts]")) saveContacts();
  });

  /* Contacts in the profile: any change saves the whole list (the server drops empty contacts) */
  const ctBox = document.querySelector("[data-contacts]");
  function saveContacts() {
    const cid = ctBox.closest("[data-child-id]").dataset.childId;
    const list = [...ctBox.querySelectorAll("[data-contact-card]")].map((card) => {
      const c = {};
      card.querySelectorAll("[data-ct]").forEach((f) => { c[f.dataset.ct] = f.value.trim(); });
      return c;
    });
    post(`/api/child/${cid}`, { contacts: list }, false);
  }
  if (ctBox) {
    ctBox.addEventListener("click", (ev) => {
      if (ev.target.closest("[data-contact-add]")) {
        const card = document.getElementById("contact-new").content.firstElementChild.cloneNode(true);
        ev.target.closest("[data-contact-add]").before(card);
        card.querySelector('[data-ct="name"]').focus();
        return;
      }
      const rm = ev.target.closest("[data-contact-remove]");
      if (!rm) return;
      const card = rm.closest("[data-contact-card]");
      const filled = [...card.querySelectorAll("input[data-ct]")].some((f) => f.value.trim());
      if (filled && !confirm("Прибрати цей контакт?")) return;
      card.remove();
      if (filled) saveContacts();
    });
  }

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
      const value = input.dataset.childId || input.value.trim();
      if (value) post(`/api/title/${tid}`, { add_member: value }, true, el);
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

/* ---------------- Admin: what the parents paid ----------------
   One payment dialog and one reminder dialog per page; a row's buttons fill them (payments.py builds the text). */
function initParentPayments() {
  const pay = document.getElementById("pay-dialog");
  const remind = document.getElementById("remind-dialog");
  const text = document.getElementById("remind-text");
  document.addEventListener("click", (ev) => {
    const p = ev.target.closest?.("[data-pay]");
    if (p) {
      const form = pay.querySelector("form");
      form.child_id.value = p.dataset.pay;
      form.amount.value = p.dataset.amount;
      form.note.value = "";
      document.getElementById("pay-who").textContent = p.dataset.name;
      pay.showModal();                                           // the title takes the focus: no keyboard on a phone
      if (matchMedia("(pointer: fine)").matches) form.amount.select();
    }
    const r = ev.target.closest?.("[data-remind]");
    if (r) {
      text.value = r.dataset.remind;
      document.getElementById("remind-who").textContent = r.dataset.name;
      const people = r.dataset.reach && document.getElementById("ct-" + r.dataset.reach);
      document.getElementById("remind-contacts").replaceChildren(...(people ? [people.content.cloneNode(true)] : []));
      remind.showModal();
    }
  });
  // the answer goes on the button: on a phone the dialog covers the toast
  const label = document.querySelector("#remind-copy span");
  document.getElementById("remind-copy").addEventListener("click", async () => {
    label.textContent = await copyText(text.value, remind) ? "Скопійовано" : "Не вдалося";
    setTimeout(() => { label.textContent = "Скопіювати"; }, 2000);
  });
  for (const d of [pay, remind]) d.addEventListener("click", (e) => { if (e.target === d) d.close(); });   // the backdrop
  // several payments in a row: stay at the same place of the list, and say what was done there too
  document.addEventListener("submit", (ev) => {
    if (ev.defaultPrevented || ev.target.getAttribute("action") !== "/admin") return;
    try { sessionStorage.setItem("tl-scroll", String(window.scrollY)); } catch (e) { /* no storage */ }
  });
  const msg = document.getElementById("pp-msg");
  if (msg) window.addEventListener("load", () => { if (msg.getBoundingClientRect().bottom < 60) toast(msg.textContent); });
}

/* ---------------- Month: copying ---------------- */
/* `host` — an open dialog: outside it nothing can be focused, so the fallback field goes inside */
async function copyText(text, host = document.body) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch (e) {
    const ta = document.createElement("textarea");
    ta.value = text;
    host.append(ta);
    ta.select();
    const ok = document.execCommand("copy");
    ta.remove();
    return ok;
  }
}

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

/* «Учні» actions: swipe a row left on a touch screen (or «⋯» with a mouse, or the buttons on the child page) →
   Об'єднати / Приховати / Видалити; «Повернути» in the archive. Nothing is erased: deleting and hiding move the
   child to the archive (app._archive_child). One menu and two dialogs per page (_macros.kid_dialogs). */
function initKids() {
  if (initKids.done) return;
  initKids.done = true;
  const menu = document.getElementById("kid-menu");
  const mergeDlg = document.getElementById("kid-merge");
  const confirmDlg = document.getElementById("kid-confirm");
  const dataEl = document.getElementById("kids-data");
  const kids = dataEl ? JSON.parse(dataEl.textContent) : [];
  const plural = (n, one, few, many) => {
    const a = n % 10, b = n % 100;
    return a === 1 && b !== 11 ? one : a >= 2 && a <= 4 && (b < 12 || b > 14) ? few : many;
  };
  const info = (el) => {
    const k = el && el.closest("[data-kid]");
    return k && { el: k, id: +k.dataset.id, name: k.dataset.name, conducted: +(k.dataset.conducted || 0),
                  upcoming: +(k.dataset.upcoming || 0), page: k.dataset.page || "list" };
  };

  /* --- swipe: the row's front slides left and uncovers the three buttons behind it */
  const width = (li) => li.querySelector(".kid-acts")?.offsetWidth || 0;
  const slide = (li, x) => { li.querySelector(".kid-front").style.transform = x ? `translateX(${x}px)` : ""; };
  const shut = (li) => { li.classList.remove("open"); slide(li, 0); };
  const shutAll = (except) => document.querySelectorAll(".kid.open").forEach((li) => { if (li !== except) shut(li); });
  let drag = null, swallow = false;
  document.addEventListener("pointerdown", (ev) => {
    swallow = false;
    if (ev.pointerType === "mouse") return;
    const front = ev.target.closest(".kid-front");
    const li = front && front.parentElement;
    if (!li || !li.querySelector(".kid-acts")) {
      if (!ev.target.closest(".kid-acts")) shutAll();
      return;
    }
    shutAll(li);
    drag = { li, x0: ev.clientX, y0: ev.clientY, base: li.classList.contains("open") ? -width(li) : 0, axis: null, x: 0 };
  }, { passive: true });
  document.addEventListener("pointermove", (ev) => {
    if (!drag) return;
    const dx = ev.clientX - drag.x0, dy = ev.clientY - drag.y0;
    if (!drag.axis) {
      if (Math.abs(dx) < 8 && Math.abs(dy) < 8) return;
      drag.axis = Math.abs(dx) > Math.abs(dy) ? "x" : "y";
      if (drag.axis === "x") drag.li.classList.add("dragging");
    }
    if (drag.axis !== "x") return;
    drag.x = Math.max(-width(drag.li) - 24, Math.min(0, drag.base + dx));
    slide(drag.li, drag.x);
  }, { passive: true });
  document.addEventListener("pointerup", () => {
    if (!drag) return;
    const { li, axis, x, base } = drag;
    drag = null;
    if (axis === null && base) { shut(li); swallow = true; return; }   // a tap on an open row closes it
    if (axis !== "x") return;
    li.classList.remove("dragging");
    swallow = true;                                                    // the finger lifted over the link: no navigation
    const open = x < -width(li) * (base ? 2 / 3 : 1 / 3);
    li.classList.toggle("open", open);
    slide(li, open ? -width(li) : 0);
  });
  document.addEventListener("pointercancel", () => {   // the page started scrolling
    if (!drag) return;
    drag.li.classList.remove("dragging");
    slide(drag.li, drag.base);
    drag = null;
  });
  document.addEventListener("click", (ev) => {
    if (swallow && ev.target.closest(".kid-front")) { ev.preventDefault(); ev.stopPropagation(); }
    swallow = false;
  }, true);

  /* --- «⋯»: one menu for the whole page, placed under the button */
  let menuBtn = null, menuKid = null;
  const hideMenu = () => {
    if (!menu || menu.hidden) return;
    menu.hidden = true;
    if (menuBtn) menuBtn.setAttribute("aria-expanded", "false");
    menuBtn = null;
  };
  const showMenu = (btn) => {
    menuBtn = btn;
    menuKid = info(btn);
    menu.hidden = false;
    btn.setAttribute("aria-expanded", "true");
    const r = btn.getBoundingClientRect(), mw = menu.offsetWidth, mh = menu.offsetHeight;
    menu.style.left = Math.max(8, Math.min(innerWidth - mw - 8, r.right - mw)) + "px";
    menu.style.top = (r.bottom + mh + 8 > innerHeight ? Math.max(8, r.top - mh - 4) : r.bottom + 4) + "px";
    menu.querySelector("button").focus();
  };
  document.addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-kid-menu]");
    if (btn && menu) {
      ev.preventDefault();
      if (menuBtn === btn) hideMenu(); else { hideMenu(); showMenu(btn); }
      return;
    }
    if (menu && !menu.hidden && !ev.target.closest("#kid-menu")) hideMenu();
    const act = ev.target.closest("[data-kid-act]");
    if (!act) return;
    ev.preventDefault();
    const k = act.closest("#kid-menu") ? menuKid : info(act);
    const back = menuBtn;
    hideMenu();
    if (k) run(act.dataset.kidAct, k, back);
  });
  document.addEventListener("keydown", (ev) => {
    if (!menu || menu.hidden) return;
    const items = [...menu.querySelectorAll("button")], i = items.indexOf(document.activeElement);
    if (ev.key === "Escape") { const b = menuBtn; hideMenu(); if (b) b.focus(); }
    else if (ev.key === "ArrowDown") { ev.preventDefault(); items[(i + 1) % items.length].focus(); }
    else if (ev.key === "ArrowUp") { ev.preventDefault(); items[(i - 1 + items.length) % items.length].focus(); }
  });
  addEventListener("scroll", hideMenu, { passive: true });
  addEventListener("resize", hideMenu);

  /* --- the actions */
  function ask(title, text, buttons) {
    confirmDlg.querySelector("h3").textContent = title;
    confirmDlg.querySelector(".kid-confirm-text").textContent = text;
    const bar = confirmDlg.querySelector(".dialog-actions");
    bar.replaceChildren(...buttons.map((b) => {
      const el = document.createElement("button");
      el.type = "button";
      el.className = "btn " + (b.cls || "ghost");
      el.textContent = b.label;
      el.addEventListener("click", () => { confirmDlg.close(); if (b.run) b.run(); });
      return el;
    }));
    confirmDlg.showModal();
  }
  async function send(k, body, next) {
    const done = busy("Зберігаю…");
    try {
      await api(`/api/child/${k.id}`, body);
    } catch (e) {
      done();
      toast(e.message);
      return;
    }
    if (next) location.href = next; else reloadKeepingScroll();
  }
  const away = (k) => (k.page === "child" ? "/students" : null);
  function run(kind, k) {
    if (k.el.classList.contains("kid")) shut(k.el);
    if (kind === "restore") return send(k, { restore: true });
    if (kind === "merge") return openMerge(k);
    const lessons = (n, verb) => `${n} ${plural(n, "проведений урок", "проведені уроки", "проведених уроків")}${verb}`;
    if (kind === "delete") {
      let text = "Учень зникне зі списку «Учні» й перейде в «Архів» — звідти його можна повернути.";
      if (k.conducted) text += ` ${lessons(k.conducted, k.conducted === 1 ? " лишається" : " лишаються")} у ЗП і таблиці.`;
      if (k.upcoming) text += ` У розкладі ще ${k.upcoming} ${plural(k.upcoming, "майбутній урок", "майбутні уроки", "майбутніх уроків")} — ${k.upcoming === 1 ? "він теж лишиться" : "вони теж лишаться"}.`;
      return ask(`Видалити «${k.name}»?`, text, [
        { label: "Скасувати" },
        { label: "Видалити", cls: "danger", run: () => send(k, { archive: "deleted" }, away(k)) },
      ]);
    }
    if (kind === "hide") {
      if (k.conducted) {
        return ask("Приховати не можна",
          `У «${k.name}» ${lessons(k.conducted, "")} — вони в ЗП і таблиці. Якщо це та сама дитина, що й інша в списку, — ` +
          "об'єднайте їх. Якщо учень більше не ходить — видаліть: уроки лишаться в ЗП.", [
            { label: "Закрити" },
            { label: "Видалити", run: () => run("delete", k) },
            { label: "Об'єднати з…", cls: "primary", run: () => run("merge", k) },
          ]);
      }
      return ask(`«${k.name}» — не учень?`,
        "Події з цим ім'ям зникнуть з розкладу, ЗП і таблиці, а ім'я — зі списку учнів. Повернути можна в «Учні» → «Архів».", [
          { label: "Скасувати" },
          { label: "Приховати", cls: "primary", run: () => send(k, { archive: "hidden" }, away(k)) },
        ]);
    }
  }

  /* --- «Об'єднати з…»: pick the other child; similar names (same start and class) go first */
  let mergeKid = null, chosen = null;
  const first = (s) => (s || "").toLowerCase().split(/[\s,()]+/)[0] || "";
  function openMerge(k) {
    mergeKid = k;
    chosen = null;
    const me = kids.find((x) => x.id === k.id) || { name: k.name, grade: "" };
    const a = first(me.name);
    const similar = (o) => {
      const b = first(o.name);
      return (a.length > 2 && a.slice(0, 3) === b.slice(0, 3)) || (a.slice(0, 2) === b.slice(0, 2) && !!me.grade && me.grade === o.grade);
    };
    const others = kids.filter((x) => x.id !== k.id).map((x) => ({ ...x, sim: similar(x) }))
      .sort((x, y) => (y.sim - x.sim) || x.name.localeCompare(y.name, "uk"));
    mergeDlg.querySelector("h3").textContent = `Об'єднати «${k.name}» з…`;
    mergeDlg.querySelector(".kid-merge-q").value = "";
    mergeDlg.querySelector("[data-kid-merge-go]").disabled = true;
    mergeDlg.querySelector(".kid-picks").replaceChildren(...others.map((o) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "kid-pick";
      b.setAttribute("role", "option");
      b.setAttribute("aria-selected", "false");
      b.dataset.id = o.id;
      b.dataset.key = `${o.name} ${o.full}`.toLowerCase();
      const av = document.createElement("span");
      av.className = "avatar";
      av.setAttribute("aria-hidden", "true");
      av.style.setProperty("--av", o.color);
      av.textContent = o.name.slice(0, 1).toUpperCase();
      const t = document.createElement("span");
      t.className = "kid-pick-text";
      const n = document.createElement("b");
      n.textContent = o.name;
      t.append(n);
      if (o.full) { const s = document.createElement("small"); s.textContent = o.full; t.append(s); }
      b.append(av, t);
      if (o.sim) { const c = document.createElement("span"); c.className = "chip"; c.textContent = "схоже"; b.append(c); }
      return b;
    }));
    mergeDlg.querySelector(".kid-picks-none").hidden = others.length > 0;
    mergeDlg.showModal();
  }
  if (mergeDlg) {
    mergeDlg.querySelector(".kid-picks").addEventListener("click", (ev) => {
      const b = ev.target.closest(".kid-pick");
      if (!b) return;
      mergeDlg.querySelectorAll(".kid-pick").forEach((x) => x.setAttribute("aria-selected", String(x === b)));
      chosen = +b.dataset.id;
      mergeDlg.querySelector("[data-kid-merge-go]").disabled = false;
    });
    mergeDlg.querySelector(".kid-merge-q").addEventListener("input", (ev) => {
      const q = ev.target.value.trim().toLowerCase();
      let shown = 0;
      mergeDlg.querySelectorAll(".kid-pick").forEach((b) => { b.hidden = !!q && !b.dataset.key.includes(q); if (!b.hidden) shown++; });
      mergeDlg.querySelector(".kid-picks-none").hidden = shown > 0;
    });
    mergeDlg.querySelector("[data-kid-merge-go]").addEventListener("click", () => {
      if (!mergeKid || !chosen) return;
      mergeDlg.close();
      send(mergeKid, { merge_into: chosen }, mergeKid.page === "child" ? `/students/child/${chosen}` : null);
    });
  }
}
