// Превращаем файлы документации в блоки для Claude API.
// PDF отправляются как есть (ИИ видит и текст, и сканы), остальное — извлекаем текст на устройстве.
import JSZip from "jszip";

const MAX_REQUEST_BYTES = 30 * 1024 * 1024; // у API лимит 32 МБ на запрос
const MAX_IMAGE_SIDE = 1800;

export function formatSize(bytes) {
  if (bytes < 1024) return bytes + " Б";
  if (bytes < 1024 * 1024) return Math.round(bytes / 1024) + " КБ";
  return (bytes / 1024 / 1024).toFixed(1) + " МБ";
}

function ext(name) {
  const m = /\.([a-z0-9]+)$/i.exec(name || "");
  return m ? m[1].toLowerCase() : "";
}

// Возвращает { docs: [...блоки], items: [{name, kind, size, status, note}] }
export async function prepareFiles(fileList) {
  const items = [];
  const docs = [];
  for (const file of fileList) {
    const buf = await file.arrayBuffer();
    await processEntry(file.name, buf, items, docs);
  }
  const total = docs.reduce((s, d) => s + blockSize(d), 0);
  if (!docs.length) {
    throw new Error("Не удалось прочитать ни одного файла. Поддерживаются PDF, DOCX, DOC, XLSX, RTF, TXT, ZIP и фото.");
  }
  if (total > MAX_REQUEST_BYTES) {
    throw new Error(
      `Документация слишком большая (${formatSize(total)} после подготовки, максимум ~30 МБ). Уберите второстепенные файлы: чертежи, фото, сканы лицензий.`
    );
  }
  return { docs, items, totalBytes: total };
}

function blockSize(d) {
  if (d.source?.data) return d.source.data.length;
  return 0;
}

async function processEntry(name, buf, items, docs, depth = 0) {
  const e = ext(name);
  const size = buf.byteLength;
  try {
    if (e === "pdf") {
      docs.push({
        type: "document",
        title: name,
        source: { type: "base64", media_type: "application/pdf", data: toBase64(buf) },
      });
      items.push({ name, size, status: "ok", note: "PDF" });
    } else if (e === "docx") {
      const text = await docxToText(buf);
      pushText(name, text, size, items, docs, "Word");
    } else if (e === "doc") {
      const text = docToText(buf);
      if (text.length < 200) throw new Error("старый формат .doc не прочитался — сохраните его как .docx или PDF");
      pushText(name, text, size, items, docs, "Word (старый формат, текст извлечён приблизительно)");
    } else if (e === "xlsx" || e === "xlsm") {
      const text = await xlsxToText(buf);
      pushText(name, text, size, items, docs, "Excel");
    } else if (e === "xls") {
      throw new Error("старый формат .xls не поддерживается — сохраните как .xlsx или PDF");
    } else if (e === "rtf") {
      pushText(name, rtfToText(buf), size, items, docs, "RTF");
    } else if (["txt", "csv", "xml", "html", "htm", "md", "json"].includes(e)) {
      let text = decodeText(new Uint8Array(buf));
      if (e === "html" || e === "htm") text = htmlToText(text);
      pushText(name, text, size, items, docs, "Текст");
    } else if (["jpg", "jpeg", "png", "webp", "gif", "heic"].includes(e)) {
      const img = await imageToBlock(buf, e);
      docs.push(img);
      items.push({ name, size, status: "ok", note: "Изображение" });
    } else if (e === "zip") {
      if (depth > 2) throw new Error("слишком глубокая вложенность архивов");
      const zip = await JSZip.loadAsync(buf, { decodeFileName });
      const entries = Object.values(zip.files).filter(
        (f) => !f.dir && !f.name.startsWith("__MACOSX") && !/(^|\/)\./.test(f.name)
      );
      if (!entries.length) throw new Error("архив пустой");
      items.push({ name, size, status: "ok", note: `Архив: ${entries.length} файл(ов)` });
      for (const f of entries) {
        const inner = await f.async("arraybuffer");
        await processEntry(`${name} → ${f.name}`, inner, items, docs, depth + 1);
      }
    } else if (["rar", "7z"].includes(e)) {
      throw new Error("архивы RAR/7z не поддерживаются — распакуйте и выберите файлы или упакуйте в ZIP");
    } else {
      throw new Error("этот формат не поддерживается");
    }
  } catch (err) {
    items.push({ name, size, status: "error", note: err.message || String(err) });
  }
}

function pushText(name, text, size, items, docs, note) {
  text = (text || "").replace(/\n{3,}/g, "\n\n").trim();
  if (!text) throw new Error("в файле нет текста");
  docs.push({
    type: "document",
    title: name,
    source: { type: "text", media_type: "text/plain", data: text },
  });
  items.push({ name, size, status: "ok", note: `${note}, ${text.length.toLocaleString("ru-RU")} знаков` });
}

