"""Public-data-only Nobitex analysis API. No order placement or account access."""
from __future__ import annotations

import asyncio
import logging
import math
import os
import time
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Query

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("nobitex-assistant")

BASE_URL = os.getenv("NOBITEX_API_BASE", "https://apiv2.nobitex.ir").rstrip("/")
SCANNER_ENABLED = os.getenv("SCANNER_ENABLED", "false").lower() == "true"
SCAN_INTERVAL = max(120, int(os.getenv("SCAN_INTERVAL_SECONDS", "300")))
MAX_SCAN_MARKETS = max(1, min(30, int(os.getenv("MAX_SCAN_MARKETS", "10"))))
TIMEFRAMES = {"1": 60, "5": 300, "15": 900, "60": 3600, "240": 14400}
HTTP_TIMEOUT = 15.0
_events: list[dict[str, Any]] = []
_last_alert: dict[str, str] = {}
_scan_task: asyncio.Task | None = None
_rubika_task: asyncio.Task | None = None


async def get_json(path: str, params: dict | None = None) -> dict:
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=HTTP_TIMEOUT) as client:
        response = await client.get(path, params=params)
        response.raise_for_status()
        data = response.json()
    if not isinstance(data, dict):
        raise ValueError("پاسخ نامعتبر از نوبیتکس")
    return data


