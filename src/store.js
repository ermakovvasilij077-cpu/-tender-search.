// Всё хранится только на устройстве: настройки — в localStorage, закупки и файлы — в IndexedDB.

const SETTINGS_KEY = "tender-assistant:settings";

export function getSettings() {
  try {
    return JSON.parse(localStorage.getItem(SETTINGS_KEY)) || {};
  } catch {
    return {};
  }
}

export function saveSettings(patch) {
  const next = { ...getSettings(), ...patch };
  try {
    localStorage.setItem(SETTINGS_KEY, JSON.stringify(next));
  } catch {
    /* приватный режим — настройки живут до закрытия вкладки */
  }
  return next;
}

let dbPromise;
function db() {
  if (!dbPromise) {
    dbPromise = new Promise((resolve, reject) => {
      const req = indexedDB.open("tender-assistant", 1);
      req.onupgradeneeded = () => {
        const d = req.result;
        if (!d.objectStoreNames.contains("tenders")) d.createObjectStore("tenders", { keyPath: "id" });
        if (!d.objectStoreNames.contains("docs")) d.createObjectStore("docs", { keyPath: "id" });
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
  }
  return dbPromise;
}

async function tx(store, mode, fn) {
  const d = await db();
  return new Promise((resolve, reject) => {
    const t = d.transaction(store, mode);
    const s = t.objectStore(store);
    const req = fn(s);
    t.oncomplete = () => resolve(req?.result);
    t.onerror = () => reject(t.error);
    t.onabort = () => reject(t.error);
  });
}

export const listTenders = () => tx("tenders", "readonly", (s) => s.getAll());
export const getTender = (id) => tx("tenders", "readonly", (s) => s.get(id));
export const putTender = (t) => tx("tenders", "readwrite", (s) => s.put(t));
export const getDocs = async (id) => (await tx("docs", "readonly", (s) => s.get(id)))?.docs || null;
export const putDocs = (id, docs) => tx("docs", "readwrite", (s) => s.put({ id, docs }));

export async function deleteTender(id) {
  await tx("tenders", "readwrite", (s) => s.delete(id));
  await tx("docs", "readwrite", (s) => s.delete(id));
}

export async function exportAll() {
  return { app: "tender-assistant", version: 1, exported: new Date().toISOString(), tenders: await listTenders() };
}

export async function importAll(data) {
  if (!data || !Array.isArray(data.tenders)) throw new Error("Неверный файл резервной копии");
  for (const t of data.tenders) if (t?.id && t.analysis) await putTender(t);
  return data.tenders.length;
}

export function newId() {
  return Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
}

// Просим браузер не удалять данные при нехватке места.
export function requestPersistence() {
  navigator.storage?.persist?.().catch(() => {});
}
