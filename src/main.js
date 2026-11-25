import "./style.css";
import { analyzeTender, askQuestion, MODELS, DEFAULT_MODEL, modelInfo } from "./ai.js";
import { prepareFiles, formatSize } from "./files.js";
import {
  getSettings,
  saveSettings,
  listTenders,
  getTender,
  putTender,
  deleteTender,
  getDocs,
  putDocs,
  exportAll,
  importAll,
  newId,
  requestPersistence,
} from "./store.js";
import { buildIcs, downloadFile, parseDeadline } from "./calendar.js";

const app = document.getElementById("app");

// ---------- Утилиты ----------

const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

const isEmpty = (s) => !s || /^не указан/i.test(String(s).trim());

const STATUSES = {
  studying: "Изучаю",
  preparing: "Готовлю заявку",
  submitted: "Заявка подана",
  won: "Победа",
  lost: "Не выиграли",
  declined: "Отказались",
};

const VERDICT = {
  participate: { label: "Участвовать", cls: "good" },
  consider: { label: "Взвесить", cls: "warn" },
  skip: { label: "Не участвовать", cls: "bad" },
};

const RISK = {
  high: { label: "Высокий", cls: "bad" },
  medium: { label: "Средний", cls: "warn" },
  low: { label: "Низкий", cls: "ok" },
};

function money(n) {
  if (!n) return "";
  return new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 0 }).format(n) + " ₽";
}

function plural(n, one, few, many) {
  const a = Math.abs(n) % 100;
  const b = a % 10;
  if (a > 10 && a < 20) return many;
  if (b > 1 && b < 5) return few;
  if (b === 1) return one;
  return many;
}

function countdown(date) {
  if (!date) return { text: "дата не указана", cls: "muted" };
  const ms = date - new Date();
  if (ms < 0) return { text: "срок прошёл", cls: "muted" };
  const hours = Math.floor(ms / 3600000);
  if (hours < 24) return { text: `осталось ${hours} ${plural(hours, "час", "часа", "часов")}`, cls: "bad" };
  const days = Math.floor(hours / 24);
  return {
    text: `через ${days} ${plural(days, "день", "дня", "дней")}`,
    cls: days <= 3 ? "bad" : days <= 7 ? "warn" : "ok",
  };
}

function fmtDate(d) {
  const date = parseDeadline(d);
  if (!date) return "не указано";
  const opts = { day: "numeric", month: "long", year: "numeric" };
  return date.toLocaleDateString("ru-RU", opts) + (d.time ? `, ${d.time}` : "");
}

function nearestDeadline(t) {
  const list = (t.analysis.deadlines || [])
    .map((d) => ({ d, date: parseDeadline(d) }))
    .filter((x) => x.date && x.date > new Date());
  const sub = list.find((x) => x.d.kind === "submission");
  if (sub) return sub;
  list.sort((a, b) => a.date - b.date);
  return list[0] || null;
}

function toast(msg, ms = 2600) {
  const el = document.createElement("div");
  el.className = "toast";
  el.textContent = msg;
  document.body.appendChild(el);
  requestAnimationFrame(() => el.classList.add("show"));
  setTimeout(() => {
    el.classList.remove("show");
    setTimeout(() => el.remove(), 300);
  }, ms);
}

async function copy(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast("Скопировано");
  } catch {
    toast("Не удалось скопировать");
  }
}

function checklistProgress(t) {
  const items = allChecklist(t);
  const done = items.filter((x) => t.checklist?.[x.key]).length;
  return { done, total: items.length };
}

function allChecklist(t) {
  const base = (t.analysis.documents_checklist || []).map((x, i) => ({ ...x, key: "a" + i }));
  const custom = (t.customItems || []).map((x, i) => ({ name: x, details: "", mandatory: false, key: "c" + i, custom: i }));
  return [...base, ...custom];
}

function header(title, { back = false, actions = "" } = {}) {
  return `<header class="bar">
    ${back ? `<a class="icon-btn" href="#/" aria-label="Назад">${ICONS.back}</a>` : `<div class="logo">${ICONS.logo}</div>`}
    <h1>${esc(title)}</h1>
    <div class="bar-actions">${actions}</div>
  </header>`;
}

