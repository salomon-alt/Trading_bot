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


# ==========================================================
# Часть 3 Анализ инструмента
# ==========================================================

def analyze_ticker(ticker: str) -> Optional[Dict[str, Any]]:

    logging.info(f"Начинаем анализ {ticker}")

    figi = get_figi_by_ticker(ticker)

    if not figi:
        logging.warning(f"{ticker}: FIGI не найден")
        return None

    signals = {}

    # Получаем сигналы всех таймфреймов

    for timeframe in get_timeframes_for_ticker(ticker):

        days = INTERVAL_DAYS.get(timeframe, 90)

        df = get_candles(
            figi=figi,
            interval_key=timeframe,
            days=days,
            ticker=ticker
        )

        if df.empty:
            logging.info(f"{ticker}: нет данных {timeframe}")
            return None

        signal = generate_signal(df)

        signals[timeframe] = signal

        logging.info(
            f"{ticker} {timeframe}: "
            f"{signal['signal']} "
            f"score={signal['score']}"
        )

    # Проверяем наличие всех ТФ

    required = ["week", "day", "4h", "1h"]

    for tf in required:

        if tf not in signals:

            logging.info(f"{ticker}: отсутствует {tf}")

            return None

    week = signals["week"]
    day = signals["day"]
    h4 = signals["4h"]
    h1 = signals["1h"]

    # Day HOLD сразу исключаем

    if day["signal"] == "HOLD":

        logging.info(f"{ticker}: DAY = HOLD")

        return None

    # Недельный тренд

    if week["adx"] < MIN_ADX_WEEK:

        logging.info(
            f"{ticker}: "
            f"Week ADX={week['adx']} "
            f"< {MIN_ADX_WEEK}"
        )

        return None

    # Дневной сигнал

    if day["score"] < MIN_DAY_SCORE:

        logging.info(
            f"{ticker}: "
            f"Day score={day['score']}"
        )

        return None

    # Week должен совпадать с Day

    if (
        week["signal"] != "HOLD"
        and
        week["signal"] != day["signal"]
    ):

        logging.info(
            f"{ticker}: "
            f"Week={week['signal']} "
            f"Day={day['signal']}"
        )

        return None

    # 4H

    if (
        h4["signal"] != "HOLD"
        and
        h4["signal"] != day["signal"]
    ):

        logging.info(f"{ticker}: 4H против Day")

        return None

    # 1H

    if (
        h1["signal"] != "HOLD"
        and
        h1["signal"] != day["signal"]
    ):

        logging.info(f"{ticker}: 1H против Day")

        return None

    total = calculate_total_score(signals)

    logging.info(
        f"{ticker}: "
        f"BUY={total['buy']} "
        f"SELL={total['sell']} "
        f"TOTAL={total['score']}"
    )

    if total["signal"] != day["signal"]:

        logging.info(
            f"{ticker}: итоговое направление не совпало"
        )

        return None

    if total["score"] < MIN_TOTAL_SCORE:

        logging.info(
            f"{ticker}: слабый сигнал "
            f"{total['score']}"
        )

        return None

    logging.info(
        f"{ticker}: "
        f"сигнал подтвержден "
        f"{total['score']}%"
    )

    return {

        "ticker": ticker,

        "signals": signals,

        "rating": total["score"],

        "direction": total["signal"],

        "stars": stars(total["score"])

    }

    

# ==========================================================
# Часть 4 Анализ одного тикера
# ==========================================================

