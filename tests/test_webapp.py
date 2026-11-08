import base64
import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from tender_search import webapp

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture()
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), webapp.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def post(url, body, origin=None):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    if origin:
        req.add_header("Origin", origin)
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def test_page(server):
    with urllib.request.urlopen(server + "/?app=1") as r:
        assert "Тендеры 223-ФЗ" in r.read().decode()


def test_search_from_saved_html(server):
    html = (FIX / "results_223.html").read_text(encoding="utf-8")
    code, data = post(server + "/api/search", {"html": html, "exclude": "картридж"})
    assert code == 200
    assert [t["number"] for t in data["tenders"]] == ["32615001234"]


def test_analyze(server):
    raw = (FIX / "doc_sample.txt").read_bytes()
    code, data = post(server + "/api/analyze",
                      {"files": [{"name": "doc.txt", "data": base64.b64encode(raw).decode()}]})
    assert code == 200
    assert any(f["key"] == "contract_security" and f["value"] == "30%" for f in data["findings"])


def test_profit_and_errors(server):
    code, data = post(server + "/api/profit", {"nmc": "1 000 000", "purchase_cost": "700000",
                                               "vat_rate": "0", "cost_of_money_pct": "0",
                                               "security_by_guarantee": "1", "contract_days": "60"})
    assert code == 200 and data["contract_price"] == 1_000_000
    code, data = post(server + "/api/profit", {})
    assert code == 400 and "НМЦ" in data["error"]


def test_foreign_origin_rejected(server):
    code, _ = post(server + "/api/profit", {"nmc": 1}, origin="https://evil.example")
    assert code == 403


def test_open_url_only_eis(monkeypatch):
    import pytest
    from tender_search import webapp
    with pytest.raises(ValueError):
        webapp.open_url("https://evil.example/")
    opened = []
    monkeypatch.setattr(webapp.sys if hasattr(webapp, "sys") else __import__("sys"), "platform", "linux")
    monkeypatch.setattr(webapp.webbrowser, "open", opened.append)
    assert webapp.open_url("https://zakupki.gov.ru/epz/x") == "default"
    assert opened == ["https://zakupki.gov.ru/epz/x"]
