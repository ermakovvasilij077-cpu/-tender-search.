from datetime import date
from pathlib import Path

from tender_search.search import SearchQuery, filter_tenders, parse_price, parse_results

FIX = Path(__file__).parent / "fixtures"


def test_parse_price():
    assert parse_price("1\xa0234\xa0567,89 ₽") == 1234567.89
    assert parse_price("450 000,00 ₽") == 450000.0
    assert parse_price("1.234.567.89") == 1234567.89
    assert parse_price("") is None


def test_query_params():
    q = SearchQuery(text="бумага", price_from=100000, price_to=2_000_000.4,
                    published_from=date(2026, 11, 1), region_ids=["5277335"])
    p = q.to_params(page=2)
    assert p["fz223"] == "on" and "fz44" not in p
    assert p["priceFromGeneral"] == "100000" and p["priceToGeneral"] == "2000000"
    assert p["publishDateFrom"] == "01.11.2026"
    assert p["pageNumber"] == "2" and p["recordsPerPage"] == "_50"
    assert p["af"] == "on" and p["customerPlace"] == "5277335"


def test_parse_results():
    items = parse_results((FIX / "results_223.html").read_text(encoding="utf-8"))
    assert len(items) == 2
    t = items[0]
    assert t.number == "32615001234"
    assert t.url.startswith("https://zakupki.gov.ru/epz/order/notice/notice223/")
    assert t.title == "Поставка бумаги офисной формата А4"
    assert t.customer == "АО «ЭНЕРГОСБЫТ»"
    assert t.price == 1234567.89
    assert t.status == "Подача заявок"
    assert "Запрос котировок" in t.procedure
    assert (t.published, t.updated, t.deadline) == ("01.11.2026", "02.11.2026", "12.11.2026")
    assert items[1].deadline == "" and items[1].price == 450000.0


def test_filter():
    items = parse_results((FIX / "results_223.html").read_text(encoding="utf-8"))
    assert [t.number for t in filter_tenders(items, include=["бумаг"])] == ["32615001234"]
    assert [t.number for t in filter_tenders(items, exclude=["бумаг"])] == ["32615005678"]


def test_parse_card_2026_layout_deadline():
    # «Окончание подачи заявок» лежит прямо в .data-block, а не в .col-6
    html = (FIX / "eis_card_2026.html").read_text(encoding="utf-8")
    (t,) = parse_results(html)
    assert t.number == "32616552373"
    assert t.price == 2327419.82
    assert t.status == "Подача заявок"
    assert t.published == "06.11.2026"
    assert t.updated == "06.11.2026"
    assert t.deadline == "16.11.2026"


def test_ca_bundle_includes_mincifry_certs():
    from tender_search import tls
    text = open(tls.ca_bundle(), encoding="ascii").read()
    root = (tls.CERTS_DIR / "russian_trusted_root_ca.pem").read_text(encoding="ascii").strip()
    assert root in text


def test_region_preset_moscow_and_oblast():
    from tender_search.search import region_preset
    ids, codes = region_preset("msk_mo")
    p = SearchQuery(text="сахар", region_ids=ids, region_codes=codes).to_params()
    assert p["customerPlace"] == "77000000000,50000000000"
    assert p["customerPlaceCodes"] == "77000000000,50000000000"
    assert region_preset("") == ([], [])
