"""Поиск закупок по 223-ФЗ в ЕИС (zakupki.gov.ru).

Модуль формирует запрос к расширенному поиску ЕИС и разбирает HTML-выдачу
в список объектов :class:`Tender`. Разбор вынесен в отдельную функцию
:func:`parse_results`, чтобы его можно было проверять на сохранённых страницах
и переиспользовать, если вы получаете HTML другим способом (браузер, прокси).
"""

from __future__ import annotations

import re
import time
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Iterable, Iterator
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup, Tag

from .tls import make_session

BASE_URL = "https://zakupki.gov.ru"
SEARCH_URL = BASE_URL + "/epz/order/extendedsearch/results.html"

DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) tender-search/0.1",
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "ru-RU,ru;q=0.9",
}


@dataclass
class SearchQuery:
    """Параметры поиска. Все поля необязательны, кроме ``text`` по смыслу."""

    text: str = ""
    price_from: float | None = None
    price_to: float | None = None
    published_from: date | None = None
    published_to: date | None = None
    only_active: bool = True  # только этап «Подача заявок»
    region_ids: list[str] = field(default_factory=list)
    region_codes: list[str] = field(default_factory=list)  # ОКАТО, идут вместе с region_ids
    per_page: int = 50  # ЕИС допускает 10, 20, 50, 100
    sort_by_date: bool = True

    def to_params(self, page: int = 1) -> dict[str, str]:
        params: dict[str, str] = {
            "searchString": self.text,
            "morphology": "on",
            "fz223": "on",
            "pageNumber": str(page),
            "recordsPerPage": f"_{self.per_page}",
            "sortDirection": "false",
            "sortBy": "PUBLISH_DATE" if self.sort_by_date else "UPDATE_DATE",
            "showLotsInfoHidden": "false",
            "currencyIdGeneral": "-1",
        }
        if self.only_active:
            params["af"] = "on"  # этап «Подача заявок»
        if self.price_from is not None:
            params["priceFromGeneral"] = _fmt_price(self.price_from)
        if self.price_to is not None:
            params["priceToGeneral"] = _fmt_price(self.price_to)
        if self.published_from:
            params["publishDateFrom"] = self.published_from.strftime("%d.%m.%Y")
        if self.published_to:
            params["publishDateTo"] = self.published_to.strftime("%d.%m.%Y")
        if self.region_ids:
            params["customerPlace"] = ",".join(self.region_ids)
        if self.region_codes:
            params["customerPlaceCodes"] = ",".join(self.region_codes)
        return params


# Регионы заказчика. В справочнике ЕИС (/epz/api/nsi/kladr) ключ региона равен его коду,
# поэтому customerPlace и customerPlaceCodes получают одно и то же значение.
REGIONS: dict[str, tuple[str, list[tuple[str, str]]]] = {
    "msk_mo": ("Москва и Московская область", [("77000000000", "77000000000"), ("50000000000", "50000000000")]),
    "msk": ("Москва", [("77000000000", "77000000000")]),
    "mo": ("Московская область", [("50000000000", "50000000000")]),
}


def region_preset(key: str) -> tuple[list[str], list[str]]:
    """(идентификаторы ЕИС, коды ОКАТО) для готового набора регионов."""
    if key not in REGIONS:
        return [], []
    pairs = REGIONS[key][1]
    return [i for i, _ in pairs], [c for _, c in pairs]


@dataclass
class Tender:
    number: str
    url: str
    title: str = ""
    customer: str = ""
    price: float | None = None
    status: str = ""
    procedure: str = ""
    published: str = ""
    updated: str = ""
    deadline: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def _fmt_price(value: float) -> str:
    # ЕИС ожидает целое число без разделителей
    return str(int(round(value)))


_NUM_RE = re.compile(r"[^\d,.\-]")


