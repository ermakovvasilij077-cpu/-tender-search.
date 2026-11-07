"""Анализ тендерной документации (извещение, документация, проект договора).

Извлекает текст из .docx / .pdf / .txt / .html, находит ключевые условия
(обеспечение заявки и договора, аванс, сроки оплаты и поставки, неустойки,
требования к участникам) и помечает типичные риски.

Это эвристики на регулярных выражениях: они ускоряют первичный просмотр,
но не заменяют чтение документации целиком.
"""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree

W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


# ---------------------------------------------------------------- извлечение текста

def read_docx(path: Path) -> str:
    with zipfile.ZipFile(path) as zf:
        xml = zf.read("word/document.xml")
    root = ElementTree.fromstring(xml)
    paragraphs = []
    for p in root.iter(W_NS + "p"):
        parts = [t.text or "" for t in p.iter(W_NS + "t")]
        if parts:
            paragraphs.append("".join(parts))
    return "\n".join(paragraphs)


def read_pdf(path: Path) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover - зависит от окружения
        raise RuntimeError("Для PDF установите pypdf: pip install pypdf") from exc
    reader = PdfReader(str(path))
    return "\n".join(page.extract_text() or "" for page in reader.pages)


def read_html(path: Path) -> str:
    from bs4 import BeautifulSoup
    return BeautifulSoup(_read_text_file(path), "html.parser").get_text("\n")


