"""Поиск закупок по прайс-листу поставщика.

1. :func:`load_price` читает прайс (.xls, .xlsx, .csv, .txt) и достаёт позиции
   с разделами, к которым они относятся.
2. :func:`make_keywords` превращает позиции в короткие поисковые слова
   («Огурцы свежие Гладкие» → «огурцы») и считает, сколько позиций за каждым словом.
3. :func:`search_by_price` ищет закупки по выбранным словам, убирает повторы и
   сортирует: выше те, в названии которых совпало больше товаров из прайса.
"""

from __future__ import annotations

import csv
import io
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from . import search as eis


@dataclass
class PriceItem:
    name: str
    section: str = ""  # раздел верхнего уровня, например «ОВОЩИ, ФРУКТЫ»
    group: str = ""  # ближайший подраздел, например «Картофель свежий»
    article: str = ""
    unit: str = ""
    price: float | None = None


@dataclass
class Keyword:
    word: str  # что отправляем в поиск ЕИС
    items: int = 0  # сколько позиций прайса за этим словом
    section: str = ""
    examples: list[str] = field(default_factory=list)
    broad: bool = False  # общее слово раздела («овощи», «продукты питания»)

    def to_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------- чтение файла

def _read_rows(path: Path) -> list[list[str]]:
    suffix = path.suffix.lower()
    if suffix == ".xls":
        try:
            import xlrd
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError("Для .xls нужен пакет xlrd: pip install xlrd") from exc
        book = xlrd.open_workbook(str(path))
        rows: list[list[str]] = []
        for sheet in book.sheets():
            for r in range(sheet.nrows):
                rows.append([_cell(c.value) for c in sheet.row(r)])
        return rows
    if suffix in (".xlsx", ".xlsm"):
        from .analyze import read_xlsx
        return [line.strip("| ").split(" | ") for line in read_xlsx(path).splitlines()]
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp1251"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("utf-8", "replace")
    if suffix == ".csv":
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=";,\t") if text.strip() else csv.excel
        return [list(r) for r in csv.reader(io.StringIO(text), dialect)]
    return [[line] for line in text.splitlines()]


def _cell(v) -> str:
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return " ".join(str(v).split())


def _find_header(rows: list[list[str]]) -> tuple[int, dict[str, int]]:
    for i, row in enumerate(rows[:200]):
        low = [c.lower() for c in row]
        name = next((j for j, c in enumerate(low) if "наимен" in c or c in ("товар", "название", "номенклатура")), None)
        if name is None:
            continue
        cols = {"name": name}
        for j, c in enumerate(low):
            if "артикул" in c or c in ("код", "арт."):
                cols.setdefault("article", j)
            elif c.startswith("ед") and "изм" in c or c in ("ед.", "ед"):
                cols.setdefault("unit", j)
            elif "цена" in c or "стоим" in c:
                cols.setdefault("price", j)
        return i, cols
    return -1, {}


def _is_top_section(text: str) -> bool:
    letters = [ch for ch in text if ch.isalpha()]
    return len(letters) >= 4 and all(ch.isupper() for ch in letters) and not re.match(r"^\d", text)


_SECTION_NUM = re.compile(r"^[\d.\s]+")


def load_price(path: str | Path) -> list[PriceItem]:
    """Позиции прайса. Строка с одной заполненной ячейкой считается заголовком раздела."""
    path = Path(path)
    rows = _read_rows(path)
    start, cols = _find_header(rows)
    items: list[PriceItem] = []
    section = group = ""
    for row in rows[start + 1:]:
        filled = [c for c in row if c.strip()]
        if not filled:
            continue
        if cols:
            name = row[cols["name"]].strip() if cols["name"] < len(row) else ""
        else:
            name = max(filled, key=len)
        if len(filled) == 1 or not name:
            title = _SECTION_NUM.sub("", filled[0]).strip()
            if _is_top_section(title):
                section, group = title, ""
            elif title:
                group = title
            if cols or len(filled) == 1:
                continue
        get = lambda key: row[cols[key]].strip() if key in cols and cols[key] < len(row) else ""  # noqa: E731
        items.append(PriceItem(name=name, section=section, group=group, article=get("article"),
                               unit=get("unit"), price=eis.parse_price(get("price"))))
    return items


# ---------------------------------------------------------------- слова для поиска

_ADJ_END = ("ый", "ий", "ой", "ая", "яя", "ое", "ее", "ые", "ие", "ых", "их")
_ENDINGS = sorted(("ами", "ями", "ов", "ев", "ей", "ой", "ий", "ый", "ая", "яя", "ое", "ее", "ые", "ие",
                   "ых", "их", "ом", "ем", "ам", "ям", "ах", "ях", "ы", "и", "а", "я", "о", "е", "у", "ю", "ь", "й"),
                  key=len, reverse=True)