def parse_price(text: str) -> float | None:
    """'1 234 567,89 ₽' -> 1234567.89"""
    if not text:
        return None
    cleaned = _NUM_RE.sub("", text.replace("\xa0", "").replace(" ", ""))
    if not cleaned:
        return None
    cleaned = cleaned.replace(",", ".")
    # если точек несколько — все, кроме последней, разделители тысяч
    if cleaned.count(".") > 1:
        head, _, tail = cleaned.rpartition(".")
        cleaned = head.replace(".", "") + "." + tail
    try:
        return float(cleaned)
    except ValueError:
        return None


def _text(node: Tag | None) -> str:
    if node is None:
        return ""
    return " ".join(node.get_text(" ", strip=True).split())


def _date_by_label(card: Tag, *labels: str) -> str:
    # Заголовок и значение — соседи: «Размещено»/«Обновлено» лежат в .col-6,
    # а «Окончание подачи заявок» — прямо в .data-block, без обёртки.
    for title in card.select(".data-block__title"):
        if any(lbl.lower() in _text(title).lower() for lbl in labels):
            value = title.find_next_sibling(class_="data-block__value")
            if value is not None:
                return _text(value)
    return ""


def parse_results(html: str) -> list[Tender]:
    """Разбор HTML-страницы результатов расширенного поиска ЕИС."""
    soup = BeautifulSoup(html, "html.parser")
    tenders: list[Tender] = []
    for card in soup.select(".search-registry-entry-block"):
        link = card.select_one(".registry-entry__header-mid__number a")
        if link is None:
            continue
        number = re.sub(r"\D", "", _text(link)) or _text(link).lstrip("№ ").strip()
        href = link.get("href", "")
        title = ""
        for block in card.select(".registry-entry__body-block"):
            if "объект закупки" in _text(block.select_one(".registry-entry__body-title")).lower():
                title = _text(block.select_one(".registry-entry__body-value"))
                break
        tenders.append(
            Tender(
                number=number,
                url=urljoin(BASE_URL, href),
                title=title,
                customer=_text(card.select_one(".registry-entry__body-href")),
                price=parse_price(_text(card.select_one(".price-block__value"))),
                status=_text(card.select_one(".registry-entry__header-mid__title")),
                procedure=_text(card.select_one(".registry-entry__header-top__title")),
                published=_date_by_label(card, "Размещено"),
                updated=_date_by_label(card, "Обновлено"),
                deadline=_date_by_label(card, "Окончание подачи"),
            )
        )
    return tenders


def fetch_page(query: SearchQuery, page: int = 1, session: requests.Session | None = None,
               timeout: float = 30.0) -> str:
    sess = session or make_session()
    resp = sess.get(SEARCH_URL, params=query.to_params(page), headers=DEFAULT_HEADERS, timeout=timeout)
    resp.raise_for_status()
    resp.encoding = resp.encoding or "utf-8"
    return resp.text


def search(query: SearchQuery, max_pages: int = 1, delay: float = 1.5,
           session: requests.Session | None = None) -> Iterator[Tender]:
    """Перебирает страницы выдачи и отдаёт закупки по одной.

    ``delay`` — пауза между запросами, чтобы не нагружать ЕИС и не получить блокировку.
    """
    sess = session or make_session()
    seen: set[str] = set()
    for page in range(1, max_pages + 1):
        found = parse_results(fetch_page(query, page, sess))
        new = [t for t in found if t.number not in seen]
        if not new:
            break
        for t in new:
            seen.add(t.number)
            yield t
        if len(found) < query.per_page:
            break
        time.sleep(delay)


def filter_tenders(tenders: Iterable[Tender], include: Iterable[str] = (),
                   exclude: Iterable[str] = ()) -> list[Tender]:
    """Локальная фильтрация по словам в названии: все include должны встречаться, ни одного exclude."""
    inc = [w.lower() for w in include]
    exc = [w.lower() for w in exclude]
    out = []
    for t in tenders:
        hay = f"{t.title} {t.customer}".lower()
        if all(w in hay for w in inc) and not any(w in hay for w in exc):
            out.append(t)
    return out
