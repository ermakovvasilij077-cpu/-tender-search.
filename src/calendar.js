// Экспорт сроков закупки в календарь телефона (.ics) с напоминаниями.

function pad(n) {
  return String(n).padStart(2, "0");
}

function esc(s) {
  return String(s || "")
    .replace(/\\/g, "\\\\")
    .replace(/\n/g, "\\n")
    .replace(/[,;]/g, (m) => "\\" + m);
}

export function parseDeadline(d) {
  if (!d?.date || !/^\d{4}-\d{2}-\d{2}$/.test(d.date)) return null;
  const [y, m, day] = d.date.split("-").map(Number);
  const t = /^(\d{1,2}):(\d{2})$/.exec(d.time || "");
  return t ? new Date(y, m - 1, day, +t[1], +t[2]) : new Date(y, m - 1, day, 23, 59);
}

export function buildIcs(tender, deadlines) {
  const a = tender.analysis;
  const title = a.tender.number && a.tender.number !== "не указано" ? `№${a.tender.number}` : a.tender.title;
  const now = new Date();
  const stamp = `${now.getUTCFullYear()}${pad(now.getUTCMonth() + 1)}${pad(now.getUTCDate())}T${pad(now.getUTCHours())}${pad(now.getUTCMinutes())}00Z`;
  const lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Tender Assistant//RU", "CALSCALE:GREGORIAN"];
  deadlines.forEach((d, i) => {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(d.date || "")) return;
    const date = d.date.replace(/-/g, "");
    const t = /^(\d{1,2}):(\d{2})$/.exec(d.time || "");
    lines.push("BEGIN:VEVENT", `UID:${tender.id}-${i}@tender-assistant`, `DTSTAMP:${stamp}`);
    if (t) {
      const start = `${date}T${pad(t[1])}${t[2]}00`;
      lines.push(`DTSTART:${start}`, `DTEND:${start}`);
    } else {
      const next = new Date(d.date + "T00:00:00Z");
      next.setUTCDate(next.getUTCDate() + 1);
      lines.push(`DTSTART;VALUE=DATE:${date}`, `DTEND;VALUE=DATE:${next.toISOString().slice(0, 10).replace(/-/g, "")}`);
    }
    lines.push(
      `SUMMARY:${esc(`${d.title} — ${title}`)}`,
      `DESCRIPTION:${esc(`${a.tender.title}\nЗаказчик: ${a.tender.customer}\n${d.note || ""}`)}`,
      "BEGIN:VALARM",
      "ACTION:DISPLAY",
      `DESCRIPTION:${esc(d.title)}`,
      "TRIGGER:-P1D",
      "END:VALARM",
      "BEGIN:VALARM",
      "ACTION:DISPLAY",
      `DESCRIPTION:${esc(d.title)}`,
      "TRIGGER:-PT3H",
      "END:VALARM",
      "END:VEVENT"
    );
  });
  lines.push("END:VCALENDAR");
  return lines.join("\r\n");
}

export function downloadFile(name, content, type) {
  const blob = new Blob([content], { type });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}
