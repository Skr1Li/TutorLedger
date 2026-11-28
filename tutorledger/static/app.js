"use strict";

function toast(text) {
  const el = document.getElementById("toast");
  el.textContent = text;
  el.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => { el.hidden = true; }, 3500);
}

async function api(url, body) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Requested-With": "tl" },
    body: JSON.stringify(body),
    credentials: "same-origin",
  });
  let data = {};
  try { data = await res.json(); } catch (e) { /* порожня відповідь */ }
  if (res.status === 401) { location.href = "/login"; throw new Error("login"); }
  if (!res.ok) { throw new Error(data.error || "Помилка збереження"); }
  return data;
}

function reloadKeepingScroll() {
  try { sessionStorage.setItem("tl-scroll", String(window.scrollY)); } catch (e) { /* немає сховища */ }
  location.reload();
}

(function restoreScroll() {
  try {
    const y = sessionStorage.getItem("tl-scroll");
    if (y !== null) {
      sessionStorage.removeItem("tl-scroll");
      window.addEventListener("load", () => window.scrollTo(0, Number(y)));
    }
  } catch (e) { /* немає сховища */ }
})();

/* ---------------- Розклад ---------------- */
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
  }

  function open(lesson, preset) {
    current = lesson;
    document.getElementById("mark-title").textContent = lesson.title;
    document.getElementById("mark-when").textContent = lesson.date + ", " + lesson.time;
    form.topic.value = lesson.topic || "";
    form.note.value = lesson.note || "";
    form.trial.checked = !!lesson.trial;
    form.late.checked = !!lesson.late;
    form.querySelectorAll('input[name="cancelled_by"]').forEach((r) => { r.checked = r.value === lesson.cancelled_by; });
    const box = document.getElementById("attend");
    box.innerHTML = "";
    for (const m of lesson.members) {
      const label = document.createElement("label");
      label.className = "check";
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.value = m.id;
      cb.checked = !m.absent;
      label.append(cb, " " + m.name);
      box.append(label);
    }
    setStatus(preset !== undefined ? preset : lesson.status);
    dlg.showModal();
  }

  form.addEventListener("change", syncBoxes);

  async function save(lesson, overrides) {
    const st = overrides?.status !== undefined ? overrides.status
      : (form.querySelector('input[name="status"]:checked')?.value || "");
    const body = {
      event_id: lesson.event_id,
      status: st || null,
      topic: overrides ? lesson.topic : form.topic.value,
      note: overrides ? lesson.note : form.note.value,
      trial: overrides ? lesson.trial : form.trial.checked,
      late: overrides ? false : form.late.checked,
      cancelled_by: overrides ? null : (form.querySelector('input[name="cancelled_by"]:checked')?.value || null),
    };
    if (!overrides && lesson.group) {
      body.absent = [...document.querySelectorAll("#attend input")].filter((c) => !c.checked).map((c) => Number(c.value));
    }
    if (body.status === "cancelled" && !body.cancelled_by) {
      throw new Error("Вкажіть, хто скасував урок");
    }
    await api("/api/mark", body);
  }

  form.addEventListener("submit", async (ev) => {
    if (ev.submitter?.value !== "save") return;
    ev.preventDefault();
    try {
      await save(current);
      dlg.close();
      reloadKeepingScroll();
    } catch (e) { toast(e.message); }
  });

  document.addEventListener("click", async (ev) => {
    const btn = ev.target.closest("[data-act]");
    if (!btn) return;
    const card = btn.closest(".lesson");
    const lesson = window.LESSONS[card.dataset.id];
    if (!lesson) return;
    const act = btn.dataset.act;
    if (act === "done" && !lesson.group) {
      btn.disabled = true;
      try { await save(lesson, { status: "done" }); reloadKeepingScroll(); }
      catch (e) { toast(e.message); btn.disabled = false; }
    } else if (act === "done") {
      open(lesson, "done");
    } else if (act === "cancel") {
      open(lesson, "cancelled");
    } else {
      open(lesson);
    }
  });
}

/* ---------------- Учні ---------------- */
function initStudents() {
  const titleOf = (el) => el.closest("[data-title]")?.dataset.title;

  async function post(url, body, reload = true) {
    try {
      await api(url, body);
      if (reload) reloadKeepingScroll(); else toast("Збережено");
    } catch (e) { toast(e.message); }
  }

  document.addEventListener("change", (ev) => {
    const el = ev.target;
    const tid = titleOf(el);
    if (el.dataset.field === "color" && tid) post(`/api/title/${tid}`, { color: el.value }, true);
    if (el.dataset.field === "hidden" && tid) post(`/api/title/${tid}`, { hidden: el.checked }, true);
    if (el.dataset.field === "price" && tid) post(`/api/title/${tid}`, { price: el.value }, false);
    if (el.dataset.hours && tid) post(`/api/title/${tid}`, { member_hours: { [el.dataset.hours]: el.value } }, false);
    if (el.dataset.cfield) {
      const cid = el.closest("[data-child-id]").dataset.childId;
      post(`/api/child/${cid}`, { [el.dataset.cfield]: el.value }, false);
    }
  });

  document.addEventListener("click", (ev) => {
    const el = ev.target;
    const tid = titleOf(el);
    if (el.dataset.remove && tid) {
      if (confirm("Прибрати дитину з цієї назви?")) post(`/api/title/${tid}`, { remove_member: el.dataset.remove });
    } else if (el.hasAttribute("data-add-btn") && tid) {
      const input = el.closest(".row").querySelector("[data-add]");
      if (input.value.trim()) post(`/api/title/${tid}`, { add_member: input.value.trim() });
    } else if (el.hasAttribute("data-merge-btn") && tid) {
      const sel = el.closest(".row").querySelector("[data-merge]");
      if (sel.value && confirm("Об'єднати? Уроки цієї назви рахуватимуться як вибрана назва.")) {
        post(`/api/title/${tid}`, { merge_into: sel.value });
      }
    } else if (el.dataset.unmerge) {
      post(`/api/title/${el.dataset.unmerge}`, { unmerge: true });
    } else if (el.hasAttribute("data-cmerge-btn")) {
      const cid = el.closest("[data-child-id]").dataset.childId;
      const sel = el.closest(".row").querySelector("[data-cmerge]");
      if (sel.value && confirm("Об'єднати двох дітей в одну? ПІБ і клас збережуться.")) {
        post(`/api/child/${cid}`, { merge_into: sel.value });
      }
    }
  });
}
