import logging
import time

from datetime import datetime, timedelta, timezone
from typing import Dict, Any, Optional

from data_fetch import (
    TOKEN,
    init_client,
    get_figi_by_ticker,
    get_candles,
)

from indicators import generate_signal

from telegram_bot import send_signal

from database import (
    init_db,
    save_signal,
)

from signal_cache import is_duplicate

from tickers import (
    TICKER_GROUPS,
    get_timeframes_for_ticker,
)

# ==========================================================
# Логирование
# ==========================================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)

logger = logging.getLogger(__name__)

# ==========================================================
# Настройки
# ==========================================================

SLEEP_SECONDS = 7200

TIMEZONE_OFFSET = 4

WORK_START_HOUR = 8
WORK_END_HOUR = 20

MAX_SIGNALS = 8

# ==========================================================
# Количество дней истории
# ==========================================================

INTERVAL_DAYS = {
    "week": 365,
    "day": 180,
    "4h": 60,
    "1h": 14,
}

# ==========================================================
# Вес таймфреймов
# ==========================================================

TIMEFRAME_WEIGHTS = {
    "week": 40,
    "day": 30,
    "4h": 20,
    "1h": 10,
}

# ==========================================================
# Фильтры качества
# ==========================================================

MIN_TOTAL_SCORE = 60
MIN_DAY_SCORE = 60
MIN_ADX_WEEK = 20



# ==========================================================
#2 часть Рабочее время
# ==========================================================

def is_working_hours() -> bool:
    """
    Проверка рабочего времени.
    """

    now = datetime.now(timezone.utc) + timedelta(hours=TIMEZONE_OFFSET)

    return WORK_START_HOUR <= now.hour < WORK_END_HOUR


def seconds_until_work_start() -> int:
    """
    Сколько секунд осталось до начала рабочего дня.
    """

    now = datetime.now(timezone.utc) + timedelta(hours=TIMEZONE_OFFSET)

    target = now.replace(
        hour=WORK_START_HOUR,
        minute=0,
        second=0,
        microsecond=0
    )

    if now.hour >= WORK_END_HOUR:
        target += timedelta(days=1)

    return int((target - now).total_seconds())


# ==========================================================
# Звезды качества сигнала
# ==========================================================

def stars(score: int) -> str:

    if score >= 90:
        return "★★★★★"

    if score >= 80:
        return "★★★★☆"

    if score >= 70:
        return "★★★☆☆"

    if score >= 60:
        return "★★☆☆☆"

    return "★☆☆☆☆"


# ==========================================================
# Общий рейтинг сигнала
# ==========================================================

def calculate_total_score(
    signals: Dict[str, Dict[str, Any]]
) -> Dict[str, Any]:

    buy_score = 0
    sell_score = 0

    for timeframe, weight in TIMEFRAME_WEIGHTS.items():

        signal = signals.get(timeframe)

        if signal is None:
            continue

        if signal["signal"] == "BUY":
            buy_score += weight

        elif signal["signal"] == "SELL":
            sell_score += weight

    if buy_score > sell_score:

        direction = "BUY"
        total_score = buy_score

    elif sell_score > buy_score:

        direction = "SELL"
        total_score = sell_score

    else:

        direction = "HOLD"
        total_score = 0

    return {

        "signal": direction,

        "score": total_score,

        "buy": buy_score,

        "sell": sell_score

    }
