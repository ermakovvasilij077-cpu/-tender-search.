"""Простой локальный веб-интерфейс: поиск, анализ документов, рентабельность.

Запуск: ``python -m tender_search web``. Сервер слушает только 127.0.0.1,
поэтому интерфейс доступен лишь с этого компьютера.
"""

from __future__ import annotations

import base64
import json
import tempfile
import threading
import urllib.request
import webbrowser
from dataclasses import fields
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import ai, analyze, pricelist, profit, search

DEFAULT_PORT = 8765
MAX_BODY = 60 * 1024 * 1024  # 60 МБ на запрос (документы приходят в base64)


def _parse_date(s: str | None) -> date | None:
    if not s:
        return None
    return date.fromisoformat(s)  # <input type="date"> отдаёт ГГГГ-ММ-ДД


def _num(v) -> float | None:
    if v in (None, ""):
        return None
    return float(str(v).replace(" ", "").replace(",", "."))


def api_search(data: dict) -> dict:
    if data.get("html"):
        tenders = search.parse_results(data["html"])
    else:
        region_ids, region_codes = search.region_preset(data.get("region") or "")
        q = search.SearchQuery(
            region_ids=region_ids,
            region_codes=region_codes,
            text=data.get("query", ""),
            price_from=_num(data.get("price_from")),
            price_to=_num(data.get("price_to")),
            published_from=_parse_date(data.get("date_from")),
            published_to=_parse_date(data.get("date_to")),
            only_active=not data.get("all_stages", False),
        )
        tenders = list(search.search(q, max_pages=int(data.get("pages") or 1)))
    words = lambda s: [w.strip() for w in (s or "").split(",") if w.strip()]  # noqa: E731
    tenders = search.filter_tenders(tenders, words(data.get("include")), words(data.get("exclude")))
    return {"tenders": [t.to_dict() for t in tenders]}


def api_analyze(data: dict) -> dict:
    files = data.get("files") or []
    if not files:
        raise ValueError("Не выбраны файлы")
    with tempfile.TemporaryDirectory() as tmp:
        paths = []
        for i, f in enumerate(files):
            name = Path(f.get("name") or f"file{i}.txt").name
            p = Path(tmp) / f"{i}_{name}"
            p.write_bytes(base64.b64decode(f["data"]))
            paths.append(p)
        text, file_info = analyze.read_files(paths)
    report = analyze.analyze_text(text)
    report.files = [dict(fi, name=fi["name"].split("_", 1)[-1]) for fi in file_info]
    result = report.to_dict()
    if data.get("ai"):
        try:
            result["ai"] = ai.passport(text)
        except Exception as exc:
            result["ai_error"] = str(exc)
    return result


def api_settings(data: dict) -> dict:
    if "anthropic_api_key" in data:
        ai.save_api_key(str(data["anthropic_api_key"] or ""))
    return {"ai_available": ai.available()}


def api_profit(data: dict) -> dict:
    kwargs = {}
    for f in fields(profit.ProfitInput):
        v = data.get(f.name)
        if v in (None, ""):
            continue
        if f.name == "tax_mode":
            kwargs[f.name] = str(v)
        elif f.name == "security_by_guarantee":
            kwargs[f.name] = bool(v)
        elif f.name in ("contract_days", "bid_days"):
            kwargs[f.name] = int(float(v))
        else:
            kwargs[f.name] = _num(v)
    if "nmc" not in kwargs:
        raise ValueError("Укажите НМЦ")
    return profit.calculate(profit.ProfitInput(**kwargs)).to_dict()


def _price_path() -> Path:
    return ai._config_path().parent / "price.json"


