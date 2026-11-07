# tender-search

Набор инструментов на Python для работы с закупками по **223-ФЗ**:

1. **Поиск закупок** в ЕИС (zakupki.gov.ru): по ключевым словам, цене, датам, региону; вывод в текст, JSON или CSV.
2. **Анализ тендерной документации** (.docx, .pdf, .txt, .html): находит обеспечение заявки и договора, аванс, сроки оплаты и поставки, неустойки, гарантийный срок, требования к участникам и отмечает риски.
3. **Расчёт рентабельности поставки**: НДС, налог (ОСНО / УСН 6% / УСН 15%), банковская гарантия, стоимость денег в отсрочке и в обеспечении, аванс, плата площадке и предельное снижение цены, при котором прибыль ещё не уходит в ноль.

## Установка

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
```

## Использование

### Поиск

```bash
python -m tender_search search "бумага офисная" --price-from 100000 --price-to 3000000 \
    --date-from 01.11.2026 --pages 3 --exclude ремонт --format csv > tenders.csv
```

* По умолчанию показываются только закупки на этапе «Подача заявок» (`--all-stages`, чтобы показать все).
* Между страницами делается пауза (`--delay`, по умолчанию 1,5 с), чтобы не перегружать ЕИС.
* ЕИС иногда отклоняет автоматические запросы или запросы из-за рубежа. В этом случае сохраните страницу выдачи в браузере и разберите её так: `--html saved_page.html`.

### Анализ документации

```bash
python -m tender_search analyze izveshchenie.docx proekt_dogovora.pdf
python -m tender_search analyze docs/*.docx --json > report.json
```

Для PDF нужен `pypdf`. Старый формат `.doc` нужно сначала пересохранить в `.docx`. Сканы (PDF без текстового слоя) не распознаются — нужен OCR.

### Рентабельность

```bash
python -m tender_search profit --nmc 1200000 --discount 8 --cost 850000 --logistics 30000 \
    --contract-security 10 --days 75
```

```
Цена договора:              1 104 000,00 ₽
Выручка без НДС:            920 000,00 ₽
...
Чистая прибыль:             115 078,63 ₽  (выгодно)
Снижение до нуля прибыли:   23,36% от НМЦ
```

Все параметры: `python -m tender_search profit --help`. Суммы `--nmc`, `--cost`, `--logistics` указываются с НДС, если `--vat` больше 0. При `--vat 0` (продавец на УСН без НДС) — как есть.

## Как использовать из своего кода

```python
from tender_search.search import SearchQuery, search
from tender_search.analyze import analyze_files, format_report
from tender_search.profit import ProfitInput, calculate

for t in search(SearchQuery(text="картриджи", price_to=500_000), max_pages=2):
    print(t.number, t.price, t.title)

print(format_report(analyze_files(["dokumentaciya.docx"])))
print(calculate(ProfitInput(nmc=500_000, discount_pct=5, purchase_cost=380_000)))
```

## Ограничения

* Разбор выдачи ЕИС привязан к текущей HTML-вёрстке сайта. Если вёрстка поменяется, нужно поправить селекторы в `tender_search/search.py` (`parse_results`).
* Анализ документации — это эвристики на регулярных выражениях. Он ускоряет первичный отбор, но не заменяет чтение документации.
* Расчёт рентабельности упрощённый: налоги считаются по одной сделке, без учёта остальной деятельности компании.

## Тесты

```bash
pip install pytest && python -m pytest
```
