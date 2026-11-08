"""Командная строка: python -m tender_search {search,analyze,profit} ..."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from dataclasses import fields
from datetime import date

from . import analyze, profit, search


def _date(s: str) -> date:
    d, m, y = s.split(".")
    return date(int(y), int(m), int(d))


def cmd_search(a: argparse.Namespace) -> int:
    if a.html:
        with open(a.html, encoding="utf-8") as fh:
            tenders = search.parse_results(fh.read())
    else:
        ids, codes = search.region_preset(a.area) if a.area else ([], [])
        q = search.SearchQuery(
            region_codes=codes,
            text=a.query, price_from=a.price_from, price_to=a.price_to,
            published_from=a.date_from, published_to=a.date_to,
            only_active=not a.all_stages, region_ids=(a.region or []) + ids, per_page=a.per_page,
        )
        tenders = list(search.search(q, max_pages=a.pages, delay=a.delay))
    tenders = search.filter_tenders(tenders, a.include or [], a.exclude or [])

    if a.format == "json":
        json.dump([t.to_dict() for t in tenders], sys.stdout, ensure_ascii=False, indent=2)
        print()
    elif a.format == "csv":
        cols = [f.name for f in fields(search.Tender)]
        w = csv.DictWriter(sys.stdout, fieldnames=cols, delimiter=";")
        w.writeheader()
        for t in tenders:
            w.writerow(t.to_dict())
    else:
        for t in tenders:
            price = f"{t.price:,.2f}".replace(",", " ").replace(".", ",") + " ₽" if t.price is not None else "—"
            print(f"№{t.number} | {price} | до {t.deadline or '—'}\n  {t.title}\n  {t.customer}\n  {t.url}\n")
        print(f"Найдено: {len(tenders)}", file=sys.stderr)
    return 0


def cmd_analyze(a: argparse.Namespace) -> int:
    report = analyze.analyze_files(a.files)
    if a.json:
        json.dump(report.to_dict(), sys.stdout, ensure_ascii=False, indent=2)
        print()
    else:
        print(analyze.format_report(report))
    return 0


def cmd_profit(a: argparse.Namespace) -> int:
    kwargs = {f.name: getattr(a, f.name) for f in fields(profit.ProfitInput) if getattr(a, f.name, None) is not None}
    kwargs["security_by_guarantee"] = not a.cash_security
    res = profit.calculate(profit.ProfitInput(**kwargs))
    if a.json:
        json.dump(res.to_dict(), sys.stdout, ensure_ascii=False, indent=2)
        print()
    else:
        print(profit.format_result(res))
    return 0


def cmd_web(a: argparse.Namespace) -> int:
    from . import webapp
    webapp.serve(a.port, open_browser=not a.no_browser)
    return 0


def cmd_app(a: argparse.Namespace) -> int:
    from . import webapp
    webapp.run_app()
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="tender_search", description="Закупки по 223-ФЗ: поиск, анализ, рентабельность")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("search", help="поиск закупок в ЕИС по 223-ФЗ")
    s.add_argument("query", nargs="?", default="", help="поисковая фраза")
    s.add_argument("--price-from", type=float)
    s.add_argument("--price-to", type=float)
    s.add_argument("--date-from", type=_date, help="ДД.ММ.ГГГГ")
    s.add_argument("--date-to", type=_date, help="ДД.ММ.ГГГГ")
    s.add_argument("--region", action="append", help="код региона ЕИС (можно несколько)")
    s.add_argument("--area", choices=sorted(search.REGIONS), help="готовый регион: msk_mo — Москва и область, msk, mo")
    s.add_argument("--all-stages", action="store_true", help="не только «Подача заявок»")
    s.add_argument("--pages", type=int, default=1)
    s.add_argument("--per-page", type=int, default=50, choices=[10, 20, 50, 100])
    s.add_argument("--delay", type=float, default=1.5, help="пауза между страницами, сек")
    s.add_argument("--include", action="append", help="слово, обязательное в названии")
    s.add_argument("--exclude", action="append", help="слово-исключение")
    s.add_argument("--html", help="разобрать сохранённую страницу выдачи вместо запроса")
    s.add_argument("--format", choices=["text", "json", "csv"], default="text")
    s.set_defaults(func=cmd_search)

    an = sub.add_parser("analyze", help="анализ документации (.docx, .pdf, .txt, .html)")
    an.add_argument("files", nargs="+")
    an.add_argument("--json", action="store_true")
    an.set_defaults(func=cmd_analyze)

    pr = sub.add_parser("profit", help="расчёт рентабельности поставки")
    pr.add_argument("--nmc", type=float, required=True, help="НМЦ, ₽")
    pr.add_argument("--discount", dest="discount_pct", type=float, help="снижение на торгах, %%")
    pr.add_argument("--cost", dest="purchase_cost", type=float, help="закупка товара, ₽")
    pr.add_argument("--logistics", type=float)
    pr.add_argument("--other", dest="other_costs", type=float)
    pr.add_argument("--vat", dest="vat_rate", type=float, help="ставка НДС, %% (0 — без НДС)")
    pr.add_argument("--tax", dest="tax_mode", choices=["osno", "usn6", "usn15"])
    pr.add_argument("--profit-tax", dest="profit_tax_pct", type=float)
    pr.add_argument("--platform-fee", type=float)
    pr.add_argument("--bid-security", dest="bid_security_pct", type=float, help="%% от НМЦ")
    pr.add_argument("--contract-security", dest="contract_security_pct", type=float, help="%% от цены")
    pr.add_argument("--cash-security", action="store_true", help="обеспечение деньгами, а не БГ")
    pr.add_argument("--guarantee-rate", dest="guarantee_rate_pct", type=float, help="стоимость БГ, %% годовых")
    pr.add_argument("--advance", dest="advance_pct", type=float, help="аванс, %%")
    pr.add_argument("--days", dest="contract_days", type=int, help="дней от договора до оплаты")
    pr.add_argument("--bid-days", type=int)
    pr.add_argument("--money-rate", dest="cost_of_money_pct", type=float, help="стоимость денег, %% годовых")
    pr.add_argument("--json", action="store_true")
    pr.set_defaults(func=cmd_profit)

    w = sub.add_parser("web", help="интерфейс в браузере")
    w.add_argument("--port", type=int, default=8765)
    w.add_argument("--no-browser", action="store_true")
    w.set_defaults(func=cmd_web)

    ap = sub.add_parser("app", help="интерфейс в отдельном окне (нужен pywebview)")
    ap.set_defaults(func=cmd_app)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:  # понятное сообщение вместо трейсбека
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