// ---------- Кодировки ----------

function toBase64(buf) {
  const bytes = new Uint8Array(buf);
  let bin = "";
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    bin += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
  }
  return btoa(bin);
}

function decodeText(bytes) {
  try {
    return new TextDecoder("utf-8", { fatal: true }).decode(bytes);
  } catch {
    return new TextDecoder("windows-1251").decode(bytes);
  }
}

// Имена файлов в ZIP из Windows часто в кодировке CP866.
function decodeFileName(bytes) {
  const arr = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  try {
    return new TextDecoder("utf-8", { fatal: true }).decode(arr);
  } catch {
    return new TextDecoder("ibm866").decode(arr);
  }
}

// ---------- Word (.docx) ----------

async function docxToText(buf) {
  const mammoth = (await import("mammoth")).default;
  const { value: html } = await mammoth.convertToHtml({ arrayBuffer: buf });
  return htmlToText(html);
}

// HTML → текст с сохранением таблиц (строки через « | »).
function htmlToText(html) {
  const doc = new DOMParser().parseFromString(html, "text/html");
  doc.querySelectorAll("script,style").forEach((n) => n.remove());
  const out = [];
  const walk = (node) => {
    for (const child of node.childNodes) {
      if (child.nodeType === 3) {
        out.push(child.textContent);
        continue;
      }
      if (child.nodeType !== 1) continue;
      const tag = child.tagName;
      if (tag === "TABLE") {
        out.push("\n");
        for (const row of child.querySelectorAll("tr")) {
          const cells = [...row.children].map((c) => c.textContent.replace(/\s+/g, " ").trim());
          out.push("| " + cells.join(" | ") + " |\n");
        }
        out.push("\n");
        continue;
      }
      if (tag === "BR") {
        out.push("\n");
        continue;
      }
      if (tag === "LI") out.push("\n• ");
      walk(child);
      if (/^(P|DIV|H[1-6]|LI|TR|SECTION|ARTICLE)$/.test(tag)) out.push("\n");
    }
  };
  walk(doc.body);
  return out.join("").replace(/[ \t]+\n/g, "\n");
}

// ---------- Word 97-2003 (.doc): приблизительное извлечение текста ----------

function docToText(buf) {
  const bytes = new Uint8Array(buf);
  // Текст с кириллицей в .doc хранится в UTF-16LE. Ищем длинные «читаемые» участки.
  const u16 = new TextDecoder("utf-16le").decode(bytes.subarray(0, bytes.length - (bytes.length % 2)));
  const runs = u16.match(/[\u0020-\u007E\u00A0-\u00FF\u0400-\u04FF\u2010-\u2030\u2116\r\n\t\u0007]{20,}/g) || [];
  let text = runs
    .filter((r) => /[А-Яа-яЁё]{3,}/.test(r) || /[A-Za-z]{4,}\s[A-Za-z]{4,}/.test(r))
    .join("\n")
    .replace(/\u0007/g, " | ")
    .replace(/\r/g, "\n");
  if (text.length < 200) {
    // Документ без Юникода: текст в однобайтовой кодировке Windows-1251.
    const s = new TextDecoder("windows-1251").decode(bytes);
    const r2 = s.match(/[ -~Ѐ-ӿ№«»—–\r\n\t]{20,}/g) || [];
    text = r2.filter((r) => /[А-Яа-яЁё]{3,}/.test(r)).join("\n").replace(/\r/g, "\n");
  }
  return text;
}

// ---------- Excel (.xlsx) ----------

