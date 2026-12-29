import pandas as pd
import numpy as np


MIN_HISTORY = 220


def _rsi(series, period=14):
    delta = series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)

    avg_gain = gain.ewm(
        alpha=1 / period, min_periods=period, adjust=False
    ).mean()

    avg_loss = loss.ewm(
        alpha=1 / period, min_periods=period, adjust=False
    ).mean()

    rs = avg_gain / avg_loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def _calculate_adx(df, period=14):
    high = df["high"]
    low = df["low"]
    close = df["close"]

    plus_dm = high.diff()
    minus_dm = -low.diff()

    plus_dm = plus_dm.where(
        (plus_dm > minus_dm) & (plus_dm > 0), 0
    )
    minus_dm = minus_dm.where(
        (minus_dm > plus_dm) & (minus_dm > 0), 0
    )

    previous_close = close.shift(1)

    tr = pd.concat([
        high - low,
        (high - previous_close).abs(),
        (low - previous_close).abs()
    ], axis=1).max(axis=1)

    atr = tr.ewm(
        alpha=1 / period, min_periods=period, adjust=False
    ).mean()

    plus_di = 100 * plus_dm.ewm(
        alpha=1 / period, min_periods=period, adjust=False
    ).mean() / atr.replace(0, np.nan)

    minus_di = 100 * minus_dm.ewm(
        alpha=1 / period, min_periods=period, adjust=False
    ).mean() / atr.replace(0, np.nan)

    dx = (
        100 * (plus_di - minus_di).abs()
        / (plus_di + minus_di).replace(0, np.nan)
    )

    adx = dx.ewm(
        alpha=1 / period, min_periods=period, adjust=False
    ).mean()

    return adx, plus_di, minus_di, atr


def generate_signal(data):
    result = {
        "direction": "HOLD",
        "score": 0,
        "price": None,
        "stop_loss": None,
        "take_profit": None,
        "reason": "Недостаточно данных"
    }

    try:
        if data is None or len(data) < MIN_HISTORY:
            return result

        df = data.copy()
        df.columns = [str(c).lower() for c in df.columns]

        required = {"open", "high", "low", "close", "volume"}
        if not required.issubset(df.columns):
            result["reason"] = "В данных отсутствуют необходимые столбцы"
            return result

        for col in required:
            df[col] = pd.to_numeric(df[col], errors="coerce")

        df = df.sort_index()
        df = df.dropna(subset=list(required))

        if len(df) < MIN_HISTORY:
            return result

        close = df["close"]

        df["ema20"] = close.ewm(span=20, adjust=False).mean()
        df["ema50"] = close.ewm(span=50, adjust=False).mean()
        df["ema200"] = close.ewm(span=200, adjust=False).mean()

        df["rsi"] = _rsi(close)

        ema12 = close.ewm(span=12, adjust=False).mean()
        ema26 = close.ewm(span=26, adjust=False).mean()
        df["macd"] = ema12 - ema26
        df["macd_signal"] = df["macd"].ewm(
            span=9, adjust=False
        ).mean()

        (
            df["adx"],
            df["plus_di"],
            df["minus_di"],
            df["atr"]
        ) = _calculate_adx(df)

        df["bb_mid"] = close.rolling(20).mean()
        bb_std = close.rolling(20).std()
        df["bb_upper"] = df["bb_mid"] + 2 * bb_std
        df["bb_lower"] = df["bb_mid"] - 2 * bb_std

        df["volume_sma"] = df["volume"].rolling(20).mean()

        # Используем только последнюю строку с рассчитанными индикаторами.
        df = df.replace([np.inf, -np.inf], np.nan).dropna()

        if df.empty:
            return result

        last = df.iloc[-1]
        previous = df.iloc[-2]

        price = float(last["close"])
        atr = float(last["atr"])

        if price <= 0 or atr <= 0:
            result["reason"] = "Некорректная цена или ATR"
            return result

        buy_score = 0
        sell_score = 0

        if last["ema50"] > last["ema200"]:
            buy_score += 30
        elif last["ema50"] < last["ema200"]:
            sell_score += 30

        if last["adx"] >= 20:
            if last["plus_di"] > last["minus_di"]:
                buy_score += 10
            elif last["minus_di"] > last["plus_di"]:
                sell_score += 10

        if (
            last["macd"] > last["macd_signal"]
            and previous["macd"] <= previous["macd_signal"]
        ):
            buy_score += 20

        if (
            last["macd"] < last["macd_signal"]
            and previous["macd"] >= previous["macd_signal"]
        ):
            sell_score += 20

        if 50 < last["rsi"] < 70:
            buy_score += 10
        elif 30 < last["rsi"] < 50:
            sell_score += 10

        if price > last["bb_mid"]:
            buy_score += 10
        elif price < last["bb_mid"]:
            sell_score += 10

        if last["volume"] > last["volume_sma"]:
            if price > last["bb_mid"]:
                buy_score += 10
            elif price < last["bb_mid"]:
                sell_score += 10

        if price > last["ema20"] > last["ema50"]:
            buy_score += 10
        elif price < last["ema20"] < last["ema50"]:
            sell_score += 10

        if buy_score >= 60 and buy_score > sell_score:
            direction = "BUY"
            score = buy_score
            stop = price - 2 * atr
            take = price + 4 * atr

        elif sell_score >= 60 and sell_score > buy_score:
            direction = "SELL"
            score = sell_score
            stop = price + 2 * atr
            take = price - 4 * atr

        else:
            direction = "HOLD"
            score = max(buy_score, sell_score)
            stop = None
            take = None

        return {
            "direction": direction,
            "score": int(score),
            "price": round(price, 4),
            "stop_loss": round(stop, 4) if stop is not None else None,
            "take_profit": round(take, 4) if take is not None else None,
            "reason": (
                f"BUY={buy_score}, SELL={sell_score}, "
                f"RSI={last['rsi']:.1f}, ADX={last['adx']:.1f}"
            )
        }

    except Exception as exc:
        result["reason"] = f"Ошибка индикаторов: {exc}"
        return result