def analyze_ticker(
    ticker: str
) -> Optional[Dict[str, Any]]:

    logging.info(f"Анализ {ticker}")

    figi = get_figi_by_ticker(ticker)

    if not figi:

        logging.warning(
            f"{ticker}: FIGI не найден"
        )

        return None

    signals = {}

    # --------------------------------------------
    # Получаем сигналы по всем таймфреймам
    # --------------------------------------------

    for timeframe in get_timeframes_for_ticker(ticker):

        days = INTERVAL_DAYS.get(
            timeframe,
            90
        )

        df = get_candles(
            figi,
            timeframe,
            days,
            ticker=ticker
        )

        if df.empty:

            logging.info(
                f"{ticker}: нет данных {timeframe}"
            )

            return None

        signal = generate_signal(df)

        signals[timeframe] = signal

        logging.info(

            f"{ticker} "

            f"{timeframe}: "

            f"{signal['signal']} "

            f"score={signal['score']}"

        )

    # --------------------------------------------
    # Проверяем наличие всех таймфреймов
    # --------------------------------------------

    required = (
        "week",
        "day",
        "4h",
        "1h"
    )

    for tf in required:

        if tf not in signals:

            logging.info(

                f"{ticker}: "

                f"отсутствует {tf}"

            )

            return None

    week = signals["week"]
    day = signals["day"]
    h4 = signals["4h"]
    h1 = signals["1h"]

    # --------------------------------------------
    # Day не должен быть HOLD
    # --------------------------------------------

    if day["signal"] == "HOLD":

        logging.info(
            f"{ticker}: Day HOLD"
        )

        return None

    # --------------------------------------------
    # Недельный тренд
    # --------------------------------------------

    if week["adx"] < MIN_ADX_WEEK:

        logging.info(

            f"{ticker}: "

            f"Week ADX={week['adx']}"

        )

        return None

    # --------------------------------------------
    # Дневной сигнал должен быть сильным
    # --------------------------------------------

    if day["score"] < MIN_DAY_SCORE:

        logging.info(

            f"{ticker}: "

            f"Day score={day['score']}"

        )

        return None

    # --------------------------------------------
    # Week обязан совпадать с Day
    # --------------------------------------------

    if (

        week["signal"] != "HOLD"

        and

        week["signal"] != day["signal"]

    ):

        logging.info(

            f"{ticker}: "

            f"Week={week['signal']} "

            f"Day={day['signal']}"

        )

        return None

    # --------------------------------------------
    # 4H подтверждает Day
    # --------------------------------------------

    if (

        h4["signal"] != "HOLD"

        and

        h4["signal"] != day["signal"]

    ):

        logging.info(
            f"{ticker}: 4H против Day"
        )

        return None

    # --------------------------------------------
    # 1H подтверждает Day
    # --------------------------------------------

    if (

        h1["signal"] != "HOLD"

        and

        h1["signal"] != day["signal"]

    ):

        logging.info(
            f"{ticker}: 1H против Day"
        )

        return None

    # --------------------------------------------
    # Общая уверенность
    # --------------------------------------------

    total = calculate_total_score(
        signals
    )

    logging.info(

        f"{ticker}: "

        f"BUY={total['buy']} "

        f"SELL={total['sell']} "

        f"TOTAL={total['score']}"

    )

    if total["signal"] != day["signal"]:

        logging.info(
            f"{ticker}: направление не совпало"
        )

        return None

    if total["score"] < MIN_TOTAL_SCORE:

        logging.info(

            f"{ticker}: "

            f"низкая уверенность "

            f"{total['score']}"

        )

        return None

    logging.info(

        f"{ticker}: "

        f"прошел фильтр "

        f"{total['score']}%"

    )

    return {

        "ticker": ticker,

        "signals": signals,

        "direction": total["signal"],

        "rating": total["score"],

        "stars": stars(
            total["score"]
        )

    }


# ==========================================================
# Формирование сообщения Telegram
# ==========================================================