const ICONS = {
  logo: `<svg viewBox="0 0 24 24" width="26" height="26" aria-hidden="true"><rect x="3" y="2" width="15" height="20" rx="2.5" fill="currentColor" opacity=".18"/><path d="M7 7h7M7 11h7M7 15h4" stroke="currentColor" stroke-width="2" stroke-linecap="round"/><circle cx="17" cy="17" r="4.2" fill="none" stroke="currentColor" stroke-width="2"/><path d="m20 20 2.2 2.2" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>`,
  back: `<svg viewBox="0 0 24 24" width="24" height="24" aria-hidden="true"><path d="M15 5l-7 7 7 7" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
  gear: `<svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true"><path d="M12 15.5a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7Z" fill="none" stroke="currentColor" stroke-width="2"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1Z" fill="none" stroke="currentColor" stroke-width="1.6"/></svg>`,
  plus: `<svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true"><path d="M12 5v14M5 12h14" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/></svg>`,
  upload: `<svg viewBox="0 0 24 24" width="36" height="36" aria-hidden="true"><path d="M12 16V4m0 0-4.5 4.5M12 4l4.5 4.5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/><path d="M4 15v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>`,
  share: `<svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true"><path d="M12 15V3m0 0L7.5 7.5M12 3l4.5 4.5M5 12v7a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-7" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
  copy: `<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><rect x="8" y="8" width="12" height="12" rx="2" fill="none" stroke="currentColor" stroke-width="2"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2" fill="none" stroke="currentColor" stroke-width="2"/></svg>`,
  cal: `<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><rect x="3" y="5" width="18" height="16" rx="2" fill="none" stroke="currentColor" stroke-width="2"/><path d="M3 10h18M8 3v4M16 3v4" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>`,
  send: `<svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true"><path d="M4 12 20 4l-6 16-3-7-7-1Z" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"/></svg>`,
};

// ---------- Установка на телефон ----------

let installEvent = null;
window.addEventListener("beforeinstallprompt", (e) => {
  e.preventDefault();
  installEvent = e;
  if (location.hash === "" || location.hash === "#/") route();
});

function installBanner() {
  const standalone = matchMedia("(display-mode: standalone)").matches || navigator.standalone;
  if (standalone) return "";
  if (installEvent) {
    return `<div class="card install"><div><b>Установите на телефон</b><p>Приложение будет открываться с главного экрана, как обычное.</p></div><button class="btn small" data-act="install">Установить</button></div>`;
  }
  if (/iphone|ipad|ipod/i.test(navigator.userAgent)) {
    return `<div class="card install"><div><b>Установите на iPhone</b><p>Нажмите «Поделиться» внизу Safari → «На экран „Домой“».</p></div></div>`;
  }
  return "";
}

// ---------- Маршрутизация ----------

window.addEventListener("hashchange", route);

let busy = null; // активный анализ (AbortController)

async function route() {
  const h = location.hash.slice(1) || "/";
  window.scrollTo(0, 0);
  if (h === "/new") return renderNew();
  if (h === "/settings") return renderSettings();
  const m = /^\/t\/([^/]+)(?:\/(\w+))?$/.exec(h);
  if (m) return renderTender(m[1], m[2] || "overview");
  return renderHome();
}

// ---------- Главный экран ----------

async function renderHome() {
  const s = getSettings();
  const tenders = await listTenders();
  tenders.sort((a, b) => {
    const da = nearestDeadline(a)?.date ?? Infinity;
    const dbb = nearestDeadline(b)?.date ?? Infinity;
    const activeA = ["studying", "preparing"].includes(a.status) ? 0 : 1;
    const activeB = ["studying", "preparing"].includes(b.status) ? 0 : 1;
    return activeA - activeB || da - dbb || b.created - a.created;
  });

  const cards = tenders
    .map((t) => {
      const a = t.analysis;
      const v = VERDICT[a.verdict.recommendation] || VERDICT.consider;
      const nd = nearestDeadline(t);
      const cd = nd ? countdown(nd.date) : null;
      const p = checklistProgress(t);
      const price = a.tender.initial_price_value ? money(a.tender.initial_price_value) : isEmpty(a.tender.initial_price) ? "" : a.tender.initial_price;
      return `<a class="card tender" href="#/t/${t.id}">
        <div class="row between">
          <span class="badge ${v.cls}">${v.label} · ${a.verdict.score}</span>
          <span class="status">${STATUSES[t.status] || ""}</span>
        </div>
        <h3>${esc(a.tender.title)}</h3>
        <p class="muted small">${esc(a.tender.customer)}</p>
        <div class="row between meta">
          <span class="price">${esc(price)}</span>
          ${cd ? `<span class="pill ${cd.cls}">${esc(nd.d.title)}: ${cd.text}</span>` : ""}
        </div>
        ${p.total ? `<div class="progress" title="Документы"><i style="width:${(p.done / p.total) * 100}%"></i></div><p class="muted tiny">Документы: ${p.done} из ${p.total}</p>` : ""}
      </a>`;
    })
    .join("");

  app.innerHTML = `
    ${header("Тендерный помощник", { actions: `<a class="icon-btn" href="#/settings" aria-label="Настройки">${ICONS.gear}</a>` })}
    <main>
      ${!s.apiKey ? `<a class="card notice" href="#/settings"><b>Начните с настройки</b><p>Чтобы ИИ мог читать документацию, вставьте ключ API в «Настройках». Это займёт 2 минуты.</p></a>` : ""}
      ${installBanner()}
      ${
        tenders.length
          ? `<h2 class="section-title">Мои закупки</h2>${cards}`
          : `<div class="empty">
              <div class="empty-icon">${ICONS.logo}</div>
              <h2>Разберите закупку за минуту</h2>
              <p>Загрузите документацию — извещение, ТЗ, проект контракта. ИИ покажет суть, сроки, требования, риски, список документов для заявки и скажет, стоит ли участвовать.</p>
            </div>`
      }
    </main>
    <a class="fab" href="#/new">${ICONS.plus}<span>Новая закупка</span></a>`;

  app.querySelector('[data-act="install"]')?.addEventListener("click", async () => {
    installEvent.prompt();
    await installEvent.userChoice;
    installEvent = null;
    route();
  });
}