async function xlsxToText(buf) {
  const zip = await JSZip.loadAsync(buf);
  const parse = (s) => new DOMParser().parseFromString(s, "application/xml");
  const shared = [];
  const ss = zip.file("xl/sharedStrings.xml");
  if (ss) {
    const d = parse(await ss.async("string"));
    for (const si of d.getElementsByTagName("si")) {
      shared.push([...si.getElementsByTagName("t")].map((t) => t.textContent).join(""));
    }
  }
  // Имена листов по порядку из workbook.xml + связи.
  const names = [];
  const wb = zip.file("xl/workbook.xml");
  const rels = zip.file("xl/_rels/workbook.xml.rels");
  const relMap = {};
  if (rels) {
    const d = parse(await rels.async("string"));
    for (const r of d.getElementsByTagName("Relationship")) {
      relMap[r.getAttribute("Id")] = r.getAttribute("Target").replace(/^\/?(xl\/)?/, "xl/");
    }
  }
  if (wb) {
    const d = parse(await wb.async("string"));
    for (const sh of d.getElementsByTagName("sheet")) {
      const rid = sh.getAttribute("r:id") || sh.getAttributeNS("http://schemas.openxmlformats.org/officeDocument/2006/relationships", "id");
      if (relMap[rid]) names.push({ name: sh.getAttribute("name"), path: relMap[rid] });
    }
  }
  if (!names.length) {
    zip.folder("xl/worksheets").forEach((p, f) => {
      if (/\.xml$/.test(p)) names.push({ name: p.replace(".xml", ""), path: f.name });
    });
  }
  const parts = [];
  for (const { name, path } of names) {
    const f = zip.file(path);
    if (!f) continue;
    const d = parse(await f.async("string"));
    const lines = [];
    for (const row of d.getElementsByTagName("row")) {
      const cells = [];
      for (const c of row.getElementsByTagName("c")) {
        const t = c.getAttribute("t");
        let v = "";
        if (t === "s") v = shared[+c.getElementsByTagName("v")[0]?.textContent] ?? "";
        else if (t === "inlineStr") v = [...c.getElementsByTagName("t")].map((x) => x.textContent).join("");
        else v = c.getElementsByTagName("v")[0]?.textContent ?? "";
        cells.push(String(v).replace(/\s+/g, " ").trim());
      }
      while (cells.length && !cells[cells.length - 1]) cells.pop();
      if (cells.some(Boolean)) lines.push("| " + cells.join(" | ") + " |");
    }
    if (lines.length) parts.push(`Лист «${name}»:\n${lines.join("\n")}`);
  }
  return parts.join("\n\n");
}

// ---------- RTF ----------

function rtfToText(buf) {
  const src = new TextDecoder("latin1").decode(new Uint8Array(buf));
  const cp1251 = new TextDecoder("windows-1251");
  let out = "";
  let i = 0;
  const stack = [];
  let skip = 0; // глубина пропускаемых групп (шрифты, стили, картинки)
  let depth = 0;
  let uc = 1;
  let pendingSkip = 0;
  const bytes = [];
  const flush = () => {
    if (bytes.length) {
      out += cp1251.decode(new Uint8Array(bytes));
      bytes.length = 0;
    }
  };
  const emit = (s) => {
    flush();
    if (!skip) out += s;
  };
  while (i < src.length) {
    const ch = src[i];
    if (ch === "{") {
      flush();
      depth++;
      stack.push(skip);
      i++;
      continue;
    }
    if (ch === "}") {
      flush();
      skip = stack.pop() ?? 0;
      depth--;
      i++;
      continue;
    }
    if (ch === "\\") {
      const next = src[i + 1];
      if (next === "'") {
        const hex = src.substr(i + 2, 2);
        if (pendingSkip > 0) pendingSkip--;
        else if (!skip) bytes.push(parseInt(hex, 16));
        i += 4;
        continue;
      }
      if (next === "\\" || next === "{" || next === "}") {
        emit(next);
        i += 2;
        continue;
      }
      if (next === "*") {
        skip = skip || depth;
        i += 2;
        continue;
      }
      const m = /^\\([a-z]+)(-?\d+)? ?/i.exec(src.slice(i, i + 40));
      if (m) {
        const [whole, word, arg] = m;
        i += whole.length;
        if (["fonttbl", "colortbl", "stylesheet", "info", "pict", "object", "header", "footer", "themedata", "datastore", "latentstyles", "listtable", "listoverridetable", "rsidtbl", "generator", "xmlnstbl"].includes(word)) {
          skip = skip || depth;
        } else if (word === "par" || word === "line" || word === "row") emit("\n");
        else if (word === "cell") emit(" | ");
        else if (word === "tab") emit("\t");
        else if (word === "uc") uc = +arg;
        else if (word === "u") {
          let code = +arg;
          if (code < 0) code += 65536;
          emit(String.fromCharCode(code));
          pendingSkip = uc;
        }
        continue;
      }
      i += 2;
      continue;
    }
    if (ch === "\r" || ch === "\n") {
      i++;
      continue;
    }
    if (pendingSkip > 0) {
      pendingSkip--;
      i++;
      continue;
    }
    if (!skip) {
      flush();
      out += ch;
    }
    i++;
  }
  flush();
  return out;
}

// ---------- Изображения (сканы, фото страниц) ----------

async function imageToBlock(buf, e) {
  const type = e === "jpg" ? "image/jpeg" : `image/${e}`;
  const blob = new Blob([buf], { type });
  let bitmap;
  try {
    bitmap = await createImageBitmap(blob);
  } catch {
    throw new Error("не удалось открыть изображение (попробуйте JPG или PNG)");
  }
  const scale = Math.min(1, MAX_IMAGE_SIDE / Math.max(bitmap.width, bitmap.height));
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(bitmap.width * scale);
  canvas.height = Math.round(bitmap.height * scale);
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = "#fff";
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  const dataUrl = canvas.toDataURL("image/jpeg", 0.85);
  return {
    type: "image",
    source: { type: "base64", media_type: "image/jpeg", data: dataUrl.split(",")[1] },
  };
}
