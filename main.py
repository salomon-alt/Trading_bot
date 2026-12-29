1import argparse
import logging
import time
from datetime import datetime, timezone, timedelta

from data_fetch import get_figi_by_ticker, get_candles
from indicators import generate_signal
from database import init_db, has_recent_signal, save_signal
from telegram_bot import send_signal
from tickers import TICKER_GROUPS, get_timeframes_for_ticker


# Часовой пояс проекта: UTC+4
TIMEZONE = timezone(timedelta(hours=4))

SLEEP_SECONDS = 7200
WORK_START = 8
WORK_END = 20

MIN_TOTAL_SCORE = 60
MAX_SIGNALS_PER_SCAN = 8

TIMEFRAME_DAYS = {
    "week": 2200,
    "day": 400,
    "4h": 90,
    "1h": 90
}

TIMEFRAME_WEIGHTS = {
    "week": 0.40,
    "day": 0.30,
    "4h": 0.20,
    "1h": 0.10
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[
        logging.FileHandler("trading_bot.log", encoding="utf-8"),
        logging.StreamHandler()
    ]
)

logger = logging.getLogger(__name__)


def get_all_tickers():
    """Формирует единый список тикеров без повторений."""
    result = []

    for group in TICKER_GROUPS.values():
        result.extend(group)

    return list(dict.fromkeys(result))


def calculate_total_score(signals):
    """
    Рассчитывает средневзвешенный рейтинг только по таймфреймам,
    на которых есть направленный сигнал.

    Нейтральный WEEK не обнуляет итоговый рейтинг.
    """
    active = []

    for timeframe, signal in signals.items():
        if signal["direction"] in ("BUY", "SELL"):
            active.append(timeframe)

    if not active:
        return 0.0

    total_weight = sum(
        TIMEFRAME_WEIGHTS[tf] for tf in active
    )

    if total_weight == 0:
        return 0.0

    score = sum(
        signals[tf]["score"] * TIMEFRAME_WEIGHTS[tf]
        for tf in active
    ) / total_weight

    return round(score, 2)


def get_direction(signals):
    """Определяет общее направление по активным таймфреймам."""
    directions = [
        signal["direction"]
        for signal in signals.values()
        if signal["direction"] in ("BUY", "SELL")
    ]

    if not directions:
        return "HOLD"

    buys = directions.count("BUY")
    sells = directions.count("SELL")

    if buys > sells:
        return "BUY"

    if sells > buys:
        return "SELL"

    return "HOLD"


def analyze_ticker(ticker):
    logger.info("Анализ %s", ticker)

    figi = get_figi_by_ticker(ticker)

    if not figi:
        logger.warning("%s: FIGI не найден или неоднозначен", ticker)
        return None

    signals = {}

    for timeframe in get_timeframes_for_ticker(ticker):
        days = TIMEFRAME_DAYS.get(timeframe)

        if not days:
            continue

        df = get_candles(
            figi=figi,
            interval_key=timeframe,
            days=days,
            ticker=ticker
        )

        if df is None or len(df) < 220:
            logger.warning(
                "%s: недостаточно свечей для %s: %s",
                ticker,
                timeframe,
                0 if df is None else len(df)
            )
            continue

        signal = generate_signal(df)
        signals[timeframe] = signal

        logger.info(
            "%s | %s | %s | score=%s",
            ticker,
            timeframe,
            signal["direction"],
            signal["score"]
        )

    # Дневной таймфрейм обязателен.
    day_signal = signals.get("day")

    if not day_signal:
        return None

    if day_signal["direction"] not in ("BUY", "SELL"):
        return None

    direction = day_signal["direction"]

    # Старшие/младшие активные таймфреймы не должны противоречить
    # дневному направлению.
    for timeframe in ("week", "4h", "1h"):
        signal = signals.get(timeframe)

        if not signal:
            continue

        if (
            signal["direction"] in ("BUY", "SELL")
            and signal["direction"] != direction
        ):
            logger.info(
                "%s: конфликт направления на %s",
                ticker,
                timeframe
            )
            return None

    total_score = calculate_total_score(signals)

    if total_score < MIN_TOTAL_SCORE:
        return None

    # Для уровней риска используем дневной ATR-расчёт.
    return {
        "ticker": ticker,
        "direction": direction,
        "score": total_score,
        "price": day_signal["price"],
        "stop_loss": day_signal["stop_loss"],
        "take_profit": day_signal["take_profit"],
        "signals": signals
    }


