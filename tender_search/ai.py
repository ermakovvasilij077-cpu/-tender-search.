"""ИИ-разбор документации через Claude (Anthropic API).

Работает, только если задан ключ API: переменная ANTHROPIC_API_KEY или ключ,
сохранённый в приложении (вкладка «Анализ документов»). Без ключа программа
ограничивается анализом по правилам из analyze.py.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

MODEL = "claude-opus-5-5"
PRICE_IN, PRICE_OUT = 4.0, 20.0  # $ за 1 млн токенов (вход / выход)
MAX_CHARS = 2_500_000  # ~1 млн токенов — предел контекста модели

SYSTEM = """Ты — опытный тендерный специалист компании-поставщика, участвующей в закупках по 223-ФЗ и 44-ФЗ.
Тебе дают полный текст документации одной закупки (извещение, документация, техническое задание, проект договора, обоснование НМЦ).
Составь «Паспорт закупки» на русском языке в Markdown — короткий, деловой, для решения «участвовать или нет».

Структура:
1. Заголовок: «Паспорт закупки. <предмет> для <заказчик>, № <номер>».
2. **Решение для предварительного отбора:** участвовать / рассматривать условно / не участвовать — и одна-две фразы почему.
3. Таблица «Параметр | Условие»: Процедура и закон, площадка, начальная цена (с НДС или без), окончание подачи заявок (дата и время, МСК), рассмотрение и итоги, объём, место поставки, график и сроки поставки, период действия договора, оплата и приёмка, документооборот (ЭДО/УПД), обеспечение заявки и договора (в % и ₽), требования к участнику (МСП, опыт, лицензии), контакты.
4. Если несколько победителей или распределение объёма — как делится (доли и суммы).
5. Таблица ассортимента «Товар | Кол-во | Ед. | Цена за ед. | Сумма» по НМЦ (если позиций больше 30 — первые 30 и итог).
6. Критичные требования к товару: характеристики, калибры, сорт, ГОСТ/ТР ТС, упаковка, маркировка, остаточный срок годности, запреты.
7. Таблица критериев оценки «Критерий | Вес | Как оценивается» (если есть) и что нужно, чтобы набрать баллы.
8. Существенные договорные риски — нумерованный список: санкции (точные проценты и база: за день/час/случай), удержания из оплаты, негарантированный объём, пересмотр цен, односторонний отказ, приёмка/экспертиза, логистика (пропуска, окна приёмки, срочная замена), ссылки на внешние документы.
9. Что проверить до решения об участии — короткий список действий.

Правила:
- Указывай номера пунктов документации, на которые опираешься (например, «п. 5.2 проекта договора»).
- Ничего не выдумывай. Если условие не найдено — пиши «не указано». Если документы противоречат друг другу или поле пустое — пиши «уточнить» и в чём расхождение.
- Суммы — с пробелами между разрядами и знаком ₽. Даты — ДД.ММ.ГГГГ.
- Не пересказывай документацию целиком: только то, что влияет на решение, цену и риски."""


def _config_path() -> Path:
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "tender-search"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "tender-search"
    return base / "config.json"


def _load_config() -> dict:
    try:
        return json.loads(_config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def get_api_key() -> str:
    return os.environ.get("ANTHROPIC_API_KEY") or _load_config().get("anthropic_api_key", "")


def save_api_key(key: str) -> None:
    key = key.strip()
    if key and not key.startswith("sk-ant-"):
        raise ValueError("Ключ Anthropic начинается с sk-ant-")
    cfg = _load_config()
    if key:
        cfg["anthropic_api_key"] = key
    else:
        cfg.pop("anthropic_api_key", None)
    path = _config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    os.chmod(path, 0o600)


def available() -> bool:
    return bool(get_api_key())


def passport(text: str) -> dict:
    """Паспорт закупки от Claude: {"markdown", "model", "cost_usd", "input_tokens", "output_tokens"}."""
    key = get_api_key()
    if not key:
        raise RuntimeError("Не задан ключ Anthropic API")
    if not text.strip():
        raise RuntimeError("Из файлов не удалось извлечь текст")
    if len(text) > MAX_CHARS:
        raise RuntimeError(f"Документация слишком большая для одного запроса ({len(text):,} символов). "
                           "Уберите лишние файлы (например, формы и образцы).".replace(",", " "))
    try:
        import anthropic
    except ImportError as exc:
        raise RuntimeError("Не установлен пакет anthropic: .venv/bin/pip install anthropic") from exc

    client = anthropic.Anthropic(api_key=key, timeout=900.0)
    try:
        with client.messages.stream(
            model=MODEL,
            max_tokens=32000,
            system=SYSTEM,
            messages=[{"role": "user", "content": "Документация закупки:\n\n" + text}],
            # через extra_* — чтобы работало и на старых версиях SDK (системный Python 3.9)
            extra_headers={"anthropic-beta": "server-side-fallback-2026-07-01"},
            extra_body={"output_config": {"effort": "medium"}, "fallbacks": "default"},
        ) as stream:
            msg = stream.get_final_message()
    except anthropic.AuthenticationError as exc:
        raise RuntimeError("Ключ Anthropic не принят — проверьте его") from exc
    except anthropic.PermissionDeniedError as exc:
        raise RuntimeError("Нет доступа к модели или закончился баланс Anthropic") from exc
    except anthropic.RateLimitError as exc:
        raise RuntimeError("Слишком много запросов к Anthropic, повторите через минуту") from exc
    except anthropic.APIConnectionError as exc:
        raise RuntimeError("Нет связи с api.anthropic.com (нужен VPN?)") from exc
    except anthropic.APIStatusError as exc:
        raise RuntimeError(f"Ошибка Anthropic API ({exc.status_code}): {exc.message}") from exc

    if msg.stop_reason == "refusal":
        raise RuntimeError("Модель отказалась разбирать эти документы")
    md = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text").strip()
    u = msg.usage
    inp = (u.input_tokens or 0) + (getattr(u, "cache_read_input_tokens", 0) or 0) + (getattr(u, "cache_creation_input_tokens", 0) or 0)
    out = u.output_tokens or 0
    return {
        "markdown": md + ("\n\n_(ответ обрезан по длине)_" if msg.stop_reason == "max_tokens" else ""),
        "model": getattr(msg, "model", MODEL),
        "input_tokens": inp,
        "output_tokens": out,
        "cost_usd": round(inp * PRICE_IN / 1e6 + out * PRICE_OUT / 1e6, 3),
    }