def _f(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def ema(values: list[float], period: int) -> list[float]:
    # Return an array aligned 1:1 with the input. This is essential when
    # subtracting MACD's 12- and 26-period EMAs candle by candle.
    result = [float("nan")] * len(values)
    start = next((i for i, value in enumerate(values) if math.isfinite(value)), None)
    if start is None or len(values) - start < period:
        return result
    alpha = 2.0 / (period + 1)
    seed = sum(values[start:start + period]) / period
    seed_index = start + period - 1
    result[seed_index] = seed
    previous = seed
    for i in range(seed_index + 1, len(values)):
        value = values[i]
        if not math.isfinite(value):
            result[i] = float("nan")
            continue
        previous = value * alpha + previous * (1 - alpha)
        result[i] = previous
    return result


def rsi(values: list[float], period: int = 14) -> float | None:
    if len(values) <= period:
        return None
    changes = [values[i] - values[i - 1] for i in range(1, len(values))]
    gains = [max(x, 0.0) for x in changes]
    losses = [max(-x, 0.0) for x in changes]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(changes)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    if avg_loss == 0:
        return 100.0 if avg_gain else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


def atr(high: list[float], low: list[float], close: list[float], period: int = 10) -> list[float]:
    if len(close) < period + 1:
        return []
    tr = []
    for i in range(1, len(close)):
        tr.append(max(high[i] - low[i], abs(high[i] - close[i - 1]), abs(low[i] - close[i - 1])))
    out = [sum(tr[:period]) / period]
    for value in tr[period:]:
        out.append((out[-1] * (period - 1) + value) / period)
    return [float("nan")] * period + out


def ut_bot_state(close: list[float], atr_values: list[float], multiplier: float = 1.0) -> str:
    """ATR trailing-stop crossover approximation of the UT Bot signal."""
    if len(close) < 3 or len(atr_values) != len(close):
        return "نامشخص"
    stop = [float("nan")] * len(close)
    start = next((i for i, v in enumerate(atr_values) if v == v), None)
    if start is None:
        return "نامشخص"
    stop[start] = close[start] - multiplier * atr_values[start]
    for i in range(start + 1, len(close)):
        loss = multiplier * atr_values[i]
        prev_stop = stop[i - 1]
        prev_price = close[i - 1]
        price = close[i]
        if price > prev_stop and prev_price > prev_stop:
            stop[i] = max(prev_stop, price - loss)
        elif price < prev_stop and prev_price < prev_stop:
            stop[i] = min(prev_stop, price + loss)
        else:
            stop[i] = price - loss if price > prev_stop else price + loss
    if close[-2] <= stop[-2] and close[-1] > stop[-1]:
        return "خرید"
    if close[-2] >= stop[-2] and close[-1] < stop[-1]:
        return "فروش"
    return "صعودی" if close[-1] > stop[-1] else "نزولی"


def analyse_candles(candles: dict, symbol: str, timeframe: str) -> dict:
    if candles.get("s") != "ok":
        return {"symbol": symbol, "status": "insufficient_data", "message": "داده کندلی کافی نیست"}
    keys = ("t", "o", "h", "l", "c", "v")
    arrays = {key: candles.get(key, []) for key in keys}
    n = min((len(arrays[k]) for k in keys), default=0)
    if n < 60:
        return {"symbol": symbol, "status": "insufficient_data", "message": "برای تحلیل معتبر حداقل ۶۰ کندل لازم است"}
    close = [_f(x) for x in arrays["c"][-n:]]
    high = [_f(x) for x in arrays["h"][-n:]]
    low = [_f(x) for x in arrays["l"][-n:]]
    volume = [_f(x) for x in arrays["v"][-n:]]
    times = arrays["t"][-n:]
    if any(x <= 0 for x in close[-60:]):
        return {"symbol": symbol, "status": "insufficient_data", "message": "داده قیمت نامعتبر است"}

    seconds = TIMEFRAMES[timeframe]
    age = int(time.time()) - int(times[-1])
    if age > seconds * 3:
        return {"symbol": symbol, "status": "stale_data", "message": "آخرین کندل قدیمی است؛ سیگنال صادر نشد", "candle_age_seconds": age}

    rsi_value = rsi(close)
    e9, e21, e50 = ema(close, 9), ema(close, 21), ema(close, 50)
    m12, m26 = ema(close, 12), ema(close, 26)
    macd_line = [a - b for a, b in zip(m12, m26)]
    macd_signal = ema(macd_line, 9)
    macd_hist = macd_line[-1] - macd_signal[-1] if macd_signal else 0.0
    atr_values = atr(high, low, close, 10)
    ut_state = ut_bot_state(close, atr_values)
    avg_volume = sum(volume[-21:-1]) / 20 if len(volume) >= 21 else 0.0
    volume_ratio = volume[-1] / avg_volume if avg_volume > 0 else 0.0

    score = 50
    reasons: list[str] = []
    if rsi_value is not None:
        if rsi_value < 35:
            score += 12; reasons.append("RSI در محدوده پایین")
        elif rsi_value > 70:
            score -= 12; reasons.append("RSI در محدوده اشباع خرید")
        elif rsi_value > 50:
            score += 5
        else:
            score -= 4
    if macd_hist > 0:
        score += 12; reasons.append("شتاب MACD مثبت")
    elif macd_hist < 0:
        score -= 12; reasons.append("شتاب MACD منفی")
    if e9[-1] > e21[-1]:
        score += 10; reasons.append("EMA ۹ بالاتر از EMA ۲۱")
    else:
        score -= 10; reasons.append("EMA ۹ پایین‌تر از EMA ۲۱")
    if close[-1] > e50[-1]:
        score += 10; reasons.append("قیمت بالاتر از EMA ۵۰")
    else:
        score -= 10; reasons.append("قیمت پایین‌تر از EMA ۵۰")
    if ut_state == "خرید":
        score += 16; reasons.append("تقاطع خرید UT Bot")
    elif ut_state == "فروش":
        score -= 16; reasons.append("تقاطع فروش UT Bot")
    if volume_ratio >= 1.5:
        if close[-1] > close[-2]:
            score += 10; reasons.append("افزایش حجم همراه کندل صعودی")
        elif close[-1] < close[-2]:
            score -= 10; reasons.append("افزایش حجم همراه کندل نزولی")

    # Treat UT Bot direction and weak participation as explicit risk filters.
    # A bearish UT state must not leave a strong long score unchallenged.
    if ut_state == "صعودی":
        score += 8; reasons.append("وضعیت UT Bot صعودی")
    elif ut_state == "نزولی":
        score -= 15; reasons.append("هشدار: وضعیت UT Bot نزولی")
    if volume_ratio < 0.2:
        score -= 20; reasons.append("هشدار: حجم بسیار پایین")
    elif volume_ratio < 0.5:
        score -= 10; reasons.append("هشدار: حجم پایین‌تر از حد تأیید")
    score = max(0, min(100, score))
    signal = "خرید احتمالی" if score >= 75 else "فروش/خروج احتمالی" if score <= 25 else "انتظار"

    last_atr = atr_values[-1] if atr_values and atr_values[-1] == atr_values[-1] else 0
    plan = None
    if signal == "خرید احتمالی" and last_atr > 0:
        risk = 1.5 * last_atr
        plan = {
            "entry_reference": close[-1],
            "stop_loss": close[-1] - risk,
            "take_profit_1": close[-1] + risk * 1.2,
            "take_profit_2": close[-1] + risk * 2.0,
            "note": "سطوح محاسباتی و فرضی‌اند؛ پیش از تصمیم، کارمزد و لغزش قیمت را بررسی کنید."
        }
    return {
        "symbol": symbol, "status": "ok", "timeframe": timeframe,
        "signal": signal, "score": score, "last_close": close[-1],
        "indicators": {
            "rsi_14": round(rsi_value, 2) if rsi_value is not None else None,
            "macd_histogram": round(macd_hist, 8),
            "ema_9": round(e9[-1], 8), "ema_21": round(e21[-1], 8),
            "ema_50": round(e50[-1], 8), "ut_bot": ut_state,
            "volume_ratio": round(volume_ratio, 2)
        },
        "reasons": reasons, "trade_plan": plan,
        "candle_age_seconds": age,
        "disclaimer": "تحلیل الگوریتمی است، سود را تضمین نمی‌کند و دستور خرید یا فروش قطعی نیست."
    }


async def get_market_stats() -> dict:
    data = await get_json("/market/stats")
    if data.get("status") != "ok":
        raise ValueError("دریافت آمار بازار ناموفق بود")
    return data.get("stats", {})


async def analyse_symbol(symbol: str, timeframe: str) -> dict:
    if timeframe not in TIMEFRAMES:
        raise HTTPException(400, "تایم‌فریم پشتیبانی نمی‌شود")
    clean = symbol.upper().replace("-", "")
    if not clean.endswith(("IRT", "USDT")) or not clean[:-3 if clean.endswith("IRT") else -4].isalnum():
        raise HTTPException(400, "نماد بازار نامعتبر است؛ مانند BTCIRT یا BTCUSDT")
    now = int(time.time())
    seconds = TIMEFRAMES[timeframe]
    start = now - seconds * 350
    try:
        data = await get_json("/market/udf/history", {
            "symbol": clean, "resolution": timeframe, "from": start, "to": now
        })
        return analyse_candles(data, clean, timeframe)
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("Nobitex request failed for %s: %s", clean, exc)
        raise HTTPException(502, "دریافت داده از نوبیتکس ناموفق بود؛ اتصال یا دسترسی شبکه را بررسی کنید")


async def scan_loop() -> None:
    while True:
        try:
            stats = await get_market_stats()
            candidates = []
            for key, value in stats.items():
                if key == "global" or not isinstance(value, dict):
                    continue
                if not key.endswith(("-rls", "-usdt")) or value.get("isClosed"):
                    continue
                candidates.append((key, _f(value.get("volumeDst"))))
            candidates.sort(key=lambda x: x[1], reverse=True)
            for key, _ in candidates[:MAX_SCAN_MARKETS]:
                base, quote = key.split("-", 1)
                symbol = base.upper() + ("IRT" if quote == "rls" else "USDT")
                try:
                    result = await analyse_symbol(symbol, "5")
                    if result.get("status") == "ok" and result.get("signal") in ("خرید احتمالی", "فروش/خروج احتمالی"):
                        fingerprint = f'{result["signal"]}:{result["score"] // 5}'
                        if _last_alert.get(symbol) != fingerprint:
                            _last_alert[symbol] = fingerprint
                            _events.insert(0, {"created_at": int(time.time()), **result})
                            del _events[100:]
                    await asyncio.sleep(1.2)
                except Exception as exc:
                    log.info("Scan skipped for %s: %s", symbol, exc)
        except Exception as exc:
            log.warning("Scanner cycle failed: %s", exc)
        await asyncio.sleep(SCAN_INTERVAL)


@asynccontextmanager
async def lifespan(_: FastAPI):
    global _scan_task, _rubika_task
    if SCANNER_ENABLED:
        _scan_task = asyncio.create_task(scan_loop())
        log.info("Background scanner enabled")
    if os.getenv("RUBIKA_BOT_TOKEN", "").strip():
        # Import here to avoid a module cycle: the bot reuses analyse_symbol.
        from .rubika_bot import run_rubika_bot
        _rubika_task = asyncio.create_task(run_rubika_bot())
    yield
    for task in (_scan_task, _rubika_task):
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass


app = FastAPI(title="دستیار هوشمند ترید نوبیتکس", version="0.1.0", lifespan=lifespan)


@app.get("/health")
async def health():
    return {"status": "ok", "scanner_enabled": SCANNER_ENABLED, "service": "دستیار هوشمند ترید نوبیتکس"}


@app.get("/markets")
async def markets():
    try:
        stats = await get_market_stats()
        return {"status": "ok", "markets": stats}
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(502, f"دریافت بازار ناموفق بود: {exc}")


@app.get("/signal/{symbol}")
async def signal(symbol: str, timeframe: str = Query("5", description="1, 5, 15, 60, 240")):
    return await analyse_symbol(symbol, timeframe)


@app.get("/scanner/status")
async def scanner_status():
    return {"enabled": SCANNER_ENABLED, "interval_seconds": SCAN_INTERVAL, "max_markets_per_cycle": MAX_SCAN_MARKETS}


@app.get("/scanner/events")
async def scanner_events(limit: int = Query(20, ge=1, le=100)):
    return {"events": _events[:limit], "count": len(_events)}