// ---------- Новый анализ ----------

let pendingFiles = [];

function renderNew() {
  if (busy) {
    app.innerHTML = `${header("Новая закупка", { back: true })}<main><div class="card progress-card"><div class="spinner"></div><div class="grow"><b>Идёт анализ…</b><p class="muted small">Когда он закончится, откроется карточка закупки.</p></div></div></main>`;
    return;
  }
  const s = getSettings();
  const model = modelInfo(s.model || DEFAULT_MODEL);
  app.innerHTML = `
    ${header("Новая закупка", { back: true })}
    <main>
      <label class="drop" id="drop">
        ${ICONS.upload}
        <b>Выберите файлы документации</b>
        <span class="muted small">PDF, Word, Excel, RTF, ZIP-архив с ЕИС, фото страниц. Можно сразу несколько.</span>
        <input type="file" id="file" multiple hidden
          accept=".pdf,.doc,.docx,.xlsx,.xlsm,.xls,.rtf,.txt,.csv,.xml,.html,.htm,.zip,.rar,.7z,.jpg,.jpeg,.png,.webp,.heic,application/pdf,image/*">
      </label>
      <div id="filelist"></div>
      <label class="field">
        <span>Комментарий (необязательно)</span>
        <textarea id="note" rows="2" placeholder="Например: интересует только поставка в Москву, есть опыт подобных контрактов на 5 млн"></textarea>
      </label>
      <button class="btn primary block" id="go" disabled>Анализировать</button>
      <p class="muted tiny center">Модель: ${esc(model.short)}. Обычно анализ занимает 1–4 минуты и стоит от нескольких центов до ~$1 в зависимости от объёма. ${!s.apiKey ? '<br><a href="#/settings">Сначала укажите ключ API →</a>' : ""}</p>
      <div id="progress"></div>
    </main>`;

  const fileInput = app.querySelector("#file");
  const list = app.querySelector("#filelist");
  const go = app.querySelector("#go");
  const drop = app.querySelector("#drop");

  const draw = () => {
    list.innerHTML = pendingFiles.length
      ? `<div class="card files">${pendingFiles
          .map(
            (f, i) => `<div class="file-row"><span class="fname">${esc(f.name)}</span><span class="muted small">${formatSize(f.size)}</span><button class="x" data-i="${i}" aria-label="Убрать">×</button></div>`
          )
          .join("")}</div>`
      : "";
    go.disabled = !pendingFiles.length;
  };
  draw();

  fileInput.addEventListener("change", () => {
    pendingFiles.push(...fileInput.files);
    fileInput.value = "";
    draw();
  });
  list.addEventListener("click", (e) => {
    const i = e.target.dataset?.i;
    if (i != null) {
      pendingFiles.splice(+i, 1);
      draw();
    }
  });
  ["dragover", "dragenter"].forEach((ev) =>
    drop.addEventListener(ev, (e) => {
      e.preventDefault();
      drop.classList.add("over");
    })
  );
  ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, () => drop.classList.remove("over")));
  drop.addEventListener("drop", (e) => {
    e.preventDefault();
    pendingFiles.push(...e.dataTransfer.files);
    draw();
  });

  go.addEventListener("click", () => runAnalysis(app.querySelector("#note").value));
}

