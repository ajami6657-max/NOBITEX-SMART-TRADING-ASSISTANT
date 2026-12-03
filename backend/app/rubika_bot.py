"""Rubika Bot API polling adapter for the Nobitex analysis service.

Set RUBIKA_BOT_TOKEN as a secret environment variable. Never commit the token.
"""
from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

import httpx

from .main import analyse_symbol, get_market_stats

log = logging.getLogger("rubika-bot")
API_ROOT = "https://botapi.rubika.ir/v3"
TOKEN = os.getenv("RUBIKA_BOT_TOKEN", "").strip()
TIMEFRAMES = {"1": "۱ دقیقه", "5": "۵ دقیقه", "15": "۱۵ دقیقه", "60": "۱ ساعت", "240": "۴ ساعت"}


async def api_call(client: httpx.AsyncClient, method: str, payload: dict[str, Any]) -> dict:
    response = await client.post(f"{API_ROOT}/{TOKEN}/{method}", json=payload)
    response.raise_for_status()
    data = response.json()
    if data.get("status") != "OK":
        raise RuntimeError(f"Rubika {method} failed: {data.get('status_det', 'unknown error')}")
    return data.get("data") or {}


async def send_text(client: httpx.AsyncClient, chat_id: str, text: str) -> None:
    await api_call(client, "sendMessage", {"chat_id": chat_id, "text": text})


def extract_message(update: dict) -> tuple[str | None, str]:
    msg = update.get("new_message") or update.get("message") or {}
    if not isinstance(msg, dict):
        return None, ""
    chat_id = msg.get("chat_id") or update.get("chat_id")
    text = msg.get("text") or ""
    return (str(chat_id) if chat_id else None), str(text).strip()


def format_signal(result: dict) -> str:
    if result.get("status") != "ok":
        return f"⚠️ {result.get('message', 'داده کافی یا معتبر نیست؛ سیگنالی صادر نشد.')}"
    ind = result.get("indicators", {})
    lines = [
        f"📊 تحلیل {result['symbol']} | تایم‌فریم {TIMEFRAMES.get(result['timeframe'], result['timeframe'])}",
        f"نتیجه: {result['signal']}",
        f"امتیاز الگوریتم: {result['score']}/100",
        f"قیمت آخرین کندل: {result['last_close']}",
        "",
        f"RSI: {ind.get('rsi_14')}",
        f"MACD: {ind.get('macd_histogram')}",
        f"EMA 9 / 21 / 50: {ind.get('ema_9')} / {ind.get('ema_21')} / {ind.get('ema_50')}",
        f"UT Bot: {ind.get('ut_bot')}",
        f"حجم نسبت به میانگین: {ind.get('volume_ratio')}x",
    ]
    if result.get("reasons"):
        lines += ["", "دلایل:", *[f"• {reason}" for reason in result["reasons"]]]
    plan = result.get("trade_plan")
    if plan:
        lines += [
            "", "سطوح محاسباتی (نه توصیه قطعی):",
            f"ورود مرجع: {plan['entry_reference']}",
            f"حد ضرر: {plan['stop_loss']}",
            f"هدف ۱: {plan['take_profit_1']}",
            f"هدف ۲: {plan['take_profit_2']}",
        ]
    lines += ["", "⚠️ داده و سیگنال ممکن است دیرهنگام یا خطادار باشد؛ سود تضمین نمی‌شود. سفارش‌گذاری خودکار انجام نمی‌شود."]
    return "\n".join(lines)


HELP = (
    "سلام! من دستیار هوشمند ترید نوبیتکس هستم.\n\n"
    "دستورها:\n"
    "/signal BTCIRT — تحلیل ۵ دقیقه\n"
    "/signal BTCIRT 15 — تحلیل ۱۵ دقیقه\n"
    "/signal ETHUSDT 60 — تحلیل یک‌ساعته\n"
    "/scan — اسکن ۱۰ بازار پرتراکنش در تایم‌فریم ۵ دقیقه\n"
    "/confirm XAUTIRT — بررسی هم‌زمان ۵، ۱۵ و ۶۰ دقیقه\n"
    "/help — راهنما\n\n"
    "تایم‌فریم‌های مجاز: 1، 5، 15، 60، 240\n"
    "این ربات فقط داده عمومی بازار را تحلیل می‌کند و سفارش ثبت نمی‌کند."
)


