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

from . import ai, analyze, profit, search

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


ROUTES = {"/api/settings": api_settings, "/api/open": api_open, "/api/search": api_search, "/api/analyze": api_analyze, "/api/profit": api_profit}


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
</style></head><body>
<header><h1>Тендеры 223-ФЗ</h1>
<nav><button data-tab="s" class="on">Поиск</button><button data-tab="a">Анализ документов</button><button data-tab="p">Рентабельность</button></nav>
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
