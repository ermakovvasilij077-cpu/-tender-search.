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
    """Текст абзацев и таблиц (строки таблиц — через « | »)."""
    with zipfile.ZipFile(path) as zf:
        xml = zf.read("word/document.xml")
    root = ElementTree.fromstring(xml)
    body = root.find(W_NS + "body")
    lines: list[str] = []

    def para_text(p) -> str:
        return "".join(t.text or "" for t in p.iter(W_NS + "t"))

    for el in (body if body is not None else root):
        if el.tag == W_NS + "p":
            t = para_text(el)
            if t.strip():
                lines.append(t)
        elif el.tag == W_NS + "tbl":
            for tr in el.iter(W_NS + "tr"):
                cells = [" ".join(para_text(p) for p in tc.iter(W_NS + "p")).strip()
                         for tc in tr.findall(W_NS + "tc")]
                if any(cells):
                    lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def read_xlsx(path: Path) -> str:
    """Все листы .xlsx построчно, ячейки через « | » (без сторонних библиотек)."""
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with zipfile.ZipFile(path) as zf:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            for si in ElementTree.fromstring(zf.read("xl/sharedStrings.xml")).iter(ns + "si"):
                shared.append("".join(t.text or "" for t in si.iter(ns + "t")))
        sheets = sorted(n for n in zf.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml$", n))
        lines: list[str] = []
        for name in sheets:
            for row in ElementTree.fromstring(zf.read(name)).iter(ns + "row"):
                cells = []
                for c in row.iter(ns + "c"):
                    v = c.find(ns + "v")
                    if c.get("t") == "s" and v is not None:
                        cells.append(shared[int(v.text)])
                    elif c.get("t") == "inlineStr":
                        cells.append("".join(t.text or "" for t in c.iter(ns + "t")))
                    elif v is not None and v.text:
                        cells.append(v.text)
                if any(x.strip() for x in cells):
                    lines.append("| " + " | ".join(x.strip() for x in cells) + " |")
    return "\n".join(lines)


def read_with_textutil(path: Path) -> str:
    """.doc / .rtf / .xls через textutil (есть в каждом macOS)."""
    import shutil
    import subprocess
    if shutil.which("textutil"):
        r = subprocess.run(["textutil", "-convert", "txt", "-stdout", str(path)],
                           capture_output=True, timeout=120)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.decode("utf-8", errors="replace")
    raise RuntimeError(f"{path.name}: формат {path.suffix} не читается, сохраните как .docx/.xlsx/.pdf")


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
    if suffix in (".xlsx", ".xlsm"):
        return read_xlsx(path)
    if suffix == ".pdf":
        return read_pdf(path)
    if suffix in (".html", ".htm"):
        return read_html(path)
    if suffix in (".doc", ".rtf", ".xls", ".odt"):
        return read_with_textutil(path)
    if suffix in (".txt", ".csv", ".xml", ""):
        return _read_text_file(path)
    raise RuntimeError(f"{path.name}: формат {suffix} не поддерживается")


SUPPORTED = (".docx", ".xlsx", ".xlsm", ".pdf", ".html", ".htm", ".doc", ".rtf", ".xls", ".odt", ".txt", ".csv", ".xml")


def expand_files(paths: list[str | Path], workdir: Path | None = None) -> list[Path]:
    """Раскрывает .zip-архивы (ЕИС часто выкладывает документацию архивом)."""
    import tempfile
    out: list[Path] = []
    for p in map(Path, paths):
        if p.suffix.lower() == ".zip":
            dest = Path(tempfile.mkdtemp(prefix="tender-zip-", dir=workdir))
            with zipfile.ZipFile(p) as zf:
                for info in zf.infolist():
                    name = info.filename
                    if not (info.flag_bits & 0x800):  # имена в cp866 (архивы из Windows)
                        try:
                            name = name.encode("cp437").decode("cp866")
                        except (UnicodeEncodeError, UnicodeDecodeError):
                            pass
                    if info.is_dir() or Path(name).suffix.lower() not in SUPPORTED + (".zip",):
                        continue
                    target = dest / Path(name).name
                    target.write_bytes(zf.read(info))
                    out.extend(expand_files([target], workdir))
        else:
            out.append(p)
    return out


# ---------------------------------------------------------------- правила поиска

_PCT = r"(\d{1,3}(?:[.,]\d+)?)\s*(?:\([^)]{0,40}\)\s*)?(?:%|процент)"
_DAYS = r"(\d{1,3})\s*(?:\([а-яё\s-]*\))?\s*(рабоч\w*|календарн\w*)?\s*дн"
_MONEY = (r"(\d{1,3}(?:[\s ]\d{3})+(?:[.,]\d{1,2})?|\d{4,}(?:[.,]\d{1,2})?)"
          r"\s*(?:\([^)]{0,120}\)\s*)?(?:руб|₽|р\.)")
_TIME = r"(\d{1,2}(?:[:.]|\s*ч\.?\s*)\d{2})"
_DATE = r"(\d{2}\.\d{2}\.\d{4})(?:[^\d\n|]{0,25}" + _TIME + ")?"
_REST = "REST"  # значение — остаток строки после якоря
_NEG = r"не\s+(?:предусм|установл|требует|требуют|устанавлива|взима)"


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
    criteria: list[dict] = field(default_factory=list)
    items: list[str] = field(default_factory=list)
    requirements: list[str] = field(default_factory=list)
    penalties: list[Finding] = field(default_factory=list)
    files: list[dict] = field(default_factory=list)
    ai: dict | None = None

    def get(self, key: str) -> Finding | None:
        return next((f for f in self.findings if f.key == key), None)

    def to_dict(self) -> dict:
        return {
            "findings": [f.__dict__ for f in self.findings],
            "risks": [r.__dict__ for r in self.risks],
            "keywords": self.keywords,
            "criteria": self.criteria,
            "items": self.items,
            "requirements": self.requirements,
            "penalties": [f.__dict__ for f in self.penalties],
            "files": self.files,
            "ai": self.ai,
        }


# (ключ, подпись, якоря по приоритету, регулярки значения по порядку)
RULES: list[tuple[str, str, tuple[str, ...], tuple[str, ...]]] = [
    ("subject", "Предмет закупки",
     (r"наименование\s+предмета\s+(?:закупки|договора)\s*:?",
      r"на\s+право\s+заключения\s+договора\s+(?:на\s+)?",
      r"(?:^|\n)\|?\s*(?:предмет\s+(?:договора|закупки)|наименование\s+(?:закупки|лота))\s*[:|]"), (_REST,)),
    ("customer", "Заказчик",
     (r"наименование\s+заказчика\s*:?", r"(?:^|\n)\|\s*заказчик\s*\|", r"полное\s+наименование\s*:?"), (_REST,)),
    ("nmc", "Начальная (максимальная) цена",
     (r"начальн\w*\s*\(?\s*максимальн\w*\s*\)?\s*цен\w*", r"\bНМЦ[ДК]?\b"), (_MONEY,)),
    ("bid_deadline", "Окончание подачи заявок",
     (r"(?:окончани\w*|последн\w*\s+д\w+)[^.\n]{0,60}?подач\w*[^.\n]{0,25}?заяв\w*(?:[^:\n|]{0,60}:)?",), (_DATE,)),
    ("summary_date", "Рассмотрение / подведение итогов",
     (r"подведени\w*\s+итог\w*(?:[^:\n|]{0,60}:)?",
      r"рассмотрени\w*\s+(?:и\s+оценк\w*\s+)?(?:вторых\s+частей\s+)?заяв\w*(?:[^:\n|]{0,60}:)?"), (_DATE,)),
    ("bid_security", "Обеспечение заявки", (r"обеспечени\w*\s+заявк",), (_PCT, _MONEY)),
    ("contract_security", "Обеспечение исполнения договора",
     (r"обеспечени\w*\s+исполнени\w*\s+(?:договор|контракт)",), (_PCT, _MONEY)),
    ("warranty_security", "Обеспечение гарантийных обязательств",
     (r"обеспечени\w*\s+гарантийн",), (_PCT, _MONEY)),
    ("advance", "Аванс", (r"аванс",), (_PCT, _MONEY)),
    ("payment_term", "Срок оплаты",
     (r"(?:оплат[уаы]\b|оплачивает|оплачиваетс\w*|расч[её]ты?\b)[^.]{0,250}?(?:в\s+течение|не\s+позднее|в\s+срок\s+не\s+более)",), (_DAYS,)),
    ("delivery_term", "Срок поставки/выполнения",
     (r"(?:срок\w*\s+(?:поставк|выполнени|оказани)|поставк\w*[^.]{0,40}в\s+течение)",), (_DAYS,)),
    ("delivery_place", "Место поставки",
     (r"мест\w*\s+поставки\s*\(адрес\)\s*:?", r"адрес\s+(?:места\s+)?(?:поставки|доставки)\s*:?",
      r"мест\w*\s+(?:поставк\w*|доставк\w*|выполнени\w*\s+работ|оказани\w*\s+услуг)(?:\s+(?:товар\w*|продукци\w*))?"),
     (_REST,)),
    ("contract_period", "Срок действия договора",
     (r"действует\s+(?:по|до)\s+(?=«?\s*\d)",
      r"(?:договор\w*[^.]{0,80})?в\s+течение\s+(?=\d+\s*(?:\([^)]*\)\s*)?месяц\w*\s+с\s+(?:даты|момента|дня)\s+(?:его\s+)?заключени)",
      r"срок\w*\s+(?:действия|исполнения)\s+договора\s*[:—–-]"), (_REST,)),
    ("warranty", "Гарантийный срок", (r"гарантийн\w*\s+срок",),
     (r"(\d{1,3})\s*(?:\([а-яё\s-]*\))?\s*(месяц\w*|мес\.|год\w*|лет)",)),
    ("shelf_life", "Остаточный срок годности", (r"остаточн\w*\s+срок\w*\s+годност",), (_PCT,)),
]

# проверка «похоже ли на значение» для полей-строк
_VALID = {
    "subject": lambda v: len(v) >= 6 and not v.startswith(("«", '"', "в ", "и ", "до ")) and "поставщик товара" not in v.lower(),
    "customer": lambda v: re.search(r"(?:ООО|АО|ПАО|ГБУ|ФГБУ|МУП|ГУП|ФГУП|учреждени|обществ|компани|предприяти|«)", v, re.I) is not None,
    "delivery_place": lambda v: re.search(r"(?:\d|обл|г\.|город|ул\.|улиц|район|край|респ|округ|аэропорт|поселок|посёлок|склад)", v, re.I) is not None
    and not re.match(r"(?:выполнени|оказани|работ|услуг)", v, re.I),
    "contract_period": lambda v: re.match(r"\s*(?:до\s+|по\s+)?(?:«?\s*\d{1,2}\s*»?\s*[а-яё]+\s+\d{4}|\d{2}\.\d{2}\.\d{4}|\d+\s*(?:\([^)]*\)\s*)?(?:месяц|год|лет|календарн))", v, re.I) is not None,
}

PROCEDURES = [
    ("конкурс", r"конкурс\w*\s+в\s+электронной\s+форме|электронн\w*\s+конкурс|открыт\w*\s+конкурс"),
    ("аукцион", r"аукцион\w*\s+в\s+электронной\s+форме|электронн\w*\s+аукцион|открыт\w*\s+аукцион"),
    ("запрос котировок", r"запрос\w*\s+котировок"),
    ("запрос предложений", r"запрос\w*\s+предложений"),
    ("закупка у единственного поставщика", r"единственн\w*\s+поставщик"),
]
PLATFORM_DOMAINS = {"roseltorg": "Росэлторг", "rts-tender": "РТС-тендер", "sberbank-ast": "Сбербанк-АСТ",
                    "etpgpb": "ЭТП ГПБ", "fabrikant": "Фабрикант", "b2b-center": "B2B-Center", "tektorg": "ТЭК-Торг",
                    "otc.ru": "OTC.ru", "tender.pro": "Tender.Pro", "lot-online": "РАД", "zakazrf": "ZakazRF"}
PLATFORMS = (r"(Росэлторг|РТС-тендер|Сбербанк-АСТ|ЭТП\s+ГПБ|Фабрикант|B2B-Center|ТЭК-Торг|"
             r"ЕЭТП|OTC\.ru|ТендерПро|Tender\.Pro|lot-online|РАД|ZakazRF|АГЗ\s+РТ|Электронная\s+торговая\s+площадка\s+[«\"][^»\"]{3,40}[»\"])")

KEYWORDS = {
    "или эквивалент": r"или\s+эквивалент",
    "эквивалент не допускается": r"эквивалент\w*\s+не\s+допуска",
    "товарный знак": r"товарн\w+\s+знак",
    "МСП": r"(?:субъект\w*\s+малого|\bМСП\b)",
    "только для МСП": r"(?:участник\w*\s+(?:закупки\s+)?(?:могут\s+быть\s+)?только\s+субъект|только\s+(?:для\s+)?(?:субъектов\s+)?МСП)",
    "приоритет российских товаров": r"приоритет\w*[^.]{0,60}российск",
    "национальный режим / ПП 1875": r"(?:национальн\w+\s+режим|1875)",
    "опыт исполнения": r"опыт\w*\s+(?:исполнени|выполнени|поставк)",
    "СРО / лицензия": r"(?:\bСРО\b|лицензи)",
    "банковская гарантия": r"банковск\w+\s+гаранти",
    "переторжка": r"переторжк",
    "односторонний отказ": r"односторонн\w+\s+(?:отказ|порядк)",
    "приёмка с экспертизой": r"экспертиз",
    "ISO 22000 / ХАССП": r"(?:ISO\s*22000|ХАССП|HACCP)",
    "ЭДО / УПД": r"(?:\bЭДО\b|электронн\w+\s+документооборот|\bУПД\b)",
    "несколько победителей": r"(?:нескольк\w+|двум|тр[её]м|три)\s+(?:победител|участник\w+\s+закупки)",
}

CRITERIA = [
    ("Цена", r"цен\w*\s*(?:договора|предложени\w*)?"),
    ("Качество", r"качеств\w*"),
    ("Квалификация", r"квалификац\w*"),
    ("Опыт", r"опыт\w*"),
    ("Деловая репутация", r"делов\w+\s+репутац\w*"),
    ("Финансовая устойчивость", r"финансов\w+\s+(?:устойчив|состояни)\w*"),
    ("Срок поставки", r"срок\w*\s+поставк\w*"),
    ("Наличие ресурсов", r"(?:наличи\w+\s+)?(?:материальн|трудов|кадров)\w*\s+ресурс\w*"),
]

_UNIT = r"(?:кг|шт|л|т|м2|м3|м|упак|пач|компл|ед|усл|рул|коробк|бут|бан)\.?"


def _context(text: str, start: int, end: int, pad: int = 120) -> str:
    s = max(0, start - pad)
    e = min(len(text), end + pad)
    return " ".join(text[s:e].split())


def _clean_rest(window: str) -> str:
    v = window.split("\n", 1)[0]
    v = re.split(r"\s+(?:Место\s+нахождения|Почтовый\s+адрес|ИНН\b|Адрес\b|Описание\s+предмета|Контактн)", v, maxsplit=1)[0]
    v = re.sub(r"^[\s:—–\-|]+", "", v)
    v = v.split("|", 1)[0]
    return v.strip(" ;:,.")[:220]


_MONTHS = {m: i for i, m in enumerate(("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
                                         "сентября", "октября", "ноября", "декабря"), 1)}
_WORD_DATE = r"«\s*(\d{1,2})\s*»\s*([а-яё]+)\s+(\d{4})(?:[^\d\n|]{0,25}" + _TIME + ")?"


def _hhmm(t: str) -> str:
    h, m = re.findall(r"\d+", t)[:2]
    return f"{int(h):02d}:{m}"


def _word_date(line: str) -> str | None:
    w = re.search(_WORD_DATE, line, re.I)
    if w and w.group(2).lower() in _MONTHS:
        return (f"{int(w.group(1)):02d}.{_MONTHS[w.group(2).lower()]:02d}.{w.group(3)}"
                + (f" {_hhmm(w.group(4))}" if w.group(4) else ""))
    return None


def _find_rule(text: str, key: str, label: str, anchors: tuple[str, ...], value_res: tuple[str, ...]) -> Finding | None:
    negated: Finding | None = None
    blank: Finding | None = None
    for anchor in anchors:
        matches = list(re.finditer(anchor, text, re.IGNORECASE))
        # строки информационной карты (таблицы) надёжнее общих фраз
        matches.sort(key=lambda m: 0 if text.rfind("\n", 0, m.start()) + 1 < len(text)
                     and text[text.rfind("\n", 0, m.start()) + 1:m.start()].lstrip().startswith("|") else 1)
        for m in matches:
            window = text[m.end(): m.end() + 300]
            line = window.split("\n", 1)[0]
            near = line[:45]  # дата должна стоять сразу после подписи, а не в следующем поле
            # значение — в пределах предложения (номер пункта «5.2.» и «г.» предложение не обрывают)
            sentence = re.split(r"\n|(?<=[а-яёa-z]{2})\.\s+(?=[А-ЯЁ])", window, maxsplit=1)[0]
            if re.search(_NEG, text[m.start(): m.end()] + sentence[:120], re.IGNORECASE):
                if negated is None and key in ("bid_security", "contract_security", "warranty_security", "advance"):
                    negated = Finding(key, label, "не требуется", _context(text, m.start(), m.end() + 120))
                continue
            for value_re in value_res:
                if value_re == _REST:
                    value = _clean_rest(window)
                    ok = _VALID.get(key, lambda v: True)
                    if key == "subject":
                        value = re.sub(r"^(?:на\s+)?поставку\b", "Поставка", value)
                    if len(value) >= 4 and not re.fullmatch(r"[\d\s.,]+", value) and ok(value):
                        return Finding(key, label, value, _context(text, m.start(), m.end() + len(value)))
                    continue
                v = re.search(value_re, near if value_re is _DATE else sentence, re.IGNORECASE)
                if not v and value_re is _DATE and _word_date(near):
                    return Finding(key, label, _word_date(near), _context(text, m.start(), m.end() + 60))
                if not v:
                    if value_re is _DATE and blank is None:
                        e = re.search(r"«\s*_*\s*»\s*([а-яё]+)\s+(\d{4})(?:[^\d\n|]{0,25}(\d{1,2}[:.]\d{2}))?", near, re.I)
                        if e:
                            blank = Finding(key, label, f"дата не заполнена («__» {e.group(1)} {e.group(2)}"
                                            + (f", {e.group(3)}" if e.group(3) else "") + ") — сверить на площадке",
                                            _context(text, m.start(), m.end() + e.end()))
                    continue
                tail = sentence[v.end(): v.end() + 20]
                if value_re is _DAYS:
                    kind = v.group(2) or ""
                    value = f"{v.group(1)} {'раб.' if kind.startswith('раб') else 'кал.' if kind else ''} дн.".replace("  ", " ")
                elif value_re is _PCT:
                    value = v.group(1).replace(",", ".") + "%"
                elif value_re is _MONEY:
                    num = float(re.sub(r"[\s ]", "", v.group(1)).replace(",", "."))
                    kop = re.match(r"\w*\.?\s*(\d{2})\s*коп", tail)
                    if kop and num == int(num):
                        num += int(kop.group(1)) / 100
                    value = f"{num:,.2f}".replace(",", " ").replace(".00", "").replace(".", ",") + " ₽"
                elif value_re is _DATE:
                    value = v.group(1) + (f" {_hhmm(v.group(2))}" if v.group(2) else "")
                else:
                    value = " ".join(g for g in v.groups() if g) if v.groups() else v.group(0)
                return Finding(key, label, value, _context(text, m.start(), m.end() + v.end()))
    return negated or blank


def _num(value: str) -> float | None:
    m = re.search(r"\d+(?:\.\d+)?", value.replace(" ", ""))
    return float(m.group(0)) if m else None


def _sentences(text: str):
    """Предложения с номером пункта строки (п. 5.13), если он есть."""
    for line in text.splitlines():
        cl = re.match(r"\s*\|?\s*(\d{1,2}(?:\.\d{1,3}){1,3})\.?\s", line)
        clause = cl.group(1) if cl else ""
        for s in re.split(r"(?<=[а-яёa-z)»]{2}[.;])\s+(?=[А-ЯЁ\d])", line):
            s = s.strip(" |")
            if s:
                yield clause, s


_NOT_SUPPLIER_PENALTY = re.compile(
    r"гарант|недоимк|задолженност|по\s+налогам|(?:от|с)\s+(?:покупател|заказчик)\w*|"
    r"(?:покупател|заказчик)\w*\s+(?:уплачивает|выплачивает|несет|несёт|обязан\w*\s+уплатить)", re.I)


def find_penalties(text: str, limit: int = 10) -> list[Finding]:
    """Санкции к поставщику (пени/штрафы); условия гарантий и санкции заказчика отброшены."""
    out: list[Finding] = []
    seen: set[str] = set()
    for clause, s in _sentences(text):
        if not re.search(r"(?:пен[ияейю]|штраф|неустойк)", s, re.IGNORECASE):
            continue
        if _NOT_SUPPLIER_PENALTY.search(s):
            continue
        v = (re.search(r"1/\d{3}\s*(?:\([^)]*\)\s*)?[^.]{0,60}?ключев\w*\s+ставк\w*", s, re.I)
             or re.search(_PCT, s, re.IGNORECASE) or re.search(_MONEY, s, re.IGNORECASE))
        if not v:
            continue
        if "ключев" in v.group(0).lower():
            v = re.match(r"(1/\d{3})", v.group(0)) and type("V", (), {"group": lambda self, i=0, x=v.group(0)[:5]: x + " ключевой ставки ЦБ"})()
        val = re.sub(r"\s*\([^)]*\)\s*", " ", v.group(0)).strip()
        per = re.search(r"за\s+каждый\s+(день|час|календарный\s+день|рабочий\s+день|случай)", s, re.IGNORECASE)
        value = val + (f" за каждый {per.group(1)}" if per else "")
        if (value, clause) in seen:
            continue
        seen.add((value, clause))
        out.append(Finding("penalty", "Санкция", value + (f" (п. {clause})" if clause else ""),
                           " ".join(s.split())[:300]))
        if len(out) >= limit:
            break
    return out


def find_criteria(text: str) -> list[dict]:
    """Критерии оценки с весами: ищем в окрестности слов «критерии оценки», выбираем набор с суммой ≈100."""
    explicit: dict[str, float] = {}
    for m in re.finditer(r"([А-ЯЁ][^()\n]{3,100}?)\s*\(\s*значимост\w*\s+критери\w*[^)%]{0,40}?(\d{1,3})\s*%\s*\)", text):
        for name, pat in CRITERIA:
            if re.search(pat, m.group(1), re.I) and name not in explicit:
                explicit[name] = float(m.group(2))
                break
    if len(explicit) >= 2 and abs(sum(explicit.values()) - 100) < 0.5:
        return [{"name": k, "weight": v} for k, v in explicit.items()]
    best: dict[str, float] = {}
    for m in re.finditer(r"критери\w*\s+оценки|значимост\w*\s+критери", text, re.IGNORECASE):
        block = text[m.start(): m.start() + 3000]
        found: dict[str, float] = {}
        for name, pat in CRITERIA:
            c = re.search(pat + r"[^\d\n]{0,120}?(\d{1,3})(?![\d.,])\s*(?:%|процент\w*)?", block, re.IGNORECASE)
            if c and 0 < float(c.group(1)) <= 100:
                found[name] = float(c.group(1))
        total = sum(found.values())
        if total <= 100.5 and (abs(total - 100) < abs(sum(best.values()) - 100)):
            best = found
            if abs(total - 100) < 0.5:
                break
    if len(best) < 2:
        return []
    return [{"name": k, "weight": v} for k, v in best.items()]


def find_items(text: str, limit: int = 200) -> list[str]:
    """Строки таблиц со спецификацией (ед. измерения + количество), без дублей по названию."""
    rows: list[str] = []
    names: set[str] = set()
    for line in text.splitlines():
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) < 3 or max(len(c) for c in cells) > 600:
            continue
        if not (re.search(r"\|\s*" + _UNIT + r"\s*\|", line, re.IGNORECASE)
                or re.search(r"\d\s*" + _UNIT + r"(?:\s|\||$)", line, re.IGNORECASE)):
            continue
        name = next((c for c in cells if re.search(r"[А-Яа-яЁё]{3,}", c)), "")
        if not name or re.match(r"(?:основные\s+параметры|наименование|итого|всего)", name, re.I):
            continue
        key = re.sub(r"\([^)]*\)", "", name).lower()
        key = re.sub(r"[^а-яёa-z ]", "", key).split()
        key = " ".join(w[:4] for w in key[:2])
        if key in names:
            continue
        names.add(key)
        rows.append(" | ".join(c[:80] for c in cells if c))
        if len(rows) >= limit:
            break
    return rows


