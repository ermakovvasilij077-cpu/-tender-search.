import zipfile
from pathlib import Path

from tender_search.analyze import analyze_files, analyze_text, extract_text

FIX = Path(__file__).parent / "fixtures"


def _report():
    return analyze_text((FIX / "doc_sample.txt").read_text(encoding="utf-8"))


def test_findings():
    r = _report()
    assert r.get("bid_security").value == "2%"
    assert r.get("contract_security").value == "30%"
    assert r.get("payment_term").value == "60 кал. дн."
    assert r.get("delivery_term").value == "3 раб. дн."
    assert r.penalties[0].value == "0,1 % за каждый день"
    assert r.get("warranty").value.startswith("12")
    assert r.get("advance").value == "не требуется"


def test_risks_and_keywords():
    r = _report()
    msgs = " | ".join(x.message for x in r.risks)
    assert "30%" in msgs
    assert "отсрочка оплаты" in msgs.lower()
    assert "короткий срок" in msgs
    assert "без эквивалента" in msgs
    assert "Аванс не найден" in msgs
    assert r.keywords["МСП"] >= 1
    assert r.keywords["банковская гарантия"] == 1


def test_docx_extraction(tmp_path):
    xml = ('<?xml version="1.0" encoding="UTF-8"?>'
           '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
           '<w:p><w:r><w:t>Обеспечение заявки </w:t></w:r><w:r><w:t>5 %</w:t></w:r></w:p>'
           '<w:p><w:r><w:t>Аванс 30 % от цены договора</w:t></w:r></w:p>'
           '</w:body></w:document>')
    path = tmp_path / "doc.docx"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("word/document.xml", xml)
    assert "Обеспечение заявки 5 %" in extract_text(path)
    r = analyze_files([path])
    assert r.get("bid_security").value == "5%"
    assert r.get("advance").value == "30%"


def test_cp1251_text(tmp_path):
    path = tmp_path / "doc.txt"
    path.write_bytes("Обеспечение исполнения договора 10 %".encode("cp1251"))
    assert analyze_files([path]).get("contract_security").value == "10%"


def test_fruits_tender_like_passport():
    from datetime import date
    r = analyze_text((FIX / "doc_fruits.txt").read_text(encoding="utf-8"), today=date(2026, 11, 8))
    v = {f.key: f.value for f in r.findings}
    assert v["procedure"] == "конкурс" and v["platform"] == "Росэлторг"
    assert v["nmc"] == "19 891 000 ₽"
    assert v["bid_deadline"] == "23.11.2026 12:00"
    assert v["bid_security"] == "не требуется"
    assert v["delivery_place"].startswith("Московская обл")
    assert v["shelf_life"] == "50%"
    assert [p.value for p in r.penalties] == ["10 % за каждый день (п. 5.2)", "10 % за каждый час (п. 5.3)"]
    assert {c["name"]: c["weight"] for c in r.criteria}["Цена"] == 30
    assert len(r.items) == 2
    msgs = " | ".join(x.message for x in r.risks)
    assert "Объём не гарантирован" in msgs and "Почасовая" in msgs and "рынку" in msgs
    assert "без эквивалента" not in msgs  # товарный знак тут — про маркировку


def test_xlsx_and_zip(tmp_path):
    from tender_search.analyze import read_files
    sheet = ('<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
             '<row><c t="s"><v>0</v></c><c t="s"><v>1</v></c><c><v>6000</v></c></row></sheetData></worksheet>')
    sst = ('<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
           '<si><t>Ананас свежий</t></si><si><t>кг</t></si></sst>')
    x = tmp_path / "НМЦ.xlsx"
    with zipfile.ZipFile(x, "w") as zf:
        zf.writestr("xl/worksheets/sheet1.xml", sheet)
        zf.writestr("xl/sharedStrings.xml", sst)
    z = tmp_path / "docs.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.write(x, "НМЦ.xlsx")
        zf.writestr("readme.bin", b"\x00")
    text, files = read_files([z])
    assert "| Ананас свежий | кг | 6000 |" in text
    assert [f["name"] for f in files] == ["НМЦ.xlsx"]


def test_real_document_snippets():
    r = analyze_text((FIX / "doc_real_snippets.txt").read_text(encoding="utf-8"))
    v = {f.key: f.value for f in r.findings}
    assert v["subject"] == "Поставка продуктов питания"
    assert v["customer"].startswith("Федеральное государственное бюджетное")
    assert v["platform"] == "Росэлторг"
    assert v["bid_deadline"] == "23.11.2026 08:00"
    assert v["contract_period"].startswith("12 (двенадцать) месяцев")
    assert v["nmc"] == "45 014 758,80 ₽"
    assert v["delivery_place"].startswith("Российская Федерация, Московская область")
    assert v["payment_term"] == "7 раб. дн."
    assert v["delivery_term"] == "1 раб. дн."
    assert {c["name"]: c["weight"] for c in r.criteria} == {
        "Цена": 30, "Качество": 20, "Опыт": 20, "Деловая репутация": 10, "Финансовая устойчивость": 20}
    assert [p.value for p in r.penalties] == ["10 % (п. 5.13)", "1/300 ключевой ставки ЦБ за каждый день (п. 7.1.2)"]
    assert len(r.items) == 1
    msgs = " | ".join(x.message for x in r.risks)
    assert "Объём не гарантирован" in msgs and "рынку" in msgs


def test_explicit_criteria_and_word_dates():
    r = analyze_text((FIX / "doc_criteria_explicit.txt").read_text(encoding="utf-8"))
    assert {c["name"]: c["weight"] for c in r.criteria} == {"Цена": 40, "Квалификация": 60}
    assert r.get("contract_period").value.startswith("«31» декабря 2027")


def test_word_date():
    from tender_search.analyze import _word_date
    assert _word_date("заявок: «16» ноября 2026 г. 12:00 (МСК)") == "16.11.2026 12:00"


def test_start_vs_end_dates():
    r = analyze_text((FIX / "doc_dates.txt").read_text(encoding="utf-8"))
    assert r.get("bid_deadline").value == "23.11.2026 12:00"
    assert r.get("summary_date").value == "27.11.2026"