async def confirm_symbol(symbol: str) -> str:
    """Compare 5m, 15m and 1h public-data signals; never places orders."""
    frames = ("5", "15", "60")
    raw = await asyncio.gather(
        *(analyse_symbol(symbol, frame) for frame in frames),
        return_exceptions=True,
    )
    results = []
    lines = [f"🧭 تأیید چندتایم‌فریمی {symbol}:"]
    for frame, item in zip(frames, raw):
        if isinstance(item, Exception) or item.get("status") != "ok":
            lines.append(f"• {TIMEFRAMES[frame]}: داده معتبر در دسترس نیست")
            continue
        results.append(item)
        ind = item.get("indicators", {})
        lines.append(
            f"• {TIMEFRAMES[frame]}: {item['signal']} | امتیاز {item['score']}/100"
            f" | UT {ind.get('ut_bot')} | حجم {ind.get('volume_ratio')}x"
        )
    if len(results) != 3:
        verdict = "تأیید کافی نیست؛ داده هر سه تایم‌فریم لازم است."
    else:
        buy_ok = all(x["signal"] == "خرید احتمالی" for x in results)
        sell_ok = all(x["signal"] == "فروش/خروج احتمالی" for x in results)
        hourly = results[-1]["indicators"]
        hourly_volume_ok = hourly.get("volume_ratio", 0) >= 0.5
        if buy_ok and hourly.get("ut_bot") != "نزولی" and hourly_volume_ok:
            verdict = "هم‌جهتی صعودی در هر سه تایم‌فریم؛ همچنان نیازمند بررسی ریسک و کارمزد."
        elif sell_ok and hourly.get("ut_bot") != "صعودی" and hourly_volume_ok:
            verdict = "هم‌جهتی نزولی در هر سه تایم‌فریم؛ همچنان نیازمند بررسی ریسک."
        else:
            verdict = "تأیید کامل وجود ندارد؛ فعلاً وضعیت انتظار و بررسی بیشتر."
    return "\\n".join(lines + ["", "نتیجه فیلتر: " + verdict,
        "⚠️ این فیلتر آزمایشی است؛ سیگنال قطعی یا توصیه مالی نیست."])


async def scan_top_markets() -> str:
    """One-shot public-market scan; returns candidates, never places orders."""
    stats = await get_market_stats()
    candidates = []
    for key, value in stats.items():
        if key == "global" or not isinstance(value, dict):
            continue
        if not key.endswith(("-rls", "-usdt")) or value.get("isClosed"):
            continue
        try:
            volume = float(value.get("volumeDst") or 0)
        except (TypeError, ValueError):
            volume = 0.0
        base, quote = key.split("-", 1)
        symbol = base.upper() + ("IRT" if quote == "rls" else "USDT")
        candidates.append((volume, symbol))
    candidates.sort(reverse=True)
    results = []
    for _, symbol in candidates[:10]:
        try:
            result = await analyse_symbol(symbol, "5")
            if result.get("status") == "ok" and result.get("signal") in ("خرید احتمالی", "فروش/خروج احتمالی"):
                ind = result.get("indicators", {})
                results.append(
                    f"{symbol}: {result['signal']} | امتیاز {result['score']}/100"
                    f" | RSI {ind.get('rsi_14')} | حجم {ind.get('volume_ratio')}x"
                )
        except Exception as exc:
            log.info("One-shot scan skipped for %s: %s", symbol, exc)
        await asyncio.sleep(1.2)
    if not results:
        return "🔎 اسکن ۱۰ بازار پرتراکنش انجام شد؛ فعلاً سیگنال واجد شرایطی پیدا نشد. این به معنی نبود فرصت در کل بازار نیست."
    return "🔎 نتایج اسکن بازار (۵ دقیقه):\n" + "\n".join(results) + (
        "\n\n⚠️ فقط غربالگری اولیه است؛ پیش از تصمیم، روند ۱۵ دقیقه/۱ ساعت، کارمزد و حدضرر را بررسی کن."
    )


