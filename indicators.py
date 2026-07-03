import logging
import traceback
import pandas as pd
import ta


# =========================================================
# EMPTY SIGNAL
# =========================================================

def empty_signal():
    return {
        "signal": "HOLD",
        "score": 0,
        "score_buy": 0,
        "score_sell": 0,
        "trend": "UNKNOWN",
        "price": 0,
        "rsi": 0,
        "adx": 0,
        "stop": None,
        "take": None,
        "reasons": []
    }


# =========================================================
# MAIN ENGINE V2
# =========================================================

def generate_signal(df: pd.DataFrame):

    try:
        if df is None or df.empty:
            return empty_signal()

        # ❗ WEEK FIX: защита от мусора
        if len(df) < 60:
            r = empty_signal()
            r["price"] = float(df["close"].iloc[-1])
            return r

        df = df.copy()

        # =====================================================
        # INDICATORS
        # =====================================================

        df["rsi"] = ta.momentum.RSIIndicator(df["close"], 14).rsi()

        df["ema20"] = ta.trend.EMAIndicator(df["close"], 20).ema_indicator()
        df["ema50"] = ta.trend.EMAIndicator(df["close"], 50).ema_indicator()

        ema_long = 200 if len(df) >= 220 else 100
        df["ema200"] = ta.trend.EMAIndicator(df["close"], ema_long).ema_indicator()

        macd = ta.trend.MACD(df["close"])
        df["macd"] = macd.macd()
        df["macd_signal"] = macd.macd_signal()
        df["macd_hist"] = macd.macd_diff()

        adx = ta.trend.ADXIndicator(df["high"], df["low"], df["close"], 14)
        df["adx"] = adx.adx()
        df["di_plus"] = adx.adx_pos()
        df["di_minus"] = adx.adx_neg()

        atr = ta.volatility.AverageTrueRange(df["high"], df["low"], df["close"], 14)
        df["atr"] = atr.average_true_range()

        bb = ta.volatility.BollingerBands(df["close"], 20, 2)
        df["bb_high"] = bb.bollinger_hband()
        df["bb_low"] = bb.bollinger_lband()
        df["bb_mid"] = bb.bollinger_mavg()

        # ✔ FIX: volume_sma (БЫЛ БАГ)
        df["volume_sma"] = df["volume"].rolling(20).mean()

        df = df.bfill().dropna()

        if len(df) < 10:
            return empty_signal()

        last = df.iloc[-1]
        prev = df.iloc[-2]

        score_buy = 0
        score_sell = 0
        buy_reasons = []
        sell_reasons = []

        trend = "SIDEWAYS"

        # =====================================================
        # TREND
        # =====================================================

        ema_up = last["ema20"] > last["ema50"] > last["ema200"]
        ema_down = last["ema20"] < last["ema50"] < last["ema200"]

        if ema_up:
            trend = "UP"
            score_buy += 30
            buy_reasons.append("EMA тренд вверх")

        elif ema_down:
            trend = "DOWN"
            score_sell += 30
            sell_reasons.append("EMA тренд вниз")

        # =====================================================
        # ADX
        # =====================================================

        if last["adx"] >= 20:

            if trend == "UP":
                score_buy += 10
            elif trend == "DOWN":
                score_sell += 10

        # =====================================================
        # DI
        # =====================================================

        if last["di_plus"] > last["di_minus"]:
            score_buy += 10
        else:
            score_sell += 10

        # =====================================================
        # MACD
        # =====================================================

        if (
            prev["macd"] < prev["macd_signal"]
            and last["macd"] > last["macd_signal"]
        ):
            score_buy += 20
            buy_reasons.append("MACD crossover")

        elif (
            prev["macd"] > prev["macd_signal"]
            and last["macd"] < last["macd_signal"]
        ):
            score_sell += 20
            sell_reasons.append("MACD down cross")

        # =====================================================
        # RSI
        # =====================================================

        if trend == "UP":
            if 45 <= last["rsi"] <= 65:
                score_buy += 10
            elif last["rsi"] > 75:
                score_sell += 10

        elif trend == "DOWN":
            if 35 <= last["rsi"] <= 55:
                score_sell += 10
            elif last["rsi"] < 30:
                score_buy += 10

        # =====================================================
        # BOLLINGER
        # =====================================================

        if last["close"] > last["bb_high"]:
            score_sell += 10

        elif last["close"] < last["bb_low"]:
            score_buy += 10

        # =====================================================
        # VOLUME FIX
        # =====================================================

        if last["volume_sma"] > 0:

            ratio = last["volume"] / last["volume_sma"]

            if ratio > 1.5:
                if trend == "UP":
                    score_buy += 10
                elif trend == "DOWN":
                    score_sell += 10

        # =====================================================
        # MOMENTUM
        # =====================================================

        momentum = (
            last["close"] - df["close"].iloc[-5]
        ) / df["close"].iloc[-5] * 100

        if momentum > 2:
            score_buy += 10

        elif momentum < -2:
            score_sell += 10

        # =====================================================
        # FINAL SIGNAL
        # =====================================================

        threshold = 60  # V2 FIX (было 70)

        signal = "HOLD"
        reasons = []

        if score_buy >= threshold and score_buy > score_sell:
            signal = "BUY"
            reasons = buy_reasons

        elif score_sell >= threshold and score_sell > score_buy:
            signal = "SELL"
            reasons = sell_reasons

        stop = None
        take = None

        if signal == "BUY":
            stop = last["close"] - last["atr"] * 2
            take = last["close"] + last["atr"] * 4

        elif signal == "SELL":
            stop = last["close"] + last["atr"] * 2
            take = last["close"] - last["atr"] * 4

        return {
            "signal": signal,
            "score": int(max(score_buy, score_sell)),
            "score_buy": int(score_buy),
            "score_sell": int(score_sell),
            "trend": trend,
            "price": round(float(last["close"]), 2),
            "rsi": round(float(last["rsi"]), 2),
            "adx": round(float(last["adx"]), 2),
            "stop": round(stop, 2) if stop else None,
            "take": round(take, 2) if take else None,
            "reasons": reasons
        }

    except Exception as e:
        logging.error(f"indicator error: {e}")
        logging.error(traceback.format_exc())
        return empty_signal()
