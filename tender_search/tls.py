"""HTTPS-сессия для zakupki.gov.ru с сертификатами Минцифры.

Сайт ЕИС подписан сертификатом «Russian Trusted Root CA» (Минцифры России),
которого нет в стандартном списке certifi и в хранилище macOS. Чтобы не
отключать проверку сертификатов, программа проверяет их по набору
«certifi + сертификаты Минцифры» и только в своих запросах к закупкам —
система и браузер не затрагиваются.

Сертификаты взяты с https://www.gosuslugi.ru/crt (PEM-версии с gu-st.ru) и лежат
в папке ``certs`` рядом с этим файлом.
"""

from __future__ import annotations

import os
import ssl
import tempfile
from pathlib import Path

import certifi
import requests
from requests.adapters import HTTPAdapter

CERTS_DIR = Path(__file__).with_name("certs")


def _cache_dir() -> Path:
    for base in (Path.home() / "Library" / "Caches", Path(tempfile.gettempdir())):
        d = base / "tender-search"
        try:
            d.mkdir(parents=True, exist_ok=True)
            return d
        except OSError:
            continue
    raise OSError("Нет папки для набора сертификатов")


def ca_bundle() -> str:
    """Путь к файлу: стандартные корневые сертификаты certifi + Минцифры."""
    extra = sorted(CERTS_DIR.glob("*.pem"))
    if not extra:
        return certifi.where()
    parts = [Path(certifi.where()).read_text(encoding="ascii")]
    parts += [p.read_text(encoding="ascii") for p in extra]
    content = "\n".join(parts)
    target = _cache_dir() / "ca-bundle.pem"
    try:
        if target.read_text(encoding="ascii") == content:
            return str(target)
    except OSError:
        pass
    tmp = target.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(content, encoding="ascii")
    os.replace(tmp, target)
    return str(target)


class _BundleAdapter(HTTPAdapter):
    """Передаёт urllib3 готовый ssl-контекст с нашим набором сертификатов.

    Простое ``session.verify = путь`` на системном Python macOS (LibreSSL 2.8)
    падает при рукопожатии с «unknown error», а стандартный контекст ssl работает.
    """

    def __init__(self, cafile: str, **kwargs):
        self._ctx = ssl.create_default_context(cafile=cafile)
        super().__init__(**kwargs)

    def init_poolmanager(self, *args, **kwargs):
        kwargs["ssl_context"] = self._ctx
        return super().init_poolmanager(*args, **kwargs)

    def proxy_manager_for(self, proxy, **proxy_kwargs):
        # при HTTPS_PROXY (VPN, корпоративный прокси) нужен тот же контекст
        proxy_kwargs["ssl_context"] = self._ctx
        return super().proxy_manager_for(proxy, **proxy_kwargs)


def make_session() -> requests.Session:
    """Сессия requests, которая доверяет сертификатам ЕИС (проверка включена)."""
    sess = requests.Session()
    sess.mount("https://zakupki.gov.ru", _BundleAdapter(ca_bundle()))
    return sess