async def handle_text(client: httpx.AsyncClient, chat_id: str, text: str) -> None:
    command = text.split()
    if not command or command[0] in ("/start", "/help", "راهنما"):
        await send_text(client, chat_id, HELP)
        return
    if command[0] in ("/scan", "اسکن"):
        await send_text(client, chat_id, "در حال اسکن ۱۰ بازار پرتراکنش نوبیتکس در تایم‌فریم ۵ دقیقه...")
        try:
            await send_text(client, chat_id, await scan_top_markets())
        except Exception as exc:
            log.warning("One-shot scan failed: %s", exc)
            await send_text(client, chat_id, "اسکن انجام نشد؛ اتصال به نوبیتکس را بررسی کن و دوباره تلاش کن.")
        return
    if command[0] in ("/confirm", "تأیید"):
        if len(command) < 2:
            await send_text(client, chat_id, "نماد را وارد کن. نمونه: /confirm XAUTIRT")
            return
        symbol = command[1].upper()
        await send_text(client, chat_id, f"در حال بررسی هم‌زمان ۵، ۱۵ و ۶۰ دقیقه برای {symbol} ...")
        try:
            await send_text(client, chat_id, await confirm_symbol(symbol))
        except Exception as exc:
            log.warning("Multi-timeframe confirmation failed: %s", exc)
            await send_text(client, chat_id, "بررسی چندتایم‌فریمی انجام نشد؛ نماد یا اتصال را بررسی کن.")
        return
    if command[0] in ("/signal", "تحلیل"):
        if len(command) < 2:
            await send_text(client, chat_id, "نماد را وارد کن. نمونه: /signal BTCIRT یا /signal BTCIRT 15")
            return
        symbol = command[1].upper()
        timeframe = command[2] if len(command) > 2 else "5"
        if timeframe not in TIMEFRAMES:
            await send_text(client, chat_id, "تایم‌فریم نامعتبر است. یکی از این‌ها را بفرست: 1، 5، 15، 60، 240")
            return
        await send_text(client, chat_id, f"در حال دریافت داده و تحلیل {symbol} ...")
        try:
            result = await analyse_symbol(symbol, timeframe)
            await send_text(client, chat_id, format_signal(result))
        except Exception as exc:
            log.warning("Signal request failed: %s", exc)
            await send_text(client, chat_id, "تحلیل انجام نشد. نماد را بررسی کن یا کمی بعد دوباره تلاش کن.")
        return
    await send_text(client, chat_id, "دستور را متوجه نشدم. برای راهنما /help را بفرست.")


async def run_rubika_bot() -> None:
    if not TOKEN:
        log.info("RUBIKA_BOT_TOKEN is not configured; Rubika polling is disabled.")
        return
    offset_id: str | None = None
    async with httpx.AsyncClient(timeout=35.0) as client:
        log.info("Rubika bot polling started.")
        while True:
            try:
                payload: dict[str, Any] = {"limit": 20}
                if offset_id:
                    payload["offset_id"] = offset_id
                page = await api_call(client, "getUpdates", payload)
                updates = page.get("updates", [])
                for update in updates:
                    if not isinstance(update, dict):
                        continue
                    chat_id, text = extract_message(update)
                    if chat_id and text:
                        await handle_text(client, chat_id, text)
                offset_id = page.get("next_offset_id") or offset_id
                await asyncio.sleep(1)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Rubika polling error: %s", exc)
                await asyncio.sleep(5)