# Слова, которые не годятся для поиска сами по себе
STOP = {
    "для", "без", "под", "с", "в", "и", "на", "из", "по", "от", "со", "ассорт", "ассортимент", "товары",
    "товар", "продукт", "прочие", "прочее", "разные", "набор", "смесь", "микс", "мини", "микро", "свежие", "свежий",
    "свежая", "свежее", "готовая", "готовые", "продукция", "продукты", "изделия", "заказ", "сорт", "категория",
    "весовой", "весовые", "фасованный", "порционный", "шт", "кг", "гр", "мл", "уп", "упак", "пачка",
}
# Общие запросы: так заказчики чаще всего называют закупки продуктов
BROAD_FOOD = ("продукты питания", "пищевые продукты")


def stem(word: str) -> str:
    """Очень простая «основа» слова: срезаем окончание, оставляя не меньше 3 букв."""
    w = word.lower().replace("ё", "е")
    for end in _ENDINGS:
        if w.endswith(end) and len(w) - len(end) >= 3:
            return w[: -len(end)]
    return w


def _words(text: str) -> list[str]:
    return re.findall(r"[а-яёА-ЯЁ]+(?:-[а-яёА-ЯЁ]+)?", text)


def _good(word: str) -> bool:
    return len(word) >= 3 and word.lower() not in STOP


def _is_adj(word: str) -> bool:
    return word.lower().endswith(_ADJ_END) and len(word) > 4


def item_keyword(item: PriceItem) -> str:
    """Поисковое слово для позиции: первое существительное, либо «прилагательное + слово»."""
    words = [w for w in _words(item.name) if not (w.isupper() and len(w) > 3)]  # КАПСОМ обычно бренд
    words = [w for w in words if _good(w)]
    if not words:
        words = [w for w in _words(item.group) if _good(w)]
    if not words:
        return ""
    first = words[0].lower()
    if _is_adj(first) and len(words) > 1:
        return f"{first} {words[1].lower()}"
    return first


# Как заказчики обычно называют закупки целиком («Поставка овощей и фруктов»).
# Общее слово добавляется в поиск, если в прайсе есть товары с такими основами.
CATEGORIES: dict[str, tuple[str, ...]] = {
    "овощи": ("овощ", "картоф", "капуст", "морков", "свекл", "лук ", "огурц", "томат", "кабачк", "баклажан", "чеснок"),
    "фрукты": ("фрукт", "яблок", "груш", "апельсин", "банан", "лимон", "мандарин", "виноград", "ананас", "киви"),
    "молочная продукция": ("молок", "кефир", "сметан", "творог", "йогурт", "ряженк", "сливки"),
    "сыры": ("сыр ",),
    "мясо": ("мясн", "говяд", "свинин", "баранин", "фарш"),
    "мясо птицы": ("курин", "куриц", "индейк", "бройлер", "цыпл", "утк", "окорочк"),
    "рыба": ("рыба", "минта", "треск", "горбуш", "семг", "форел", "судак", "хек", "скумбри"),
    "яйцо": ("яйц", "яйко"),
    "хлеб": ("хлеб", "батон", "багет", "булочк"),
    "бакалея": ("круп", "макарон", "мука", "сахар", "соль ", "рис ", "гречк", "пшен", "овсян"),
    "кондитерские изделия": ("печень", "вафл", "конфет", "шоколад", "зефир", "пряник", "мармелад"),
    "консервы": ("консерв", "тушен", "ж/б"),
    "замороженная продукция": ("с/м", "заморож", "свежеморож"),
    "напитки": ("сок ", "вода ", "напит", "нектар", "морс"),
    "одноразовая посуда": ("одноразов", "стакан", "тарелк", "вилк", "ложк", "контейнер"),
    "хозяйственные товары": ("мешки для мусора", "мусорн", "губк", "перчатк", "моющ", "чистящ"),
    "бумажная продукция": ("туалетн", "полотенц", "салфетк"),
}
FOOD = {"овощи", "фрукты", "молочная продукция", "сыры", "мясо", "мясо птицы", "рыба", "яйцо", "хлеб",
        "бакалея", "кондитерские изделия", "консервы", "замороженная продукция", "напитки"}


def _categories(items: list[PriceItem]) -> list[Keyword]:
    counts: dict[str, int] = {}
    for it in items:
        hay = f" {it.name} {it.group} ".lower().replace("ё", "е")
        for cat, roots in CATEGORIES.items():
            if any(r in hay for r in roots):
                counts[cat] = counts.get(cat, 0) + 1
    cats = [Keyword(word=c, items=n, broad=True) for c, n in counts.items() if n >= 3]
    cats.sort(key=lambda k: -k.items)
    food = sum(counts.get(c, 0) for c in FOOD)
    if food >= 10:
        cats = [Keyword(word=w, items=food, broad=True) for w in BROAD_FOOD] + cats
    return cats