def build_message(
    ticker: str,
    result: Dict[str, Any]
) -> str:

    signals = result["signals"]

    day = signals["day"]

    direction = result["direction"]

    rating = result["rating"]

    stars_text = result["stars"]

    icons = {
        "BUY": "🟢",
        "SELL": "🔴",
        "HOLD": "⚪"
    }

    icon = icons.get(direction, "⚪")

    text = (
        f"{icon} <b>{direction}</b>\n\n"
        f"📈 <b>{ticker}</b>\n\n"
        f"⭐ {stars_text}\n"
        f"🎯 Уверенность: <b>{rating}%</b>\n\n"
    )

    text += (
        f"💰 Цена: {day['price']:.2f}\n"
        f"📊 RSI: {day['rsi']:.2f}\n"
        f"📈 ADX: {day['adx']:.2f}\n"
    )

    if day.get("stop") is not None:

        text += (
            f"🛑 Stop: {day['stop']:.2f}\n"
        )

    if day.get("take") is not None:

        text += (
            f"🎯 Take: {day['take']:.2f}\n"
        )

    text += (
        "\n"
        "──────────────\n"
        "Таймфреймы\n"
        "──────────────\n"
    )

    names = {

        "week": "Week",

        "day": "Day",

        "4h": "4H",

        "1h": "1H"

    }

    order = [

        "week",

        "day",

        "4h",

        "1h"

    ]

    for tf in order:

        s = signals[tf]

        emoji = icons.get(
            s["signal"],
            "⚪"
        )

        text += (

            f"{emoji} "

            f"{names[tf]}  "

            f"{s['signal']}  "

            f"({s['score']})\n"

        )

    reasons = day.get(
        "reasons",
        []
    )

    if reasons:

        text += (
            "\n"
            "Причины сигнала\n"
        )

        for reason in reasons:

            text += (
                f"✔ {reason}\n"
            )

    text += "\n"

    text += datetime.now().strftime(
        "%d.%m.%Y %H:%M"
    )

    return text


# ==========================================================
# Основной цикл анализа
# ==========================================================

def main_loop():

    logging.info("=" * 60)
    logging.info("Новый проход анализа")
    logging.info("=" * 60)

    results = []

    all_tickers = []

    for group in TICKER_GROUPS.values():
        all_tickers.extend(group)

    logging.info(
        f"Всего тикеров: {len(all_tickers)}"
    )

    # ------------------------------------------------------
    # Анализ всех инструментов
    # ------------------------------------------------------

    for ticker in all_tickers:

        try:

            result = analyze_ticker(ticker)

            if result is not None:
                results.append(result)

        except Exception:

            logging.exception(
                f"Ошибка анализа {ticker}"
            )

        # чтобы не словить лимит API
        time.sleep(2)

    logging.info(
        f"Найдено сигналов: {len(results)}"
    )

    if not results:

        logging.info(
            "Подходящих сигналов нет."
        )

        return

    # ------------------------------------------------------
    # Сортировка
    # ------------------------------------------------------

    results.sort(

        key=lambda x: x["rating"],

        reverse=True

    )

    MAX_SIGNALS = 8

    sent = 0

    # ------------------------------------------------------
    # Отправляем лучшие сигналы
    # ------------------------------------------------------

    for result in results:

        if sent >= MAX_SIGNALS:
            break

        ticker = result["ticker"]

        direction = result["direction"]

        day = result["signals"]["day"]

        if is_duplicate(

            ticker=ticker,

            timeframe="DAY",

            signal=direction

        ):

            logging.info(
                f"{ticker}: уже отправлялся"
            )

            continue

        save_signal(

            ticker=ticker,

            timeframe="DAY",

            signal=direction,

            score=result["rating"],

            price=day["price"],

            stop=day["stop"],

            take=day["take"]

        )

        message = build_message(

            ticker,

            result

        )

        send_signal(message)

        sent += 1

        logging.info(

            f"Отправлен "

            f"{ticker} "

            f"{direction} "

            f"{result['rating']}%"

        )

        time.sleep(2)

    logging.info(

        f"Отправлено сигналов: {sent}"

    )


# ==========================================================
# Точка входа
# ==========================================================

if __name__ == "__main__":

    logging.info("MAIN START")

    try:

        # Инициализация БД
        init_db()

        # Инициализация клиента (если нужно)
        init_client(TOKEN)

        logging.info("Система запущена успешно")

        # Бесконечный цикл работы
        while True:

            # Проверка рабочего времени
            if not is_working_hours():

                wait_sec = seconds_until_work_start()

                logging.info(
                    f"Не рабочее время. Спим {wait_sec} сек"
                )

                time.sleep(wait_sec)

                continue

            try:

                main_loop()

            except Exception:

                logging.exception(
                    "Ошибка main_loop"
                )

            # основной интервал между циклами
            time.sleep(SLEEP_SECONDS)

    except Exception:

        logging.exception("КРИТИЧЕСКАЯ ОШИБКА MAIN")

    finally:

        logging.info("BOT STOPPED")
