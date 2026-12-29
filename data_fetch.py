import os
import time
import logging
import threading
from datetime import datetime, timedelta, timezone

import requests
import pandas as pd
from dotenv import load_dotenv


load_dotenv()

TOKEN = os.getenv("TINKOFF_INVEST_API_TOKEN")

BASE_URL = (
    "https://invest-public-api.tinkoff.ru/rest/"
    "tinkoff.public.invest.api.contract.v1."
)

logger = logging.getLogger(__name__)

_session = requests.Session()
_session.headers.update({
    "Authorization": f"Bearer {TOKEN}",
    "Content-Type": "application/json",
    "Accept": "application/json"
})

_request_lock = threading.Lock()
_last_request_time = 0.0
MIN_REQUEST_INTERVAL = 2.0

_instruments_cache = None
_instruments_cache_time = 0
INSTRUMENTS_CACHE_TTL = 3600


class TinkoffAPIError(Exception):
    pass


def _request(method, payload, attempts=4):
    global _last_request_time

    if not TOKEN:
        raise RuntimeError(
            "Не задан TINKOFF_INVEST_API_TOKEN в .env"
        )

    url = BASE_URL + method

    for attempt in range(attempts):
        try:
            with _request_lock:
                wait = MIN_REQUEST_INTERVAL - (
                    time.monotonic() - _last_request_time
                )
                if wait > 0:
                    time.sleep(wait)

                _last_request_time = time.monotonic()

            response = _session.post(
                url,
                json=payload,
                timeout=30
            )

            if response.status_code == 200:
                return response.json()

            if response.status_code == 429 or response.status_code >= 500:
                retry_after = response.headers.get("Retry-After")

                try:
                    delay = float(retry_after)
                except (TypeError, ValueError):
                    delay = min(5 * (2 ** attempt), 60)

                logger.warning(
                    "Временная ошибка API: HTTP %s. Повтор через %.1f сек.",
                    response.status_code,
                    delay
                )

                if attempt < attempts - 1:
                    time.sleep(delay)
                    continue

            # Не записываем в лог заголовки авторизации и токен.
            raise TinkoffAPIError(
                f"API {method}: HTTP {response.status_code}; "
                f"{response.text[:500]}"
            )

        except (requests.Timeout, requests.ConnectionError) as exc:
            if attempt == attempts - 1:
                raise TinkoffAPIError(
                    f"Ошибка соединения с T-Invest: {exc}"
                ) from exc

            time.sleep(min(5 * (2 ** attempt), 60))

    raise TinkoffAPIError("Исчерпаны попытки обращения к API")


def _load_all_instruments(force=False):
    global _instruments_cache, _instruments_cache_time

    now = time.time()

    if (
        not force
        and _instruments_cache is not None
        and now - _instruments_cache_time < INSTRUMENTS_CACHE_TTL
    ):
        return _instruments_cache

    endpoints = [
        "InstrumentsService/Shares",
        "InstrumentsService/Currencies",
        "InstrumentsService/Bonds",
        "InstrumentsService/Etfs"
    ]

    result = []

    # Если хотя бы один endpoint не ответил, неполный список
    # не записывается в постоянный кэш.
    for endpoint in endpoints:
        response = _request(endpoint, {
            "instrumentStatus": "INSTRUMENT_STATUS_BASE"
        })

        instruments = response.get("instruments", [])

        for item in instruments:
            result.append({
                "ticker": item.get("ticker", "").upper(),
                "figi": item.get("figi"),
                "class_code": item.get("classCode"),
                "name": item.get("name")
            })

    if not result:
        raise TinkoffAPIError("API вернул пустой список инструментов")

    _instruments_cache = result
    _instruments_cache_time = now

    logger.info("Загружено инструментов: %s", len(result))
    return result


def get_figi_by_ticker(ticker, class_code=None):
    ticker = ticker.upper().strip()

    try:
        instruments = _load_all_instruments()
    except Exception as exc:
        logger.error("Не удалось загрузить список инструментов: %s", exc)
        return None

    matches = [
        item for item in instruments
        if item["ticker"] == ticker and item["figi"]
    ]

    if class_code:
        matches = [
            item for item in matches
            if item["class_code"] == class_code
        ]

    if len(matches) == 1:
        return matches[0]["figi"]

    if len(matches) == 0:
        logger.warning("FIGI не найден: %s", ticker)
    else:
        logger.warning(
            "Неоднозначный тикер %s: найдено %s инструментов. "
            "Укажите class_code.",
            ticker,
            len(matches)
        )

    return None


def _quotation_to_float(value):
    if not isinstance(value, dict):
        return 0.0

    return (
        float(value.get("units", 0))
        + float(value.get("nano", 0)) / 1_000_000_000
    )


def _parse_candles(response):
    rows = []

    for candle in response.get("candles", []):
        if candle.get("isComplete") is False:
            continue

        rows.append({
            "time": pd.to_datetime(candle["time"], utc=True),
            "open": _quotation_to_float(candle.get("open")),
            "high": _quotation_to_float(candle.get("high")),
            "low": _quotation_to_float(candle.get("low")),
            "close": _quotation_to_float(candle.get("close")),
            "volume": float(candle.get("volume", 0))
        })

    if not rows:
        return pd.DataFrame(
            columns=["open", "high", "low", "close", "volume"]
        )

    df = pd.DataFrame(rows)
    df = df.drop_duplicates(subset="time")
    df = df.set_index("time").sort_index()

    return df


def get_candles(figi, interval_key="day", days=365, ticker=""):
    intervals = {
        "week": "CANDLE_INTERVAL_WEEK",
        "day": "CANDLE_INTERVAL_DAY",
        "1h": "CANDLE_INTERVAL_HOUR"
    }

    if interval_key not in ("week", "day", "1h", "4h"):
        raise ValueError(f"Неизвестный таймфрейм: {interval_key}")

    # Для 4h загружаем часовые свечи и агрегируем локально.
    api_interval = "1h" if interval_key == "4h" else interval_key

    payload = {
        "figi": figi,
        "from": (
            datetime.now(timezone.utc) - timedelta(days=days)
        ).isoformat(),
        "to": datetime.now(timezone.utc).isoformat(),
        "interval": intervals[api_interval]
    }

    try:
        response = _request(
            "MarketDataService/GetCandles",
            payload
        )
        df = _parse_candles(response)

        if df.empty:
            logger.warning(
                "Нет свечей: %s (%s)", ticker or figi, interval_key
            )
            return df

        if interval_key == "4h":
            df = df.resample(
                "4h",
                origin="start_day",
                label="left",
                closed="left"
            ).agg({
                "open": "first",
                "high": "max",
                "low": "min",
                "close": "last",
                "volume": "sum"
            }).dropna()

        return df

    except Exception as exc:
        logger.error(
            "Ошибка получения свечей %s / %s: %s",
            ticker or figi,
            interval_key,
            exc
        )
        return pd.DataFrame(
            columns=["open", "high", "low", "close", "volume"]
        )


def init_client(token=None):
    """
    Совместимость с прежним кодом проекта.
    Основной HTTP-клиент создаётся при загрузке модуля.
    """
    global TOKEN

    if token:
        TOKEN = token
        _session.headers.update({
            "Authorization": f"Bearer {TOKEN}"
        })

    return _session