def _read_text_file(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8", "cp1251"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def extract_text(path: str | Path) -> str:
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".docx":
        return read_docx(path)
    if suffix == ".pdf":
        return read_pdf(path)
    if suffix in (".html", ".htm"):
        return read_html(path)
    if suffix == ".doc":
        raise RuntimeError(f"{path.name}: формат .doc не поддерживается, сохраните файл как .docx")
    return _read_text_file(path)


# ---------------------------------------------------------------- правила поиска

_PCT = r"(\d{1,3}(?:[.,]\d+)?)\s*(?:\([^)]{0,40}\)\s*)?(?:%|процент)"
_DAYS = r"(\d{1,3})\s*\(?[а-яё\s-]*\)?\s*(рабоч\w*|календарн\w*)?\s*дн"


@dataclass
class Finding:
    key: str
    label: str
    value: str
    context: str


@dataclass
class Risk:
    level: str  # "высокий" | "средний" | "инфо"
    message: str


@dataclass
class AnalysisReport:
    findings: list[Finding] = field(default_factory=list)
    risks: list[Risk] = field(default_factory=list)
    keywords: dict[str, int] = field(default_factory=dict)

    def get(self, key: str) -> Finding | None:
        return next((f for f in self.findings if f.key == key), None)

    def to_dict(self) -> dict:
        return {
            "findings": [f.__dict__ for f in self.findings],
            "risks": [r.__dict__ for r in self.risks],
            "keywords": self.keywords,
        }


# (ключ, подпись, регулярка «якоря», регулярка значения рядом с якорем)
RULES: list[tuple[str, str, str, str]] = [
    ("bid_security", "Обеспечение заявки", r"обеспечени\w*\s+заявк", _PCT),
    ("contract_security", "Обеспечение исполнения договора",
     r"обеспечени\w*\s+исполнени\w*\s+(?:договор|контракт)", _PCT),
    ("warranty_security", "Обеспечение гарантийных обязательств",
     r"обеспечени\w*\s+гарантийн", _PCT),
    ("advance", "Аванс", r"аванс", _PCT),
    ("payment_term", "Срок оплаты", r"(?:оплат\w*|расч[её]т\w*)[^.]{0,80}?(?:в\s+течение|не\s+позднее)", _DAYS),
    ("delivery_term", "Срок поставки/выполнения",
     r"(?:срок\w*\s+(?:поставк|выполнени|оказани)|поставк\w*[^.]{0,40}в\s+течение)", _DAYS),
    ("penalty", "Неустойка (пени/штраф)", r"(?:пен[ияей]|штраф|неустойк)", _PCT),
    ("warranty", "Гарантийный срок", r"гарантийн\w*\s+срок", r"(\d{1,3})\s*\(?[а-яё\s-]*\)?\s*(месяц\w*|мес\.|год\w*|лет)"),
]

KEYWORDS = {
    "или эквивалент": r"или\s+эквивалент",
    "эквивалент не допускается": r"эквивалент\w*\s+не\s+допуска",
    "товарный знак": r"товарн\w+\s+знак",
    "МСП": r"(?:субъект\w*\s+малого|\bМСП\b)",
    "приоритет российских товаров": r"приоритет\w*[^.]{0,60}российск",
    "национальный режим / ПП 1875": r"(?:национальн\w+\s+режим|1875)",
    "опыт исполнения": r"опыт\w*\s+(?:исполнени|выполнени|поставк)",
    "СРО / лицензия": r"(?:\bСРО\b|лицензи)",
    "банковская гарантия": r"банковск\w+\s+гаранти",
    "переторжка": r"переторжк",
    "односторонний отказ": r"односторонн\w+\s+(?:отказ|порядк)",
    "приёмка с экспертизой": r"экспертиз",
}


def _context(text: str, start: int, end: int, pad: int = 120) -> str:
    s = max(0, start - pad)
    e = min(len(text), end + pad)
    return " ".join(text[s:e].split())


def _find_rule(text: str, key: str, label: str, anchor: str, value_re: str) -> Finding | None:
    for m in re.finditer(anchor, text, re.IGNORECASE):
        window = text[m.start(): m.end() + 250]
        # значение ищем только в пределах того же предложения
        window = re.split(r"\n|\.\s", window, maxsplit=1)[0]
        if re.search(r"не\s+(?:предусм|установл|требует)", window, re.IGNORECASE):
            continue
        v = re.search(value_re, window, re.IGNORECASE)
        if v:
            value = " ".join(g for g in v.groups() if g) if v.groups() else v.group(0)
            if value_re is _DAYS:
                kind = v.group(2) or ""
                value = f"{v.group(1)} {'раб.' if kind.startswith('раб') else 'кал.' if kind else ''} дн.".replace("  ", " ")
            elif value_re is _PCT:
                value = v.group(1).replace(",", ".") + "%"
            return Finding(key, label, value, _context(text, m.start(), m.end() + v.end()))
    return None


def _num(value: str) -> float | None:
    m = re.search(r"\d+(?:\.\d+)?", value)
    return float(m.group(0)) if m else None


def assess_risks(report: AnalysisReport, text: str) -> list[Risk]:
    risks: list[Risk] = []
    low = text.lower()

    def val(key: str) -> float | None:
        f = report.get(key)
        return _num(f.value) if f else None

    cs = val("contract_security")
    if cs is not None and cs >= 20:
        risks.append(Risk("высокий", f"Обеспечение исполнения договора {cs:g}% — заметно связывает оборотные средства"))
    elif cs is not None and cs >= 10:
        risks.append(Risk("средний", f"Обеспечение исполнения договора {cs:g}%"))

    bs = val("bid_security")
    if bs is not None and bs > 5:
        risks.append(Risk("средний", f"Обеспечение заявки {bs:g}% (выше 5%)"))

    pay = report.get("payment_term")
    if pay:
        days = _num(pay.value) or 0
        if days > 30:
            risks.append(Risk("высокий", f"Длинная отсрочка оплаты: {pay.value} — учтите стоимость денег"))
        elif days > 15:
            risks.append(Risk("средний", f"Отсрочка оплаты: {pay.value}"))

    if report.get("advance") is None:
        risks.append(Risk("инфо", "Аванс не найден — закладывайте финансирование поставки за свой счёт"))

    dl = report.get("delivery_term")
    if dl and (_num(dl.value) or 99) <= 5:
        risks.append(Risk("высокий", f"Очень короткий срок поставки/выполнения: {dl.value}"))

    pen = val("penalty")
    if pen is not None and pen >= 10:
        risks.append(Risk("средний", f"Высокий штраф/неустойка: {pen:g}%"))

    if report.keywords.get("эквивалент не допускается") or (
        report.keywords.get("товарный знак") and not report.keywords.get("или эквивалент")
    ):
        risks.append(Risk("высокий", "Указан товарный знак без эквивалента — возможна закупка «под поставщика»"))

    if report.keywords.get("односторонний отказ"):
        risks.append(Risk("инфо", "Предусмотрен односторонний отказ заказчика — проверьте основания"))

    if "без возможности" in low and "субподряд" in low:
        risks.append(Risk("средний", "Ограничение на привлечение субподрядчиков/соисполнителей"))

    return risks


def analyze_text(text: str) -> AnalysisReport:
    report = AnalysisReport()
    for key, label, anchor, value_re in RULES:
        f = _find_rule(text, key, label, anchor, value_re)
        if f:
            report.findings.append(f)
    for name, pattern in KEYWORDS.items():
        n = len(re.findall(pattern, text, re.IGNORECASE))
        if n:
            report.keywords[name] = n
    report.risks = assess_risks(report, text)
    return report


def analyze_files(paths: list[str | Path]) -> AnalysisReport:
    text = "\n\n".join(extract_text(p) for p in paths)
    return analyze_text(text)


def format_report(report: AnalysisReport) -> str:
    lines = ["== Ключевые условия =="]
    if not report.findings:
        lines.append("  (не найдено)")
    for f in report.findings:
        lines.append(f"  {f.label}: {f.value}")
        lines.append(f"      …{f.context}…")
    lines.append("\n== Упоминания ==")
    for k, n in report.keywords.items():
        lines.append(f"  {k}: {n}")
    lines.append("\n== Риски ==")
    if not report.risks:
        lines.append("  явных рисков не найдено")
    for r in report.risks:
        lines.append(f"  [{r.level}] {r.message}")
    return "\n".join(lines)
