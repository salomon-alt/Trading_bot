import logging
import time

from datetime import datetime, timezone, timedelta

from typing import Dict, Any, Optional

from data_fetch import (
    get_figi_by_ticker,
    get_candles
)

from indicators import generate_signal

from telegram_bot import send_signal

from database import save_signal

from signal_cache import is_duplicate

from tickers import (
    TICKER_GROUPS,
    get_timeframes_for_ticker
)

# =========================================================
# CONFIG V2
# =========================================================

SLEEP_SECONDS = 7200
TIMEZONE_OFFSET = 4

WORK_START_HOUR = 8
WORK_END_HOUR = 20

INTERVAL_DAYS = {
    "week": 365,
    "day": 180,
    "4h": 60,
    "1h": 14
}

TIMEFRAME_WEIGHTS = {
    "week": 0.40,
    "day": 0.30,
    "4h": 0.20,
    "1h": 0.10
}

MIN_TOTAL_SCORE = 60


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

# =========================================================
# TIME HELPERS
# =========================================================

def is_working_hours():
    now = datetime.now(timezone.utc) + timedelta(hours=TIMEZONE_OFFSET)
    return WORK_START_HOUR <= now.hour < WORK_END_HOUR


def seconds_until_work_start():
    now = datetime.now(timezone.utc) + timedelta(hours=TIMEZONE_OFFSET)
    target = now.replace(hour=WORK_START_HOUR, minute=0, second=0, microsecond=0)

    if now.hour >= WORK_END_HOUR:
        target += timedelta(days=1)

    return int((target - now).total_seconds())

# =========================================================
# SCORE ENGINE (ONLY ONE VERSION - FIXED)
# =========================================================

def calculate_total_score(signals: Dict[str, Dict[str, Any]]):
    buy = 0.0
    sell = 0.0

    for tf, w in TIMEFRAME_WEIGHTS.items():

        if tf not in signals:
            continue

        s = signals[tf]

        if s["signal"] == "BUY":
            buy += s["score"] * w

        elif s["signal"] == "SELL":
            sell += s["score"] * w

    buy = round(buy)
    sell = round(sell)

    if buy > sell:
        return {"signal": "BUY", "score": buy, "buy": buy, "sell": sell}

    elif sell > buy:
        return {"signal": "SELL", "score": sell, "buy": buy, "sell": sell}

    return {"signal": "HOLD", "score": 0, "buy": buy, "sell": sell}

def analyze_ticker(ticker: str):

    figi = get_figi_by_ticker(ticker)

    if not figi:
        logging.warning(f"{ticker}: FIGI not found")
        return None

    signals = {}

    # =====================================================
    # COLLECT ALL TIMEFRAMES
    # =====================================================

    for tf in get_timeframes_for_ticker(ticker):

        days = INTERVAL_DAYS.get(tf, 90)

        df = get_candles(figi, tf, days, ticker=ticker)

        if df is None or df.empty:
            logging.info(f"{ticker}: no data {tf}")
            return None

        signal = generate_signal(df)

        signals[tf] = signal

        logging.info(
            f"{ticker} {tf}: {signal['signal']} score={signal['score']}"
        )

    # =====================================================
    # SAFETY CHECK
    # =====================================================

    required = ["week", "day", "4h", "1h"]

    if not all(tf in signals for tf in required):
        return None

    week = signals["week"]
    day = signals["day"]

    # =====================================================
    # CORE FILTERS (V2 FIXED)
    # =====================================================

    # ❌ DAY HOLD = skip
    if day["signal"] == "HOLD":
        return None

    # ❌ weak DAY
    if day["score"] < 50:
        return None

    # ❌ WEEK is NOT filter anymore
    # only influence score later

    # =====================================================
    # CONSISTENCY CHECKS
    # =====================================================

    for tf in ["4h", "1h"]:

        if signals[tf]["signal"] != "HOLD" and signals[tf]["signal"] != day["signal"]:
            logging.info(f"{ticker}: TF mismatch {tf}")
            return None

    # =====================================================
    # TOTAL SCORE
    # =====================================================

    total = calculate_total_score(signals)

    logging.info(
        f"{ticker}: BUY={total['buy']} SELL={total['sell']} TOTAL={total['score']}"
    )

    # ❌ final alignment
    if total["signal"] != day["signal"]:
        return None

    if total["score"] < MIN_TOTAL_SCORE:
        return None

    return {
        "ticker": ticker,
        "signals": signals,
        "rating": total["score"],
        "direction": total["signal"],
        "price": day["price"]
    }

def main_loop():

    logging.info("=== V2 LOOP START ===")

    results = []

    all_tickers = []
    for group in TICKER_GROUPS.values():
        all_tickers.extend(group)

    logging.info(f"Tickers: {len(all_tickers)}")

    # =====================================================
    # SCAN
    # =====================================================

    for ticker in all_tickers:

        try:

            logging.info(f"Analyzing {ticker}")

            result = analyze_ticker(ticker)

            if result:
                results.append(result)

        except Exception as e:
            logging.exception(f"{ticker} error: {e}")

        time.sleep(1.5)

    # =====================================================
    # NO SIGNALS
    # =====================================================

    if not results:
        logging.info("No signals found")
        return

    # =====================================================
    # SORT BY STRENGTH
    # =====================================================

    results.sort(key=lambda x: x["rating"], reverse=True)

    MAX_SIGNALS = 8
    sent = 0

    # =====================================================
    # SEND SIGNALS
    # =====================================================

    for r in results:

        if sent >= MAX_SIGNALS:
            break

        ticker = r["ticker"]
        direction = r["direction"]

        if is_duplicate(ticker, "DAY", direction):
            continue

        save_signal(
            ticker=ticker,
            timeframe="DAY",
            signal=direction,
            score=r["rating"],
            price=r["price"],
            stop=None,
            take=None
        )

        send_signal(
            f"{direction} {ticker} score={r['rating']}"
        )

        logging.info(f"SENT {ticker} {direction}")

        sent += 1
        time.sleep(1)

    logging.info(f"Sent total: {sent}")