def make_keywords(items: Iterable[PriceItem], broad: bool = True) -> list[Keyword]:
    """Слова для поиска: сначала общие (категории), затем товары от частых к редким."""
    items = list(items)
    by_stem: dict[str, Keyword] = {}
    for it in items:
        kw = item_keyword(it)
        if not kw:
            continue
        key = " ".join(stem(w) for w in kw.split())
        k = by_stem.get(key)
        if k is None:
            k = by_stem[key] = Keyword(word=kw, section=it.section)
        k.items += 1
        if len(k.examples) < 3 and it.name not in k.examples:
            k.examples.append(it.name)
    result = sorted(by_stem.values(), key=lambda k: (-k.items, k.word))
    if not broad:
        return result
    general = [c for c in _categories(items) if " ".join(stem(w) for w in c.word.split()) not in by_stem]
    return general + result


# ---------------------------------------------------------------- сопоставление и поиск

def _title_stems(text: str) -> set[str]:
    return {stem(w) for w in _words(text)}


def _stem_hit(part: str, stems: set[str]) -> bool:
    # короткие основы («рис», «лук», «мед») — только точное совпадение, иначе «мед» найдётся в «медицинских»
    if len(part) < 5:
        return part in stems
    return any(s.startswith(part) and len(s) - len(part) <= 2 for s in stems)


def _root_hit(roots: tuple[str, ...], title: str) -> bool:
    hay = " " + " ".join(title.lower().replace("ё", "е").split()) + " "
    return any(re.search(r"(?<![а-я])" + re.escape(r), hay) for r in roots)


def matched_keywords(title: str, keywords: Iterable[Keyword]) -> list[str]:
    """Какие слова прайса (товары и общие категории) встречаются в названии закупки."""
    stems = _title_stems(title)
    out = []
    for k in keywords:
        if all(_stem_hit(stem(w), stems) for w in k.word.split()) or (
                k.word in CATEGORIES and _root_hit(CATEGORIES[k.word], title)):
            out.append(k.word)
    return out


def default_selection(keywords: list[Keyword], top: int = 50) -> list[str]:
    """Что искать по умолчанию: все общие слова и самые частые товары."""
    broad = [k.word for k in keywords if k.broad]
    goods = [k.word for k in keywords if not k.broad][:top]
    return broad + goods


@dataclass
class PriceMatch:
    tender: eis.Tender
    found_by: list[str] = field(default_factory=list)  # по каким запросам нашлась
    matched: list[str] = field(default_factory=list)  # какие товары прайса есть в названии
    items: int = 0  # сколько позиций прайса за совпавшими словами

    def to_dict(self) -> dict:
        d = self.tender.to_dict()
        d.update(found_by=self.found_by, matched=self.matched, items=self.items)
        return d


def rank(found: dict[str, PriceMatch], keywords: list[Keyword]) -> list[PriceMatch]:
    weight = {k.word: k.items for k in keywords if not k.broad}  # общие слова не суммируем, иначе позиции задвоятся
    for m in found.values():
        m.matched = matched_keywords(m.tender.title, keywords)
        m.items = sum(weight.get(w, 0) for w in m.matched)
    return sorted(found.values(), key=lambda m: (-len(m.matched), -m.items, -(m.tender.price or 0)))


def search_by_price(keywords: list[Keyword], base: eis.SearchQuery, max_pages: int = 1, delay: float = 1.5,
                    progress: Callable[[int, int, str, int], None] | None = None,
                    exclude: Iterable[str] = ()) -> list[PriceMatch]:
    """Ищет закупки по каждому слову, объединяет и сортирует результаты."""
    session = eis.make_session()
    found: dict[str, PriceMatch] = {}
    for i, k in enumerate(keywords, 1):
        q = eis.SearchQuery(**{**asdict(base), "text": k.word})
        pages = max_pages * 2 if k.broad else max_pages  # по общим словам закупок больше
        try:
            tenders = list(eis.search(q, max_pages=pages, delay=delay, session=session))
        except Exception:
            tenders = []
        tenders = eis.filter_tenders(tenders, exclude=exclude)
        for t in tenders:
            m = found.setdefault(t.number, PriceMatch(tender=t))
            if k.word not in m.found_by:
                m.found_by.append(k.word)
        if progress:
            progress(i, len(keywords), k.word, len(tenders))
        if i < len(keywords):
            time.sleep(delay)
    return rank(found, keywords)