def find_requirements(text: str, limit: int = 8) -> list[str]:
    out: list[str] = []
    for _, s in _sentences(text):
        if re.search(r"участник\w*\s+(?:закупки\s+)?(?:должен|должны|обязан)|требовани\w*\s+к\s+участник", s, re.IGNORECASE):
            s = " ".join(s.split())
            if 25 < len(s) and s[:300] not in out:
                out.append(s[:300])
        if len(out) >= limit:
            break
    return out


def assess_risks(report: AnalysisReport, text: str, today=None) -> list[Risk]:
    from datetime import date, datetime
    today = today or date.today()
    risks: list[Risk] = []
    low = text.lower()

    def val(key: str) -> float | None:
        f = report.get(key)
        return _num(f.value) if f and f.value.endswith("%") else None

    dl = report.get("bid_deadline")
    if dl and dl.value.startswith("дата не заполнена"):
        risks.append(Risk("средний", "Дата окончания подачи в документах не заполнена — смотрите карточку на площадке/ЕИС"))
    elif dl:
        try:
            d = datetime.strptime(dl.value[:10], "%d.%m.%Y").date()
            left = (d - today).days
            if left < 0:
                risks.append(Risk("высокий", f"Срок подачи заявок истёк ({dl.value})"))
            elif left <= 3:
                risks.append(Risk("высокий", f"До окончания подачи заявок {left} дн. ({dl.value})"))
            elif left <= 7:
                risks.append(Risk("средний", f"До окончания подачи заявок {left} дн. ({dl.value})"))
        except ValueError:
            pass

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
        if report.keywords.get("МСП") and ("раб" in pay.value and days > 7 or "кал" in pay.value and days > 15):
            risks.append(Risk("инфо", f"Для МСП по 223-ФЗ оплата обычно не позднее 7 раб. дней, здесь {pay.value} — проверьте"))

    adv = report.get("advance")
    if adv is None or adv.value == "не требуется":
        risks.append(Risk("инфо", "Аванс не найден — закладывайте финансирование поставки за свой счёт"))

    dt = report.get("delivery_term")
    if dt and (_num(dt.value) or 99) <= 5:
        risks.append(Risk("высокий", f"Очень короткий срок поставки/выполнения: {dt.value}"))

    for p in report.penalties:
        n = _num(p.value.split("%")[0]) if "%" in p.value else None
        if "час" in p.value:
            risks.append(Risk("высокий", f"Почасовая санкция: {p.value}"))
        elif n is not None and "день" in p.value and n >= 1:
            risks.append(Risk("высокий", f"Очень высокая пеня: {p.value}"))
        elif n is not None and n >= 10:
            risks.append(Risk("средний", f"Высокий штраф: {p.value}"))

    if re.search(r"(?:минимальн\w*\s+(?:объ[её]м|выборк|партии)[^.]{0,80}не\s+(?:гарантир|обязан))|"
                 r"(?:не\s+обязан\w*\s+(?:выбрать|заказать|приобрести)[^.]{0,40}(?:весь|полн|максимальн))|"
                 r"не\s+гарантирует[^.]{0,80}(?:выборк|объ[её]м)|отсутствует\s+обязанност\w*\s+выбор", low):
        risks.append(Risk("высокий", "Объём не гарантирован: заказчик не обязан выбрать весь объём"))
    elif re.search(r"по\s+заявк\w+\s+заказчик|в\s+пределах\s+(?:цены|суммы)\s+договора|до\s+исчерпани", low):
        risks.append(Risk("средний", "Поставка по заявкам в пределах суммы — фактический объём может быть меньше плана"))

    if re.search(r"(?:снижени\w*|пересмотр\w*)\s+цен[^.]{0,120}рыночн|рыночн\w*\s+цен[^.]{0,120}(?:снижени|пересмотр)|"
                 r"запрос\w*\s+цен\w*[^.]{0,80}рыночн|гибкост\w*\s+ценообразовани", low):
        risks.append(Risk("средний", "Заказчик может пересматривать цены по рынку в ходе договора"))
    up = re.search(r"увеличени\w*[^.]{0,120}не\s+более\s+чем\s+на\s*(\d{1,2})\s*(?:\([^)]*\)\s*)?%", low)
    if up:
        risks.append(Risk("инфо", f"Заказчик может увеличить объём/цену договора до {up.group(1)}% — держите запас товара"))
    if re.search(r"удерж\w*[^.]{0,80}(?:неустойк|штраф|пен)", low):
        risks.append(Risk("инфо", "Санкции могут удерживаться из оплаты"))
    if report.keywords.get("несколько победителей") or re.search(r"распределени\w*[^.]{0,60}(?:объ[её]м|между\s+победител)", low):
        risks.append(Risk("инфо", "Несколько победителей / распределение объёма — выручка меньше НМЦ"))
    if report.keywords.get("эквивалент не допускается"):
        risks.append(Risk("высокий", "Товарный знак без эквивалента — возможна закупка «под поставщика»"))
    elif report.keywords.get("товарный знак") and not report.keywords.get("или эквивалент"):
        risks.append(Risk("инфо", "Упоминается товарный знак, но «или эквивалент» не найден — проверьте, не требование ли это к маркировке"))
    if report.keywords.get("односторонний отказ"):
        risks.append(Risk("инфо", "Предусмотрен односторонний отказ заказчика — проверьте основания"))
    if "без возможности" in low and "субподряд" in low:
        risks.append(Risk("средний", "Ограничение на привлечение субподрядчиков/соисполнителей"))
    if re.search(r"пропуск\w*[^.]{0,60}за\s+сч[её]т\s+(?:поставщик|исполнител)", low):
        risks.append(Risk("инфо", "Пропуска / въезд за счёт поставщика — заложите в цену"))
    if report.keywords.get("ISO 22000 / ХАССП"):
        risks.append(Risk("инфо", "Требуется или оценивается ISO 22000 / ХАССП"))
    return risks