async function runAnalysis(note) {
  if (!getSettings().apiKey) {
    toast("Сначала укажите ключ API в настройках");
    location.hash = "#/settings";
    return;
  }
  const progress = app.querySelector("#progress");
  const go = app.querySelector("#go");
  go.disabled = true;
  app.querySelectorAll("input,textarea,.x").forEach((el) => (el.disabled = true));

  const controller = new AbortController();
  busy = controller;
  let wakeLock = null;
  try {
    wakeLock = await navigator.wakeLock?.request("screen");
  } catch {
    /* не критично */
  }
  const started = Date.now();
  let phase = "Читаю файлы…";
  let detail = "";
  let itemsHtml = "";
  const draw = () => {
    const sec = Math.round((Date.now() - started) / 1000);
    progress.innerHTML = `<div class="card progress-card">
      <div class="spinner"></div>
      <div class="grow"><b>${phase}</b><p class="muted small">${detail} ${sec} с</p></div>
    </div>
    ${itemsHtml}
    <button class="btn block" id="stop">Остановить</button>
    <p class="muted tiny center">Не закрывайте приложение до окончания анализа.</p>`;
    progress.querySelector("#stop").onclick = () => controller.abort();
  };
  draw();
  const timer = setInterval(draw, 1000);

  try {
    const { docs, items } = await prepareFiles(pendingFiles);
    const bad = items.filter((x) => x.status === "error");
    itemsHtml = bad.length
      ? `<div class="card warn-card"><b>Не удалось прочитать:</b>${bad.map((x) => `<p class="small">${esc(x.name)} — ${esc(x.note)}</p>`).join("")}</div>`
      : "";
    phase = "ИИ изучает документацию…";
    detail = `Файлов: ${items.filter((x) => x.status === "ok").length}.`;
    draw();

    const result = await analyzeTender({
      docs,
      note,
      signal: controller.signal,
      onProgress: (p) => {
        if (p.phase === "writing") {
          phase = "Составляю отчёт…";
          detail = `Готово ${Math.min(99, Math.round(p.chars / 90))}%.`;
        }
      },
    });

    const tender = {
      id: newId(),
      created: Date.now(),
      status: "studying",
      analysis: result.analysis,
      model: result.model,
      cost: result.cost,
      files: items,
      note,
      checklist: {},
      customItems: [],
      notes: "",
      qa: [],
    };
    await putTender(tender);
    try {
      await putDocs(tender.id, docs);
    } catch {
      /* мало места — вопросы по документации будут недоступны */
    }
    requestPersistence();
    pendingFiles = [];
    busy = null;
    location.hash = `#/t/${tender.id}`;
  } catch (e) {
    busy = null;
    progress.innerHTML = `${itemsHtml}<div class="card error-card"><b>Не получилось</b><p>${esc(e.message)}</p></div>`;
    go.disabled = false;
    app.querySelectorAll("input,textarea,.x").forEach((el) => (el.disabled = false));
  } finally {
    clearInterval(timer);
    wakeLock?.release?.().catch(() => {});
  }
}

// ---------- Карточка закупки ----------

const TABS = [
  ["overview", "Главное"],
  ["deadlines", "Сроки"],
  ["docs", "Документы"],
  ["risks", "Риски"],
  ["reqs", "Требования"],
  ["money", "Деньги"],
  ["questions", "Вопросы"],
  ["ask", "Спросить ИИ"],
];

async function renderTender(id, tab) {
  const t = await getTender(id);
  if (!t) {
    location.hash = "#/";
    return;
  }
  const a = t.analysis;
  const save = async () => putTender(t);

  const tabsHtml = `<nav class="tabs">${TABS.map(
    ([k, label]) => `<a href="#/t/${t.id}/${k}" class="${k === tab ? "on" : ""}">${label}${tabBadge(t, k)}</a>`
  ).join("")}</nav>`;

  app.innerHTML = `
    ${header(a.tender.number && !isEmpty(a.tender.number) ? `№ ${a.tender.number}` : "Закупка", {
      back: true,
      actions: `<button class="icon-btn" data-act="share" aria-label="Поделиться">${ICONS.share}</button>`,
    })}
    ${tabsHtml}
    <main id="tab">${TAB_RENDER[tab]?.(t) ?? ""}</main>`;

  app.querySelector(".tabs .on")?.scrollIntoView({ inline: "center", block: "nearest" });
  app.querySelector('[data-act="share"]').addEventListener("click", () => shareTender(t));
  TAB_BIND[tab]?.(t, save);
}

function tabBadge(t, k) {
  const a = t.analysis;
  if (k === "risks") {
    const n = a.risks.filter((r) => r.level === "high").length;
    return n ? `<sup class="dot bad">${n}</sup>` : "";
  }
  if (k === "docs") {
    const p = checklistProgress(t);
    return p.total ? `<sup class="dot">${p.done}/${p.total}</sup>` : "";
  }
  return "";
}

