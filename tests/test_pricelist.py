from pathlib import Path

from tender_search import pricelist, search

FIX = Path(__file__).parent / "fixtures"


def load():
    return pricelist.load_price(FIX / "price_sample.csv")


def test_load_price_sections_and_columns():
    items = load()
    assert len(items) == 15
    first = items[0]
    assert (first.name, first.article, first.unit, first.price) == ("Картофель", "21086", "кг", 42.48)
    assert first.section == "ОВОЩИ, ФРУКТЫ" and first.group == "Картофель свежий"
    assert items[-1].section == "БАКАЛЕЯ"


def test_keywords():
    kws = pricelist.make_keywords(load())
    words = {k.word: k for k in kws}
    assert words["картофель"].items == 2 and words["огурцы"].items == 2
    assert "куриная грудка" in words  # прилагательное + слово
    assert "сыр" in words  # ХОХЛАНД — бренд, не слово для поиска
    assert words["овощи"].broad and words["фрукты"].broad
    assert kws[0].broad  # общие слова идут первыми
    assert "яйцо" in words  # «С-0» пропускаем


def test_matching_in_title():
    kws = pricelist.make_keywords(load())
    m = lambda t: pricelist.matched_keywords(t, kws)  # noqa: E731
    assert set(m("Поставка овощей и фруктов для нужд школы")) == {"овощи", "фрукты"}
    assert "огурцы" in m("Поставка огурцов свежих") and "картофель" in m("Поставка картофеля")
    assert m("Поставка овощной продукции") == ["овощи"]
    assert "мёд" not in m("Поставка медицинских изделий")
    assert m("Оказание услуг по уборке помещений") == []


def test_search_by_price_ranks_and_dedups(monkeypatch):
    kws = [k for k in pricelist.make_keywords(load()) if k.word in ("овощи", "огурцы", "картофель")]
    t1 = search.Tender(number="1", url="u1", title="Поставка огурцов и картофеля", price=100)
    t2 = search.Tender(number="2", url="u2", title="Поставка овощей", price=500)
    t3 = search.Tender(number="3", url="u3", title="Поставка канцелярских товаров", price=50)
    by_word = {"овощи": [t2, t1, t3], "огурцы": [t1], "картофель": [t1]}
    monkeypatch.setattr(pricelist.eis, "search", lambda q, **kw: iter(by_word[q.text]))
    monkeypatch.setattr(pricelist.time, "sleep", lambda s: None)
    calls = []
    res = pricelist.search_by_price(kws, search.SearchQuery(), progress=lambda *a: calls.append(a))
    assert [m.tender.number for m in res] == ["1", "2", "3"]
    assert set(res[0].matched) == {"огурцы", "картофель", "овощи"}
    assert set(res[0].found_by) == {"овощи", "огурцы", "картофель"}
    assert res[2].matched == []
    assert len(calls) == 3