def analyze_text(text: str, today=None) -> AnalysisReport:
    report = AnalysisReport()
    for key, label, anchor, value_res in RULES:
        f = _find_rule(text, key, label, anchor, value_res)
        if f:
            report.findings.append(f)
    head = text[:20000]
    for name, pat in PROCEDURES:
        m = re.search(pat, head, re.IGNORECASE) or re.search(pat, text, re.IGNORECASE)
        if m:
            report.findings.insert(0, Finding("procedure", "Способ закупки", name, _context(text, m.start(), m.end())))
            break
    m = re.search(PLATFORMS, text)
    if m:
        report.findings.insert(1, Finding("platform", "Площадка", m.group(1), _context(text, m.start(), m.end())))
    else:
        d = re.search(r"(?:https?://)?(?:www\.)?(" + "|".join(map(re.escape, PLATFORM_DOMAINS)) + r")", text, re.I)
        if d:
            report.findings.insert(1, Finding("platform", "Площадка", PLATFORM_DOMAINS[d.group(1).lower()],
                                              _context(text, d.start(), d.end())))
    for name, pattern in KEYWORDS.items():
        n = len(re.findall(pattern, text, re.IGNORECASE))
        if n:
            report.keywords[name] = n
    report.penalties = find_penalties(text)
    report.criteria = find_criteria(text)
    report.items = find_items(text)
    report.requirements = find_requirements(text)
    report.risks = assess_risks(report, text, today)
    return report


def read_files(paths: list[str | Path]) -> tuple[str, list[dict]]:
    """Текст всех файлов (архивы раскрываются) и сводка по каждому файлу."""
    import tempfile
    parts: list[str] = []
    files: list[dict] = []
    with tempfile.TemporaryDirectory() as tmp:
        for p in expand_files(paths, Path(tmp)):
            if re.search(r"паспорт|^(?:\d+_)?\d{4}-\d{2}-\d{2}\s+—\s", p.name, re.I):
                files.append({"name": p.name, "chars": 0, "error": "пропущен — похоже на готовый паспорт/сводку"})
                continue
            try:
                t = extract_text(p)
                files.append({"name": p.name, "chars": len(t),
                              "error": "" if t.strip() else "текст не извлечён (скан?)"})
                if t.strip():
                    parts.append(f"===== {p.name} =====\n{t}")
            except Exception as exc:  # один плохой файл не должен ломать весь анализ
                files.append({"name": p.name, "chars": 0, "error": str(exc)})
    return "\n\n".join(parts), files


def analyze_files(paths: list[str | Path], today=None) -> AnalysisReport:
    text, files = read_files(paths)
    report = analyze_text(text, today)
    report.files = files
    return report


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