function list(items, empty = "Не указано") {
  const arr = (items || []).filter((x) => !isEmpty(x));
  return arr.length ? `<ul class="list">${arr.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : `<p class="muted">${empty}</p>`;
}

function fact(label, value) {
  if (isEmpty(value)) return "";
  return `<div class="fact"><span>${label}</span><b>${esc(value)}</b></div>`;
}

const TAB_RENDER = {
  overview(t) {
    const a = t.analysis;
    const v = VERDICT[a.verdict.recommendation] || VERDICT.consider;
    const score = Math.max(0, Math.min(100, a.verdict.score | 0));
    const nd = nearestDeadline(t);
    const cd = nd ? countdown(nd.date) : null;
    const m = modelInfo(t.model);
    return `
      <section class="card verdict ${v.cls}">
        <div class="score" style="--p:${score}"><span>${score}</span></div>
        <div class="grow">
          <p class="tiny upper">Рекомендация ИИ</p>
          <h2>${v.label}</h2>
          ${cd ? `<p class="small"><span class="pill ${cd.cls}">${esc(nd.d.title)}: ${cd.text}</span></p>` : ""}
        </div>
      </section>
      <section class="card">
        <p>${esc(a.verdict.reasoning)}</p>
        ${a.verdict.next_steps?.length ? `<h4>Что сделать</h4><ol class="list">${a.verdict.next_steps.map((x) => `<li>${esc(x)}</li>`).join("")}</ol>` : ""}
      </section>
      <section class="card">
        <h3>${esc(a.tender.title)}</h3>
        <p>${esc(a.summary)}</p>
        <div class="facts">
          ${fact("НМЦК", a.tender.initial_price)}
          ${fact("Заказчик", a.tender.customer)}
          ${fact("Закон", a.tender.law)}
          ${fact("Способ закупки", a.tender.procedure)}
          ${fact("Площадка", a.tender.platform)}
          ${fact("Место / регион", a.tender.region)}
        </div>
        ${a.scope?.length ? `<h4>Что нужно сделать / поставить</h4>${list(a.scope)}` : ""}
      </section>
      <section class="card">
        <label class="field"><span>Статус</span>
          <select id="status">${Object.entries(STATUSES)
            .map(([k, l]) => `<option value="${k}" ${t.status === k ? "selected" : ""}>${l}</option>`)
            .join("")}</select>
        </label>
        <label class="field"><span>Мои заметки</span>
          <textarea id="notes" rows="3" placeholder="Цена поставщика, контакты, решения…">${esc(t.notes)}</textarea>
        </label>
      </section>
      <details class="card">
        <summary>Файлы и стоимость анализа</summary>
        ${(t.files || []).map((f) => `<p class="small"><span class="${f.status === "ok" ? "" : "bad-text"}">${esc(f.name)}</span> <span class="muted">— ${esc(f.note)}</span></p>`).join("")}
        <p class="small muted">Анализ: ${esc(m.short)}, ~$${(t.cost || 0).toFixed(2)}${t.qaCost ? `; вопросы: ~$${t.qaCost.toFixed(2)}` : ""}. ${new Date(t.created).toLocaleString("ru-RU")}</p>
      </details>
      <button class="btn danger block" data-act="delete">Удалить закупку</button>`;
  },

  deadlines(t) {
    const ds = (t.analysis.deadlines || []).map((d, i) => ({ d, i, date: parseDeadline(d) }));
    ds.sort((a, b) => (a.date ?? Infinity) - (b.date ?? Infinity));
    if (!ds.length) return `<p class="muted center">Сроки в документации не найдены.</p>`;
    return `
      <button class="btn primary block" data-act="ics">${ICONS.cal} Добавить все сроки в календарь</button>
      <p class="muted tiny center">Календарь напомнит за день и за 3 часа до каждого срока.</p>
      ${ds
        .map(({ d, date }) => {
          const cd = countdown(date);
          return `<div class="card deadline ${date && date < new Date() ? "past" : ""}">
            <div class="row between"><b>${esc(d.title)}</b><span class="pill ${cd.cls}">${cd.text}</span></div>
            <p>${fmtDate(d)}</p>
            ${!isEmpty(d.note) ? `<p class="muted small">${esc(d.note)}</p>` : ""}
          </div>`;
        })
        .join("")}`;
  },

  docs(t) {
    const items = allChecklist(t);
    const p = checklistProgress(t);
    return `
      <div class="card">
        <div class="row between"><b>Готово ${p.done} из ${p.total}</b><span class="muted small">отмечайте по мере подготовки</span></div>
        <div class="progress big"><i style="width:${p.total ? (p.done / p.total) * 100 : 0}%"></i></div>
      </div>
      <div class="card checklist">
        ${items
          .map(
            (x) => `<label class="check">
              <input type="checkbox" data-key="${x.key}" ${t.checklist?.[x.key] ? "checked" : ""}>
              <span><b>${esc(x.name)}</b>${x.mandatory ? ' <em class="req">обязательно</em>' : ""}${x.details && !isEmpty(x.details) ? `<br><span class="muted small">${esc(x.details)}</span>` : ""}</span>
              ${x.custom != null ? `<button class="x" data-del="${x.custom}" aria-label="Удалить">×</button>` : ""}
            </label>`
          )
          .join("")}
      </div>
      <form class="row add" id="add"><input id="newItem" placeholder="Добавить свой пункт" autocomplete="off"><button class="btn">${ICONS.plus}</button></form>`;
  },

  risks(t) {
    const order = { high: 0, medium: 1, low: 2 };
    const risks = [...(t.analysis.risks || [])].sort((a, b) => order[a.level] - order[b.level]);
    if (!risks.length) return `<p class="muted center">Существенных рисков не найдено.</p>`;
    return risks
      .map((r) => {
        const rk = RISK[r.level] || RISK.medium;
        return `<div class="card risk ${rk.cls}">
          <div class="row between"><b>${esc(r.title)}</b><span class="badge ${rk.cls}">${rk.label}</span></div>
          <p>${esc(r.details)}</p>
          ${!isEmpty(r.source) ? `<p class="muted tiny">Источник: ${esc(r.source)}</p>` : ""}
        </div>`;
      })
      .join("");
  },

  reqs(t) {
    return `<section class="card"><h3>Требования к участнику</h3>${list(t.analysis.participant_requirements)}</section>`;
  },

  money(t) {
    const m = t.analysis.money;
    return `
      <section class="card"><div class="facts">
        ${fact("НМЦК", t.analysis.tender.initial_price)}
        ${fact("Обеспечение заявки", m.application_security)}
        ${fact("Обеспечение контракта", m.contract_security)}
        ${fact("Обеспечение гарантийных обязательств", m.warranty_security)}
        ${fact("Аванс", m.advance)}
        ${fact("Оплата", m.payment_terms)}
        ${fact("Сроки и условия поставки / работ", m.delivery_terms)}
        ${fact("Гарантия", m.warranty)}
      </div></section>
      <section class="card"><h3>Штрафы и пени</h3>${list(t.analysis.penalties)}</section>`;
  },

  questions(t) {
    const qs = (t.analysis.clarification_questions || []).filter((x) => !isEmpty(x));
    if (!qs.length) return `<p class="muted center">ИИ не нашёл мест, требующих разъяснений.</p>`;
    return `
      <p class="muted small">Готовые формулировки запросов на разъяснение документации. Отправьте их заказчику через площадку до окончания срока запросов.</p>
      ${qs.map((q, i) => `<div class="card q"><p>${esc(q)}</p><button class="icon-btn small" data-copy="${i}" aria-label="Скопировать">${ICONS.copy}</button></div>`).join("")}
      <button class="btn block" data-act="copy-all">${ICONS.copy} Скопировать все</button>`;
  },

  ask(t) {
    return `
      <p class="muted small">Задайте любой вопрос по документации: «Какой срок поставки?», «Можно ли предложить аналог?», «Что будет, если опоздать?». ИИ ответит со ссылкой на документ.</p>
      <div id="chat">${(t.qa || []).map(qaHtml).join("")}</div>
      <form class="ask-form" id="ask">
        <textarea id="q" rows="1" placeholder="Ваш вопрос…"></textarea>
        <button class="btn primary" aria-label="Отправить">${ICONS.send}</button>
      </form>`;
  },
};

function qaHtml(x) {
  return `<div class="bubble me">${esc(x.q)}</div><div class="bubble ai">${esc(x.a)}</div>`;
}

const TAB_BIND = {
  overview(t, save) {
    app.querySelector("#status").addEventListener("change", (e) => {
      t.status = e.target.value;
      save();
      toast("Статус сохранён");
    });
    let timer;
    app.querySelector("#notes").addEventListener("input", (e) => {
      t.notes = e.target.value;
      clearTimeout(timer);
      timer = setTimeout(save, 400);
    });
    app.querySelector('[data-act="delete"]').addEventListener("click", async () => {
      if (!confirm("Удалить эту закупку и её анализ?")) return;
      await deleteTender(t.id);
      location.hash = "#/";
    });
  },
  deadlines(t) {
    app.querySelector('[data-act="ics"]')?.addEventListener("click", () => {
      const ics = buildIcs(t, t.analysis.deadlines);
      downloadFile(`zakupka-${t.analysis.tender.number || t.id}.ics`.replace(/[^\wа-яё.-]+/gi, "_"), ics, "text/calendar");
    });
  },
  docs(t, save) {
    app.querySelectorAll("input[data-key]").forEach((cb) =>
      cb.addEventListener("change", async () => {
        t.checklist = { ...t.checklist, [cb.dataset.key]: cb.checked };
        await save();
        renderTender(t.id, "docs");
      })
    );
    app.querySelectorAll("[data-del]").forEach((b) =>
      b.addEventListener("click", async (e) => {
        e.preventDefault();
        const i = +b.dataset.del;
        t.customItems.splice(i, 1);
        // сдвигаем отметки своих пунктов
        const cl = {};
        for (const [k, v] of Object.entries(t.checklist || {})) {
          if (!k.startsWith("c")) cl[k] = v;
          else {
            const n = +k.slice(1);
            if (n < i) cl[k] = v;
            else if (n > i) cl["c" + (n - 1)] = v;
          }
        }
        t.checklist = cl;
        await save();
        renderTender(t.id, "docs");
      })
    );
    app.querySelector("#add").addEventListener("submit", async (e) => {
      e.preventDefault();
      const v = app.querySelector("#newItem").value.trim();
      if (!v) return;
      t.customItems = [...(t.customItems || []), v];
      await save();
      renderTender(t.id, "docs");
    });
  },
  questions(t) {
    const qs = (t.analysis.clarification_questions || []).filter((x) => !isEmpty(x));
    app.querySelectorAll("[data-copy]").forEach((b) => b.addEventListener("click", () => copy(qs[+b.dataset.copy])));
    app.querySelector('[data-act="copy-all"]')?.addEventListener("click", () =>
      copy(qs.map((q, i) => `${i + 1}. ${q}`).join("\n\n"))
    );
  },
  ask(t, save) {
    const form = app.querySelector("#ask");
    const q = app.querySelector("#q");
    const chat = app.querySelector("#chat");
    q.addEventListener("input", () => {
      q.style.height = "auto";
      q.style.height = Math.min(q.scrollHeight, 160) + "px";
    });
    q.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !matchMedia("(pointer: coarse)").matches) {
        e.preventDefault();
        form.requestSubmit();
      }
    });
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const question = q.value.trim();
      if (!question || form.dataset.busy) return;
      const docs = await getDocs(t.id);
      if (!docs) {
        toast("Файлы этой закупки не сохранены на устройстве — загрузите документацию заново.", 4000);
        return;
      }
      form.dataset.busy = "1";
      q.value = "";
      chat.insertAdjacentHTML("beforeend", `<div class="bubble me">${esc(question)}</div><div class="bubble ai typing"><span class="spinner small"></span> Читаю документацию…</div>`);
      const bubble = chat.lastElementChild;
      bubble.scrollIntoView({ block: "end", behavior: "smooth" });
      try {
        const { answer, cost } = await askQuestion({
          docs,
          history: (t.qa || []).slice(-6),
          question,
          onText: (text) => {
            bubble.classList.remove("typing");
            bubble.textContent = text;
          },
        });
        bubble.classList.remove("typing");
        bubble.textContent = answer;
        t.qa = [...(t.qa || []), { q: question, a: answer, at: Date.now() }];
        t.qaCost = (t.qaCost || 0) + cost;
        await save();
      } catch (err) {
        bubble.classList.remove("typing");
        bubble.classList.add("err");
        bubble.textContent = err.message;
      } finally {
        delete form.dataset.busy;
      }
    });
  },
};

function summaryText(t) {
  const a = t.analysis;
  const v = VERDICT[a.verdict.recommendation] || VERDICT.consider;
  const lines = [
    `${a.tender.title}`,
    a.tender.number && !isEmpty(a.tender.number) ? `Закупка № ${a.tender.number} (${a.tender.law})` : "",
    `Заказчик: ${a.tender.customer}`,
    `НМЦК: ${a.tender.initial_price}`,
    "",
    `Рекомендация: ${v.label} (${a.verdict.score}/100)`,
    a.verdict.reasoning,
    "",
    "Сроки:",
    ...(a.deadlines || []).map((d) => `• ${d.title}: ${fmtDate(d)}`),
    "",
    "Главные риски:",
    ...(a.risks || []).filter((r) => r.level === "high").map((r) => `• ${r.title} — ${r.details}`),
    "",
    `Обеспечение заявки: ${a.money.application_security}`,
    `Обеспечение контракта: ${a.money.contract_security}`,
  ];
  return lines.filter((x, i, arr) => !(x === "" && arr[i - 1] === "")).join("\n");
}

async function shareTender(t) {
  const text = summaryText(t);
  if (navigator.share) {
    try {
      await navigator.share({ title: t.analysis.tender.title, text });
      return;
    } catch (e) {
      if (e.name === "AbortError") return;
    }
  }
  copy(text);
}

// ---------- Настройки ----------

function renderSettings() {
  const s = getSettings();
  const current = s.model || DEFAULT_MODEL;
  app.innerHTML = `
    ${header("Настройки", { back: true })}
    <main>
      <section class="card">
        <h3>Ключ API Claude</h3>
        <p class="small muted">Приложение использует ИИ Claude от Anthropic. Ключ хранится только на этом устройстве и отправляется только в Anthropic.</p>
        <label class="field">
          <input type="password" id="key" value="${esc(s.apiKey || "")}" placeholder="sk-ant-…" autocomplete="off" spellcheck="false">
        </label>
        <details class="small">
          <summary>Как получить ключ</summary>
          <ol class="list">
            <li>Откройте <a href="https://console.anthropic.com/" target="_blank" rel="noopener">console.anthropic.com</a> и зарегистрируйтесь.</li>
            <li>В разделе Billing пополните баланс (например, на $5 — хватит на десятки анализов).</li>
            <li>В разделе API Keys нажмите «Create Key», скопируйте ключ и вставьте сюда.</li>
          </ol>
          <p class="muted">Если сервис недоступен в вашей стране, может понадобиться VPN или совместимый прокси (адрес указывается ниже, в «Дополнительно»).</p>
        </details>
      </section>

      <section class="card">
        <h3>Модель ИИ</h3>
        ${MODELS.map(
          (m) => `<label class="radio"><input type="radio" name="model" value="${m.id}" ${m.id === current ? "checked" : ""}>
            <span><b>${esc(m.name)}</b><br><span class="muted small">$${m.input} / $${m.output} за 1 млн токенов (вход / выход)</span></span></label>`
        ).join("")}
      </section>

      <section class="card">
        <h3>О вашей компании</h3>
        <p class="small muted">ИИ учтёт это при оценке: подходит ли закупка именно вам.</p>
        <label class="field">
          <textarea id="company" rows="4" placeholder="Например: ООО, малый бизнес (СМП), поставка оргтехники и расходников, Москва и область, опыт контрактов до 3 млн ₽, лицензий нет, можем внести обеспечение до 300 тыс. ₽">${esc(s.company || "")}</textarea>
        </label>
      </section>

      <details class="card">
        <summary>Дополнительно</summary>
        <label class="field"><span>Адрес API (оставьте пустым, если не знаете, что это)</span>
          <input id="baseURL" value="${esc(s.baseURL || "")}" placeholder="https://api.anthropic.com" autocomplete="off" spellcheck="false">
        </label>
        <div class="row gap">
          <button class="btn" data-act="export">Сохранить копию данных</button>
          <label class="btn">Восстановить<input type="file" id="import" accept=".json,application/json" hidden></label>
        </div>
      </details>

      <button class="btn primary block" id="save">Сохранить</button>
      <p class="muted tiny center">Закупки, заметки и файлы хранятся только на этом устройстве.</p>
    </main>`;

  app.querySelector("#save").addEventListener("click", () => {
    const baseURL = app.querySelector("#baseURL").value.trim().replace(/\/+$/, "");
    if (baseURL && !/^https:\/\//i.test(baseURL)) {
      toast("Адрес API должен начинаться с https://");
      return;
    }
    saveSettings({
      apiKey: app.querySelector("#key").value.trim(),
      model: app.querySelector('input[name="model"]:checked')?.value || DEFAULT_MODEL,
      company: app.querySelector("#company").value,
      baseURL,
    });
    toast("Сохранено");
    location.hash = "#/";
  });

  app.querySelector('[data-act="export"]').addEventListener("click", async () => {
    const data = await exportAll();
    downloadFile(`tenders-backup-${new Date().toISOString().slice(0, 10)}.json`, JSON.stringify(data, null, 1), "application/json");
  });
  app.querySelector("#import").addEventListener("change", async (e) => {
    const f = e.target.files[0];
    if (!f) return;
    try {
      const n = await importAll(JSON.parse(await f.text()));
      toast(`Восстановлено закупок: ${n}`);
    } catch (err) {
      toast(err.message || "Не удалось прочитать файл");
    }
  });
}

// ---------- Запуск ----------

if ("serviceWorker" in navigator && import.meta.env.PROD) {
  window.addEventListener("load", () => navigator.serviceWorker.register("./sw.js").catch(() => {}));
}

route();