def format_signal_message(signal):
    direction_text = (
        "ПОКУПКА" if signal["direction"] == "BUY"
        else "ПРОДАЖА"
    )

    lines = [
        f"📊 СИГНАЛ MOEX: {signal['ticker']}",
        "",
        f"Направление: {direction_text}",
        f"Итоговый рейтинг: {signal['score']:.1f}",
        f"Цена: {signal['price']}",
        f"Стоп-лосс: {signal['stop_loss']}",
        f"Тейк-профит: {signal['take_profit']}",
        "",
        "Таймфреймы:"
    ]

    for timeframe in ("week", "day", "4h", "1h"):
        item = signal["signals"].get(timeframe)

        if not item:
            lines.append(f"{timeframe}: нет данных")
            continue

        lines.append(
            f"{timeframe}: {item['direction']} "
            f"({item['score']} баллов)"
        )

    lines.extend([
        "",
        "⚠️ Сигнал для анализа. Сделки автоматически не совершаются."
    ])

    return "\n".join(lines)


def scan_market():
    logger.info("Начало сканирования рынка")

    candidates = []

    for ticker in get_all_tickers():
        try:
            result = analyze_ticker(ticker)

            if result:
                candidates.append(result)

        except Exception:
            logger.exception("Ошибка анализа тикера %s", ticker)

        # Дополнительная пауза между инструментами.
        time.sleep(1.5)

    candidates.sort(
        key=lambda item: item["score"],
        reverse=True
    )

    sent_count = 0

    for signal in candidates:
        if sent_count >= MAX_SIGNALS_PER_SCAN:
            break

        ticker = signal["ticker"]
        direction = signal["direction"]

        if has_recent_signal(
            ticker=ticker,
            timeframe="DAY",
            direction=direction,
            hours=24
        ):
            logger.info(
                "%s: повторный сигнал пропущен",
                ticker
            )
            continue

        message = format_signal_message(signal)

        try:
            sent = send_signal(message)
        except Exception:
            logger.exception(
                "%s: ошибка отправки Telegram",
                ticker
            )
            continue

        if not sent:
            logger.error(
                "%s: Telegram не подтвердил отправку",
                ticker
            )
            continue

        # Сохраняем сигнал только после успешной отправки.
        save_signal(
            ticker=ticker,
            timeframe="DAY",
            direction=direction,
            score=signal["score"],
            price=signal["price"],
            stop_loss=signal["stop_loss"],
            take_profit=signal["take_profit"]
        )

        sent_count += 1
        logger.info("%s: сигнал отправлен и сохранён", ticker)

    logger.info(
        "Сканирование завершено. Найдено: %s, отправлено: %s",
        len(candidates),
        sent_count
    )


def is_working_time():
    now = datetime.now(TIMEZONE)

    if now.weekday() >= 5:
        return False

    return WORK_START <= now.hour < WORK_END


def run_once():
    init_db()
    scan_market()


def run_forever():
    init_db()

    logger.info("Trading Bot запущен")

    while True:
        try:
            if is_working_time():
                scan_market()
            else:
                logger.info("Вне рабочего времени. Ожидание.")

        except KeyboardInterrupt:
            logger.info("Остановка пользователем")
            break

        except Exception:
            logger.exception("Критическая ошибка цикла")

        time.sleep(SLEEP_SECONDS)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="MOEX Trading Signal Bot"
    )

    parser.add_argument(
        "--once",
        action="store_true",
        help="Выполнить одно сканирование и завершить работу"
    )

    args = parser.parse_args()

    if args.once:
        run_once()
    else:
        run_forever()