def _price_load_saved() -> dict:
    try:
        return json.loads(_price_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _price_store(state: dict) -> None:
    path = _price_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")


def api_price_load(data: dict) -> dict:
    """Загружает прайс: позиции → поисковые слова. Результат запоминается до следующего прайса."""
    name = Path(data.get("name") or "price.xls").name
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / name
        p.write_bytes(base64.b64decode(data["data"]))
        items = pricelist.load_price(p)
    if not items:
        raise ValueError("В файле не нашлось позиций. Нужна таблица с колонкой «Наименование».")
    keywords = pricelist.make_keywords(items)
    state = {"file": name, "items": len(items), "keywords": [k.to_dict() for k in keywords],
             "selected": pricelist.default_selection(keywords)}
    _price_store(state)
    return state


def api_price_state(data: dict) -> dict:
    """Сохранённый прайс; с полями selected/keywords — обновляет выбор слов."""
    state = _price_load_saved()
    if state and "selected" in data:
        known = {k["word"] for k in state.get("keywords", [])}
        for w in data.get("added") or []:
            w = " ".join(str(w).split()).lower()
            if w and w not in known:
                state["keywords"].append(pricelist.Keyword(word=w, items=0).to_dict() | {"custom": True})
                known.add(w)
        state["keywords"] = [k for k in state["keywords"] if k["word"] not in set(data.get("removed") or [])]
        state["selected"] = [w for w in data["selected"] if w in known]
        _price_store(state)
    return state


def api_price_rank(data: dict) -> dict:
    """Сортирует найденные закупки по числу совпавших товаров из прайса."""
    state = _price_load_saved()
    keys = {f.name for f in fields(pricelist.Keyword)}
    keywords = [pricelist.Keyword(**{k: v for k, v in kw.items() if k in keys}) for kw in state.get("keywords", [])]
    tender_keys = {f.name for f in fields(search.Tender)}
    found = {}
    for t in data.get("tenders") or []:
        m = pricelist.PriceMatch(tender=search.Tender(**{k: v for k, v in t.items() if k in tender_keys}),
                                 found_by=list(t.get("found_by") or []))
        found[m.tender.number] = m
    return {"tenders": [m.to_dict() for m in pricelist.rank(found, keywords)]}


# Яндекс Браузер сам доверяет сертификату Минцифры, поэтому ЕИС открываем в нём.
YANDEX_BUNDLE_IDS = ("ru.yandex.desktop.yandex-browser",)
YANDEX_APP_NAMES = ("Yandex", "Yandex Browser", "Яндекс Браузер")


def open_url(url: str) -> str:
    """Открывает ссылку в Яндекс Браузере, если он есть, иначе в браузере по умолчанию."""
    import subprocess
    import sys

    if not url.startswith(("https://zakupki.gov.ru/", "http://zakupki.gov.ru/")):
        raise ValueError("Открываю только ссылки на zakupki.gov.ru")
    if sys.platform == "darwin":
        for flag, names in (("-b", YANDEX_BUNDLE_IDS), ("-a", YANDEX_APP_NAMES)):
            for name in names:
                if subprocess.run(["open", flag, name, url], capture_output=True).returncode == 0:
                    return "yandex"
    elif sys.platform == "win32":
        import os
        exe = Path(os.environ.get("LOCALAPPDATA", "")) / "Yandex/YandexBrowser/Application/browser.exe"
        if exe.exists():
            subprocess.Popen([str(exe), url])
            return "yandex"
    webbrowser.open(url)
    return "default"


def api_open(data: dict) -> dict:
    return {"browser": open_url(str(data.get("url") or ""))}


ROUTES = {"/api/settings": api_settings, "/api/open": api_open, "/api/search": api_search, "/api/analyze": api_analyze, "/api/profit": api_profit,
          "/api/price_load": api_price_load, "/api/price_state": api_price_state, "/api/price_rank": api_price_rank}


class Handler(BaseHTTPRequestHandler):
    server_version = "tender-search"

    def log_message(self, fmt, *args):  # тише в консоли
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
        elif path == "/api/ping":
            self._json(200, {"app": "tender-search"})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        # защита от запросов с чужих сайтов: принимаем только со своей страницы
        origin = self.headers.get("Origin")
        host = self.headers.get("Host", "")
        if origin and origin not in (f"http://{host}",):
            self._json(403, {"error": "forbidden"})
            return
        if self.path == "/api/quit":
            self._json(200, {"ok": True})
            on_quit = getattr(self.server, "on_quit", None) or self.server.shutdown
            threading.Thread(target=on_quit, daemon=True).start()
            return
        handler = ROUTES.get(self.path)
        if handler is None:
            self._json(404, {"error": "not found"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            self._json(413, {"error": "Слишком большие файлы (лимит 60 МБ за раз)"})
            return
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
            self._json(200, handler(data))
        except Exception as exc:
            self._json(400, {"error": str(exc) or exc.__class__.__name__})


def _already_running(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=1) as r:
            return json.load(r).get("app") == "tender-search"
    except Exception:
        return False


def serve(port: int = DEFAULT_PORT, open_browser: bool = True) -> None:
    url = f"http://127.0.0.1:{port}/"
    if _already_running(port):
        if open_browser:
            webbrowser.open(url)
        print(f"Уже запущено: {url}")
        return
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"Открыто: {url}  (остановить: кнопка «Выход» на странице или Ctrl+C)")
    if open_browser:
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


def _mac_branding() -> None:
    """Имя и значок в Dock и меню, когда запущено из .app (см. macos/install_app.sh)."""
    import os
    import sys
    if sys.platform != "darwin":
        return
    try:
        from AppKit import NSApplication, NSImage
        from Foundation import NSBundle
        name = os.environ.get("TENDER_APP_NAME")
        if name:
            info = NSBundle.mainBundle().localizedInfoDictionary() or NSBundle.mainBundle().infoDictionary()
            info["CFBundleName"] = name
        icon = os.environ.get("TENDER_APP_ICON")
        if icon and os.path.exists(icon):
            NSApplication.sharedApplication().setApplicationIconImage_(
                NSImage.alloc().initWithContentsOfFile_(icon))
    except Exception:
        pass  # оформление необязательно


def run_app() -> None:
    """Запуск в собственном окне (macOS/Windows) через pywebview.

    Если pywebview не установлен — открывается обычный браузер.
    """
    try:
        import webview
    except ImportError:
        print("pywebview не установлен — открываю в браузере (pip install pywebview)")
        serve()
        return

    # ссылки target=_blank (карточки закупок в ЕИС) открываются в обычном браузере
    if hasattr(webview, "settings"):
        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)  # любой свободный порт
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    _mac_branding()
    window = webview.create_window(
        "Тендеры 223-ФЗ", f"http://127.0.0.1:{port}/?app=1",
        width=1100, height=820, min_size=(720, 560), text_select=True,
    )
    httpd.on_quit = window.destroy  # кнопка «Выход» закрывает окно
    try:
        webview.start()
    finally:
        httpd.shutdown()
        httpd.server_close()


PAGE = r"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Тендеры 223-ФЗ</title>
<style>
:root{--bg:#f6f7f9;--card:#fff;--text:#1d2128;--muted:#667085;--line:#e3e6eb;--accent:#2457d6;--hi:#c62828;--mid:#b26a00;--ok:#2e7d32}
@media (prefers-color-scheme:dark){:root{--bg:#15171b;--card:#1f2228;--text:#e7e9ee;--muted:#9aa3b2;--line:#2f333b;--accent:#6c95ff;--hi:#ff6b6b;--mid:#f0a640;--ok:#5cc46a}}
*{box-sizing:border-box}
body{margin:0;font:15px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--text)}
header{display:flex;align-items:center;gap:16px;padding:14px 20px;border-bottom:1px solid var(--line);background:var(--card);position:sticky;top:0}
header h1{font-size:17px;margin:0;flex:0 0 auto}
nav{display:flex;gap:4px;flex:1;flex-wrap:wrap}
nav button{border:0;background:none;color:var(--muted);padding:8px 12px;border-radius:8px;font:inherit;cursor:pointer}
nav button.on{background:var(--bg);color:var(--text);font-weight:600}
#quit{border:1px solid var(--line);background:none;color:var(--muted);padding:6px 12px;border-radius:8px;cursor:pointer;font:inherit}
main{max-width:1000px;margin:0 auto;padding:20px}
section{display:none}section.on{display:block}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px;margin-bottom:16px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:12px}
label{display:flex;flex-direction:column;gap:4px;font-size:13px;color:var(--muted)}
input,select,textarea{font:inherit;color:var(--text);background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:8px 10px}
label.chk{flex-direction:row;align-items:center;gap:8px}
.go{background:var(--accent);color:#fff;border:0;border-radius:8px;padding:10px 18px;font:inherit;font-weight:600;cursor:pointer;margin-top:14px}
.go:disabled{opacity:.6;cursor:wait}
.err{color:var(--hi);white-space:pre-wrap}
.muted{color:var(--muted);font-size:13px}
.t{border-top:1px solid var(--line);padding:12px 0}.t:first-child{border-top:0}
.t a{color:var(--accent);font-weight:600;text-decoration:none}
.t .price{float:right;font-weight:600}
table{width:100%;border-collapse:collapse}td{padding:7px 4px;border-bottom:1px solid var(--line)}td:last-child{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.big{font-size:22px;font-weight:700}
.r-высокий{color:var(--hi)}.r-средний{color:var(--mid)}.r-инфо{color:var(--muted)}
details{margin-top:4px}summary{cursor:pointer;color:var(--muted);font-size:13px}
.drop{border:2px dashed var(--line);border-radius:12px;padding:28px;text-align:center;color:var(--muted);cursor:pointer}
.drop.over{border-color:var(--accent);color:var(--accent)}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px;max-height:320px;overflow:auto}
.chip{display:inline-flex;flex-direction:row;align-items:center;gap:5px;border:1px solid var(--line);border-radius:16px;padding:3px 10px;font-size:13px;cursor:pointer;color:var(--text)}
.chip input{margin:0}.chip.on{border-color:var(--accent);background:color-mix(in srgb,var(--accent) 12%,transparent)}
.chip small{color:var(--muted)}
.row{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-top:10px}
.lnk{background:none;border:0;color:var(--accent);cursor:pointer;font:inherit;font-size:13px;padding:0}
.hit{color:var(--ok);font-size:13px}
.bar{height:6px;background:var(--line);border-radius:3px;overflow:hidden;margin:8px 0}.bar i{display:block;height:100%;background:var(--accent);width:0}
</style></head><body>
<header><h1>Тендеры 223-ФЗ</h1>
<nav><button data-tab="s" class="on">Поиск</button><button data-tab="k">По прайсу</button><button data-tab="a">Анализ документов</button><button data-tab="p">Рентабельность</button></nav>
<button id="quit" title="Остановить программу">Выход</button></header>
<main>

<section id="s" class="on">
 <form class="card" id="fs">
  <div class="grid">
   <label style="grid-column:1/-1">Что ищем<input name="query" placeholder="например: бумага офисная" autofocus></label>
   <label>Цена от, ₽<input name="price_from" inputmode="numeric"></label>
   <label>Цена до, ₽<input name="price_to" inputmode="numeric"></label>
   <label>Размещено с<input type="date" name="date_from"></label>
   <label>Размещено по<input type="date" name="date_to"></label>
   <label>Обязательные слова (через запятую)<input name="include"></label>
   <label>Исключить слова (через запятую)<input name="exclude"></label>
   <label>Регион заказчика<select name="region"><option value="msk_mo" selected>Москва и область</option><option value="msk">Только Москва</option><option value="mo">Только Московская область</option><option value="">Вся Россия</option></select></label>
   <label>Страниц выдачи<select name="pages"><option>1</option><option>2</option><option>3</option><option>5</option></select></label>
   <label class="chk"><input type="checkbox" name="all_stages"> Все этапы, не только «Подача заявок»</label>
  </div>
  <button class="go">Найти</button>
  <details><summary>Сайт не отвечает? Разобрать сохранённую страницу</summary>
   <p class="muted">Найдите закупки на zakupki.gov.ru в браузере, сохраните страницу (Cmd+S → «Веб-страница, только HTML») и выберите файл:</p>
   <input type="file" id="sfile" accept=".html,.htm">
  </details>
 </form>
 <div id="sr"></div>
</section>

<section id="k">
 <div class="card">
  <div class="drop" id="kdrop">Перетащите сюда свой прайс<br><span class="muted">.xls, .xlsx или .csv — программа сама достанет из него товары</span></div>
  <input type="file" id="kfile" accept=".xls,.xlsx,.csv,.txt" hidden>
  <p class="muted" id="kinfo"></p>
 </div>
 <div class="card" id="kbox" hidden>
  <h3 style="margin-top:0">По каким словам искать</h3>
  <p class="muted">Сверху общие слова, которыми заказчики называют закупки («продукты питания», «овощи»). Ниже товары из прайса, в скобках число позиций. Снимите лишнее или добавьте своё. Выбор запоминается.</p>
  <div class="row">
   <input id="kfilter" placeholder="найти слово в списке" style="flex:1;min-width:160px">
   <input id="knew" placeholder="добавить своё слово" style="flex:1;min-width:160px"><button type="button" class="lnk" id="kadd">Добавить</button>
  </div>
  <div class="row"><button type="button" class="lnk" id="kall">выбрать все</button> · <button type="button" class="lnk" id="knone">снять все</button> · <button type="button" class="lnk" id="kdef">как было сначала</button></div>
  <div class="chips" id="kchips"></div>
  <form id="fk" class="grid" style="margin-top:14px">
   <label>Регион заказчика<select name="region"><option value="msk_mo" selected>Москва и область</option><option value="msk">Только Москва</option><option value="mo">Только Московская область</option><option value="">Вся Россия</option></select></label>
   <label>Цена от, ₽<input name="price_from" inputmode="numeric"></label>
   <label>Цена до, ₽<input name="price_to" inputmode="numeric"></label>
   <label>Исключить слова (через запятую)<input name="exclude" placeholder="например: питание детей, ремонт"></label>
  </form>
  <div class="row"><button class="go" id="kgo" style="margin-top:0">Искать закупки</button><button type="button" class="lnk" id="kstop" hidden>Остановить</button><span class="muted" id="kcount"></span></div>
  <div id="kprog" hidden><div class="bar"><i></i></div><div class="muted"></div></div>
 </div>
 <div id="kr"></div>
</section>

<section id="a">
 <div class="card">
  <div class="drop" id="drop">Перетащите сюда документацию закупки<br><span class="muted">.docx, .doc, .xlsx, .xls, .pdf, .zip-архив — можно сразу все файлы</span></div>
  <input type="file" id="afile" multiple accept=".docx,.doc,.xlsx,.xls,.pdf,.zip,.rtf,.txt,.html,.htm" hidden>
  <label class="chk" style="margin-top:12px"><input type="checkbox" id="aion"> ИИ-разбор (паспорт закупки от Claude, примерно 10–50 ₽ за тендер)</label>
  <details id="aikey"><summary class="muted">Ключ Anthropic API <span id="aistate"></span></summary>
   <p class="muted">Ключ создаётся на console.anthropic.com → API Keys (нужна оплата картой). Хранится только на этом компьютере.</p>
   <input type="password" id="aikeyv" placeholder="sk-ant-..." style="width:100%;max-width:420px"> <button type="button" class="go" id="aisave" style="margin-top:6px">Сохранить ключ</button>
  </details>
 </div>
 <div id="ar"></div>
</section>

<section id="p">
 <form class="card" id="fp">
  <div class="grid">
   <label>НМЦ, ₽<input name="nmc" required inputmode="decimal"></label>
   <label>Снижение на торгах, %<input name="discount_pct" value="0" inputmode="decimal"></label>
   <label>Закупка товара, ₽<input name="purchase_cost" value="0" inputmode="decimal"></label>
   <label>Логистика, ₽<input name="logistics" value="0" inputmode="decimal"></label>
   <label>Прочие расходы, ₽<input name="other_costs" value="0" inputmode="decimal"></label>
   <label>Плата площадке, ₽<input name="platform_fee" value="0" inputmode="decimal"></label>
   <label>НДС<select name="vat_rate"><option value="20">20%</option><option value="10">10%</option><option value="5">5%</option><option value="7">7%</option><option value="0">без НДС</option></select></label>
   <label>Налог<select name="tax_mode"><option value="osno">ОСНО (на прибыль)</option><option value="usn6">УСН 6% (доходы)</option><option value="usn15">УСН 15% (доходы − расходы)</option></select></label>
   <label>Обеспечение заявки, %<input name="bid_security_pct" value="0" inputmode="decimal"></label>
   <label>Обеспечение договора, %<input name="contract_security_pct" value="0" inputmode="decimal"></label>
   <label>Обеспечение<select name="security_by_guarantee"><option value="1">банковской гарантией</option><option value="">деньгами</option></select></label>
   <label>Стоимость БГ, % годовых<input name="guarantee_rate_pct" value="3" inputmode="decimal"></label>
   <label>Аванс, %<input name="advance_pct" value="0" inputmode="decimal"></label>
   <label>Дней до оплаты<input name="contract_days" value="60" inputmode="numeric"></label>
   <label>Стоимость денег, % годовых<input name="cost_of_money_pct" value="18" inputmode="decimal"></label>
  </div>
  <button class="go">Рассчитать</button>
 </form>
 <div id="pr"></div>
</section>
</main>
<script>
const $=s=>document.querySelector(s);
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const rub=x=>x==null?'—':Number(x).toLocaleString('ru-RU',{minimumFractionDigits:2,maximumFractionDigits:2})+' ₽';
document.querySelectorAll('nav button').forEach(b=>b.onclick=()=>{
 document.querySelectorAll('nav button,section').forEach(e=>e.classList.remove('on'));
 b.classList.add('on');$('#'+b.dataset.tab).classList.add('on');});
async function api(path,body){
 const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
 const j=await r.json();if(!r.ok)throw new Error(j.error||r.status);return j;}
function formData(f){const o={};new FormData(f).forEach((v,k)=>o[k]=v);
 f.querySelectorAll('input[type=checkbox]').forEach(c=>o[c.name]=c.checked);return o;}
async function busy(btn,out,fn){btn&&(btn.disabled=true);out.innerHTML='<p class="muted">Подождите…</p>';
 try{await fn()}catch(e){out.innerHTML='<div class="card err">Ошибка: '+esc(e.message)+'</div>'}finally{btn&&(btn.disabled=false)}}

function showTenders(list){
 if(!list.length){$('#sr').innerHTML='<div class="card muted">Ничего не найдено.</div>';return;}
 $('#sr').innerHTML='<div class="card"><p class="muted">Найдено: '+list.length+'</p>'+list.map(t=>
  '<div class="t"><span class="price">'+rub(t.price)+'</span><a href="'+esc(t.url)+'" target="_blank">№ '+esc(t.number)+'</a> '+
  '<span class="muted">'+esc(t.procedure)+'</span><div>'+esc(t.title)+'</div><div class="muted">'+esc(t.customer)+
  (t.deadline?' · подача до '+esc(t.deadline):'')+(t.published?' · размещено '+esc(t.published):'')+'</div></div>').join('')+'</div>';}
$('#fs').onsubmit=e=>{e.preventDefault();const f=e.target;
 busy(f.querySelector('.go'),$('#sr'),async()=>showTenders((await api('/api/search',formData(f))).tenders));};
$('#sfile').onchange=e=>{const file=e.target.files[0];if(!file)return;const f=$('#fs');
 busy(null,$('#sr'),async()=>{const o=formData(f);o.html=await file.text();showTenders((await api('/api/search',o)).tenders);});};

const b64=file=>new Promise((ok,no)=>{const r=new FileReader();r.onload=()=>ok(r.result.split(',')[1]);r.onerror=no;r.readAsDataURL(file);});
function md(src){
 const inl=t=>esc(t).replace(/\*\*(.+?)\*\*/g,'<b>$1</b>').replace(/_(.+?)_/g,'<i>$1</i>');
 const out=[];let tbl=null,list=null;
 const flush=()=>{if(tbl){out.push('<table>'+tbl.join('')+'</table>');tbl=null}if(list){out.push('</'+list+'>');list=null}};
 for(const raw of src.split('\n')){const l=raw.trim();
  if(l.startsWith('|')){if(list){out.push('</'+list+'>');list=null}
   if(/^\|[\s:|-]+\|$/.test(l))continue;
   const cells=l.replace(/^\||\|$/g,'').split('|').map(c=>c.trim());
   const tag=tbl?'td':'th';(tbl=tbl||[]).push('<tr>'+cells.map(c=>'<'+tag+'>'+inl(c)+'</'+tag+'>').join('')+'</tr>');continue}
  if(tbl){out.push('<table>'+tbl.join('')+'</table>');tbl=null}
  let m;
  if(m=l.match(/^(#{1,4})\s+(.*)/)){flush();out.push('<h3>'+inl(m[2])+'</h3>');continue}
  if(m=l.match(/^(?:[-*•]|\d+[.)])\s+(.*)/)){const t=/^\d/.test(l)?'ol':'ul';if(list!==t){flush();out.push('<'+t+'>');list=t}out.push('<li>'+inl(m[1])+'</li>');continue}
  flush();if(l)out.push('<p>'+inl(l)+'</p>');}
 flush();return out.join('');}
async function aiState(body){try{const r=await api('/api/settings',body||{});$('#aistate').textContent=r.ai_available?'— сохранён ✓':'— не задан';$('#aion').disabled=!r.ai_available;if(!r.ai_available)$('#aion').checked=false;return r}catch(e){}}
$('#aisave').onclick=async()=>{try{await aiState({anthropic_api_key:$('#aikeyv').value});$('#aikeyv').value='';}catch(e){alert(e.message)}};
aiState();
async function analyzeFiles(files){
 busy(null,$('#ar'),async()=>{
  const payload=[];for(const f of files)payload.push({name:f.name,data:await b64(f)});
  const useAI=$('#aion').checked;
  if(useAI)$('#ar').innerHTML='<div class="card muted">Claude читает документацию — обычно 1–3 минуты…</div>';
  const r=await api('/api/analyze',{files:payload,ai:useAI});
  let h='';
  if(r.ai){h+='<div class="card">'+md(r.ai.markdown)+'<p class="muted">ИИ-разбор ('+esc(r.ai.model)+'), стоимость ≈ $'+r.ai.cost_usd+'. Проверяйте ключевые цифры по документации.</p></div>'}
  else if(r.ai_error){h+='<div class="card err">ИИ-разбор не выполнен: '+esc(r.ai_error)+'</div>'}
  h+='<div class="card"><h3>Файлы</h3>'+r.files.map(f=>'<div class="'+(f.error?'err':'muted')+'">'+esc(f.name)+(f.error?' — '+esc(f.error):' — '+f.chars.toLocaleString('ru')+' симв.')+'</div>').join('');
  h+='<h3>Ключевые условия</h3>';
  h+=r.findings.length?'<table>'+r.findings.map(f=>'<tr><td>'+esc(f.label)+'<details><summary>где в тексте</summary><span class="muted">…'+esc(f.context)+'…</span></details></td><td><b>'+esc(f.value)+'</b></td></tr>').join('')+'</table>':'<p class="muted">не найдено</p>';
  if(r.penalties.length)h+='<h3>Санкции</h3><table>'+r.penalties.map(f=>'<tr><td style="white-space:nowrap"><b>'+esc(f.value)+'</b></td><td class="muted">'+esc(f.context)+'</td></tr>').join('')+'</table>';
  if(r.criteria.length)h+='<h3>Критерии оценки</h3><table>'+r.criteria.map(c=>'<tr><td>'+esc(c.name)+'</td><td><b>'+c.weight+'%</b></td></tr>').join('')+'</table>';
  if(r.items.length)h+='<details><summary><b>Позиции из таблиц ('+r.items.length+')</b></summary>'+r.items.map(x=>'<div class="muted">'+esc(x)+'</div>').join('')+'</details>';
  if(r.requirements.length)h+='<details><summary><b>Требования к участнику ('+r.requirements.length+')</b></summary>'+r.requirements.map(x=>'<div class="muted">• '+esc(x)+'</div>').join('')+'</details>';
  h+='<h3>Риски</h3>'+(r.risks.length?r.risks.map(x=>'<div class="r-'+esc(x.level)+'">● ['+esc(x.level)+'] '+esc(x.message)+'</div>').join(''):'<p class="muted">явных рисков не найдено</p>');
  const kw=Object.entries(r.keywords);
  h+='<h3>Упоминания</h3>'+(kw.length?kw.map(([k,n])=>esc(k)+': '+n).join(' · '):'<p class="muted">—</p>');
  h+='<p class="muted">Это автоматическая подсказка — документацию всё равно нужно прочитать.</p></div>';
  $('#ar').innerHTML=h;});}
const drop=$('#drop');
drop.onclick=()=>$('#afile').click();
$('#afile').onchange=e=>e.target.files.length&&analyzeFiles(e.target.files);
drop.ondragover=e=>{e.preventDefault();drop.classList.add('over')};
drop.ondragleave=()=>drop.classList.remove('over');
drop.ondrop=e=>{e.preventDefault();drop.classList.remove('over');e.dataTransfer.files.length&&analyzeFiles(e.dataTransfer.files)};

$('#fp').onsubmit=e=>{e.preventDefault();const f=e.target;
 busy(f.querySelector('.go'),$('#pr'),async()=>{
  const r=await api('/api/profit',formData(f));const good=r.net_profit>0;
  $('#pr').innerHTML='<div class="card"><div class="big" style="color:var(--'+(good?'ok':'hi')+')">'+rub(r.net_profit)+' — '+(good?'выгодно':'убыточно')+'</div>'+
  '<p class="muted">Чистая прибыль. Можно снижать цену до <b>'+r.break_even_discount_pct.toFixed(2)+'%</b> от НМЦ, дальше — убыток.</p><table>'+
  [['Цена договора',rub(r.contract_price)],['Выручка без НДС',rub(r.revenue_net)],['Прямые расходы без НДС',rub(r.costs_net)],
   ['НДС к уплате',rub(r.vat_payable)],['Банковская гарантия',rub(r.guarantee_cost)],['Стоимость денег',rub(r.financing_cost)],
   ['Налог',rub(r.tax)],['Рентабельность продаж',r.margin_pct.toFixed(2)+'%'],
   ['Доходность собственных средств',r.roi_pct.toFixed(2)+'% (вложено '+rub(r.own_funds)+')']]
  .map(([k,v])=>'<tr><td>'+k+'</td><td>'+v+'</td></tr>').join('')+'</table></div>';});};

// ---- поиск по прайсу
let K={keywords:[],selected:[]},kStop=false,kRunning=false;
const kSel=()=>new Set(K.selected);
function kRender(){
 if(!K.keywords.length){$('#kbox').hidden=true;return;}
 $('#kbox').hidden=false;
 $('#kinfo').textContent='Прайс: '+K.file+' — '+K.items+' позиций, '+K.keywords.length+' слов для поиска.';
 const f=$('#kfilter').value.trim().toLowerCase(),sel=kSel();
 $('#kchips').innerHTML=K.keywords.filter(k=>!f||k.word.includes(f)).map(k=>
  '<label class="chip'+(sel.has(k.word)?' on':'')+'" title="'+esc((k.examples||[]).join('\n'))+'"><input type="checkbox" data-w="'+esc(k.word)+'"'+(sel.has(k.word)?' checked':'')+'>'+
  (k.broad?'<b>'+esc(k.word)+'</b>':esc(k.word))+(k.items?' <small>'+k.items+'</small>':'')+'</label>').join('');
 const n=K.selected.length;$('#kcount').textContent='Выбрано слов: '+n+(n?' · примерно '+Math.max(1,Math.round(n*4/60))+' мин':'');}
async function kSave(extra){K=await api('/api/price_state',Object.assign({selected:K.selected},extra||{}));kRender();}
$('#kchips').onchange=e=>{const w=e.target.dataset.w;if(!w)return;
 K.selected=e.target.checked?[...K.selected,w]:K.selected.filter(x=>x!==w);kSave();};
$('#kfilter').oninput=kRender;
$('#kall').onclick=()=>{const f=$('#kfilter').value.trim().toLowerCase();const s=kSel();K.keywords.forEach(k=>{if(!f||k.word.includes(f))s.add(k.word)});K.selected=[...s];kSave();};
$('#knone').onclick=()=>{const f=$('#kfilter').value.trim().toLowerCase();K.selected=f?K.selected.filter(w=>!w.includes(f)):[];kSave();};
$('#kdef').onclick=()=>{K.selected=K.keywords.filter(k=>k.broad).map(k=>k.word).concat(K.keywords.filter(k=>!k.broad&&!k.custom).slice(0,50).map(k=>k.word));kSave();};
$('#kadd').onclick=()=>{const w=$('#knew').value.trim().toLowerCase();if(!w)return;$('#knew').value='';
 if(!K.selected.includes(w))K.selected.push(w);kSave({added:[w]});};
$('#knew').onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();$('#kadd').click()}};
async function kLoad(file){
 $('#kinfo').textContent='Читаю прайс…';
 try{K=await api('/api/price_load',{name:file.name,data:await b64(file)});$('#kr').innerHTML='';kRender();}
 catch(e){$('#kinfo').innerHTML='<span class="err">Ошибка: '+esc(e.message)+'</span>'}}
const kdrop=$('#kdrop');
kdrop.onclick=()=>$('#kfile').click();
$('#kfile').onchange=e=>e.target.files.length&&kLoad(e.target.files[0]);
kdrop.ondragover=e=>{e.preventDefault();kdrop.classList.add('over')};
kdrop.ondragleave=()=>kdrop.classList.remove('over');
kdrop.ondrop=e=>{e.preventDefault();kdrop.classList.remove('over');e.dataTransfer.files.length&&kLoad(e.dataTransfer.files[0])};
api('/api/price_state',{}).then(r=>{if(r&&r.keywords){K=r;kRender();}}).catch(()=>{});
function kShow(list,done){
 const hit=list.filter(t=>t.matched.length),other=list.filter(t=>!t.matched.length);
 const one=t=>'<div class="t"><span class="price">'+rub(t.price)+'</span><a href="'+esc(t.url)+'" target="_blank">№ '+esc(t.number)+'</a> '+
  '<span class="muted">'+esc(t.procedure)+'</span><div>'+esc(t.title)+'</div>'+
  (t.matched.length?'<div class="hit">Совпало с прайсом: '+t.matched.map(esc).join(', ')+(t.items?' ('+t.items+' поз.)':'')+'</div>'
   :'<div class="muted">В названии совпадений нет, нашлось по слову «'+esc(t.found_by.join('», «'))+'» (возможно, в документах)</div>')+
  '<div class="muted">'+esc(t.customer)+(t.deadline?' · подача до '+esc(t.deadline):'')+(t.published?' · размещено '+esc(t.published):'')+'</div></div>';
 $('#kr').innerHTML=(list.length?'<div class="card"><p class="muted">'+(done?'Готово. ':'Ищу дальше… ')+'Подходит по названию: <b>'+hit.length+'</b>'+(other.length?', ещё '+other.length+' без совпадения в названии':'')+'.</p>'+
  hit.map(one).join('')+(other.length?'<details><summary><b>Без совпадения в названии ('+other.length+')</b></summary>'+other.map(one).join('')+'</details>':'')+'</div>'
  :(done?'<div class="card muted">Ничего не найдено.</div>':''));}
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
$('#kgo').onclick=async()=>{
 if(kRunning)return;const words=K.selected.slice();if(!words.length){alert('Выберите хотя бы одно слово');return;}
 const broad=new Set(K.keywords.filter(k=>k.broad).map(k=>k.word));
 const base=formData($('#fk'));kRunning=true;kStop=false;$('#kgo').disabled=true;$('#kstop').hidden=false;$('#kprog').hidden=false;
 const acc={},errors=[];let ranked=[];
 const rerank=async()=>{ranked=(await api('/api/price_rank',{tenders:Object.values(acc)})).tenders;};
 try{
  for(let i=0;i<words.length&&!kStop;i++){const w=words[i];
   $('#kprog .muted').textContent='Слово '+(i+1)+' из '+words.length+': «'+w+'»';
   $('#kprog i').style.width=(100*i/words.length)+'%';
   try{const r=await api('/api/search',Object.assign({},base,{query:w,pages:broad.has(w)?2:1}));
    for(const t of r.tenders){const a=acc[t.number]||(acc[t.number]=Object.assign({},t,{found_by:[]}));if(!a.found_by.includes(w))a.found_by.push(w);}
   }catch(e){errors.push(w+': '+e.message);if(errors.length>=3&&!Object.keys(acc).length)throw new Error('Сайт ЕИС не отвечает.\n'+errors.join('\n'));}
   if(i%5===4||i===words.length-1){await rerank();kShow(ranked,false);}
   await sleep(1500);}
  await rerank();kShow(ranked,true);
  if(errors.length)$('#kr').insertAdjacentHTML('afterbegin','<div class="card muted">Не получилось найти по '+errors.length+' словам (сайт не ответил): '+esc(errors.map(e=>e.split(':')[0]).join(', '))+'</div>');
 }catch(e){$('#kr').innerHTML='<div class="card err">Ошибка: '+esc(e.message)+'</div>'}
 finally{kRunning=false;$('#kgo').disabled=false;$('#kstop').hidden=true;$('#kprog').hidden=true;}};
$('#kstop').onclick=()=>{kStop=true;$('#kprog .muted').textContent='Останавливаю…'};

// ссылки на ЕИС открываем в Яндекс Браузере (он доверяет сертификату Минцифры)
document.addEventListener('click',e=>{
  const a=e.target.closest&&e.target.closest('a[href^="https://zakupki.gov.ru/"]');
  if(!a)return;
  e.preventDefault();
  api('/api/open',{url:a.href}).catch(()=>window.open(a.href,'_blank'));
});
$('#quit').onclick=async()=>{try{await api('/api/quit',{})}catch(e){}
 document.body.innerHTML='<main><div class="card">Программа остановлена. Вкладку можно закрыть.</div></main>';};
</script></body></html>
"""
