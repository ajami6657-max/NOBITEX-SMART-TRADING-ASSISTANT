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
logging.getLogger("httpx").setLevel(logging.WARNING)  # Avoid logging token-bearing API URLs.
API_ROOT = "https://botapi.rubika.ir/v3"
TOKEN = os.getenv("RUBIKA_BOT_TOKEN", "").strip()
TIMEFRAMES = {"1": "۱ دقیقه", "5": "۵ دقیقه", "15": "۱۵ دقیقه", "60": "۱ ساعت", "240": "۴ ساعت"}


async def api_call(client: httpx.AsyncClient, method: str, payload: dict[str, Any]) -> dict:
    response = await client.post(f"{API_ROOT}/{TOKEN}/{method}", json=payload)
    response.raise_for_status()
    data = response.json()
    if data.get("status") != "OK":
        detail = data.get("status_det") or data.get("message") or data.get("error") or repr(data)
        log.warning("Rubika API rejected %s: %s", method, str(detail)[:500])
        raise RuntimeError(f"Rubika {method} failed: {str(detail)[:300]}")
    return data.get("data") or {}


async def send_text(client: httpx.AsyncClient, chat_id: str, text: str) -> None:
    # Rubika may temporarily rate-limit sendMessage. Retry with backoff,
    # but never let one failed message replay an entire getUpdates batch.
    for attempt, delay in enumerate((2, 5, 10), start=1):
        try:
            await api_call(client, "sendMessage", {"chat_id": chat_id, "text": text})
            return
        except RuntimeError as exc:
            if "TOO_REQUESTS" not in str(exc):
                raise
            if attempt == 3:
                log.warning("Rubika rate limit persisted; dropping this reply after retries.")
                return
            log.warning("Rubika rate limited sendMessage; retry %s after %ss.", attempt, delay)
            await asyncio.sleep(delay)


def extract_message(update: dict) -> tuple[str | None, str]:
    msg = update.get("new_message") or update.get("message") or {}
    if not isinstance(msg, dict):
        return None, ""
    chat_id = msg.get("chat_id") or update.get("chat_id")
    text = msg.get("text") or ""
    return (str(chat_id) if chat_id else None), str(text).strip()


def scalp_decision(result: dict) -> tuple[str, str]:
    """Conservative rule-based scalp filter; a high score alone is never an entry."""
    if result.get("status") != "ok":
        return "⏸ صبر کن", "داده معتبر کافی نیست."
    ind = result.get("indicators", {})
    score = float(result.get("score") or 0)
    rsi_value = ind.get("rsi_14")
    macd = float(ind.get("macd_histogram") or 0)
    ema_up = float(ind.get("ema_9") or 0) > float(ind.get("ema_21") or 0)
    ut = ind.get("ut_bot")
    volume = float(ind.get("volume_ratio") or 0)
    rsi_buy_ok = rsi_value is not None and 45 <= float(rsi_value) <= 70
    rsi_sell_ok = rsi_value is not None and 30 <= float(rsi_value) <= 55
    buy = score >= 80 and volume >= 0.8 and ut in ("خرید", "صعودی") and macd > 0 and ema_up and rsi_buy_ok
    sell = score <= 20 and volume >= 0.8 and ut in ("فروش", "نزولی") and macd < 0 and not ema_up and rsi_sell_ok
    if buy:
        return "🟢 شرایط خرید اسکالپ تأیید اولیه دارد", "هم‌جهتی شاخص‌ها و حجم مناسب دیده می‌شود؛ با حدضرر و اندازه موقعیت کوچک."
    if sell:
        return "🔴 فشار فروش؛ اگر دارایی داری خروج/فروش را بررسی کن", "شاخص‌ها نزولی و حجم برای تأیید مناسب است؛ فروش استقراضی پیشنهاد نشده."
    reasons = []
    if volume < 0.8:
        reasons.append(f"حجم {volume}x است و به حد تأیید ۰٫۸x نرسیده")
    if ut not in ("خرید", "صعودی") and score >= 50:
        reasons.append("UT Bot هنوز صعود را تأیید نمی‌کند")
    if macd <= 0 and score >= 50:
        reasons.append("شتاب MACD مثبت نیست")
    if not ema_up and score >= 50:
        reasons.append("EMA ۹ بالاتر از EMA ۲۱ نیست")
    if score < 80 and score > 20:
        reasons.append("امتیاز برای ورود کافی نیست")
    if not reasons:
        reasons.append("شرایط ورود/خروج هم‌زمان کامل نیست")
    return "🟡 فعلاً صبر کن؛ ورود اسکالپ تأیید نشد", "؛ ".join(reasons) + "."


async def scalp_report(symbol: str) -> str:
    """Scalp decision: 5m trigger, 15m confirmation, 1h context."""
    frames = ("5", "15", "60")
    raw = await asyncio.gather(
        *(analyse_symbol(symbol, frame) for frame in frames),
        return_exceptions=True,
    )
    results = {}
    lines = [f"⚡ بررسی اسکالپ {symbol}"]
    for frame, item in zip(frames, raw):
        if isinstance(item, Exception) or not isinstance(item, dict) or item.get("status") != "ok":
            lines.append(f"• {TIMEFRAMES[frame]}: داده معتبر موجود نیست")
            continue
        results[frame] = item
        ind = item.get("indicators", {})
        lines.append(
            f"• {TIMEFRAMES[frame]}: {item['signal']} | امتیاز {item['score']}/100"
            f" | UT {ind.get('ut_bot')} | حجم {ind.get('volume_ratio')}x"
        )
    if "5" not in results or "15" not in results:
        action = "⏸ صبر کن"
        why = "داده معتبر ۵ و ۱۵ دقیقه برای تصمیم اسکالپ کامل نیست."
    else:
        d5, why5 = scalp_decision(results["5"])
        r5, r15 = results["5"], results["15"]
        buy_confirm = d5.startswith("🟢") and r15["signal"] == "خرید احتمالی" and r15["indicators"].get("ut_bot") != "نزولی"
        sell_confirm = d5.startswith("🔴") and r15["signal"] == "فروش/خروج احتمالی" and r15["indicators"].get("ut_bot") != "صعودی"
        if buy_confirm:
            action = "🟢 خرید اسکالپ؛ تأیید اولیه ۵ و ۱۵ دقیقه"
            why = "تریگر ۵ دقیقه و روند ۱۵ دقیقه هم‌جهت‌اند. ورود پله‌ای و حدضرر ضروری است."
        elif sell_confirm:
            action = "🔴 فشار فروش؛ خروج/فروش دارایی را بررسی کن"
            why = "۵ و ۱۵ دقیقه هم‌جهت نزولی‌اند. این ربات فروش استقراضی انجام نمی‌دهد."
        else:
            action = "🟡 صبر کن؛ فعلاً وارد معامله اسکالپ نشو"
            why = why5 + " تایم‌فریم ۱۵ دقیقه تأیید کامل نداده است."
        if "60" in results:
            h = results["60"]
            if action.startswith("🟢") and (h["signal"] == "فروش/خروج احتمالی" or h["indicators"].get("ut_bot") == "نزولی"):
                action = "🟡 صبر کن؛ روند یک‌ساعته خلاف ورود است"
                why += " همچنین یک‌ساعته نزولی است."
            elif action.startswith("🔴") and (h["signal"] == "خرید احتمالی" or h["indicators"].get("ut_bot") == "صعودی"):
                action = "🟡 صبر کن؛ روند یک‌ساعته خلاف خروج است"
                why += " همچنین یک‌ساعته صعودی است."
        if all(float(results[frame].get("indicators", {}).get("volume_ratio") or 0) < 0.5
               for frame in ("5", "15", "60") if frame in results) and len(results) == 3:
            action = "🟡 بازار کم‌حجم؛ فعلاً وارد معامله نشو"
            why += " حجم هر سه تایم‌فریم کمتر از ۰٫۵ برابر میانگین است؛ سیگنال قابل اتکا نیست."
    lines += ["", "📌 تصمیم ربات: " + action, "دلیل: " + why]
    if action.startswith("🟢") and "5" in results:
        plan = results["5"].get("trade_plan")
        if plan:
            lines += ["", "سطوح محاسباتی ۵ دقیقه (فرضی):",
                      f"ورود مرجع: {plan['entry_reference']}",
                      f"حد ضرر: {plan['stop_loss']}",
                      f"هدف ۱: {plan['take_profit_1']}",
                      f"هدف ۲: {plan['take_profit_2']}"]
    lines.append("⚠️ تصمیم الگوریتمی آزمایشی است، سود تضمین نمی‌شود و جایگزین مدیریت ریسک نیست؛ سفارش خودکار ثبت نمی‌شود.")
    return "\n".join(lines)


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
    action, action_reason = scalp_decision(result)
    lines += ["", "📌 تصمیم ربات: " + action, "دلیل: " + action_reason]
    if result.get("reasons"):
        lines += ["", "دلایل:", *[f"• {reason}" for reason in result["reasons"]]]
    plan = result.get("trade_plan")
    if plan and action.startswith("🟢"):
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
    "سلام! من AjamiTraderBot هستم؛ دستیار هوشمند تحلیل بازار نوبیتکس.\n\n"
    "📚 /markets — فهرست کامل بازارها (صفحه‌بندی)\n"
    "🔎 /find BTC — جست‌وجوی نمادها\n"
    "📊 /signal BTCIRT 15 — تحلیل + بخر/بفروش/صبر کن\n"
    "⚡ /scalp BTCIRT — تصمیم اسکالپ با ۵، ۱۵ و ۶۰ دقیقه\n"
    "🧭 /confirm BTCIRT — تأیید ۵، ۱۵ و ۶۰ دقیقه\n"
    "🔍 /scan — اسکن ۱۰ بازار پرتراکنش\n"
    "🤖 /ai BTCIRT 15 — تحلیل و توضیح هوشمند\n"
    "🤖 /ai — راهنمای دستیار کوچک\n"
    "/help — راهنما\n\n"
    "تایم‌فریم‌های مجاز: 1، 5، 15، 60، 240\n"
    "دستیار کوچک، سبک و مبتنی بر قواعد تحلیل است؛ مدل زبانی ابری نیست. "
    "فقط داده عمومی را می‌خواند و سفارش ثبت نمی‌کند."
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
        all_volumes_weak = all(
            float(x.get("indicators", {}).get("volume_ratio") or 0) < 0.5
            for x in results
        )
        if all_volumes_weak:
            verdict = "بازار کم‌حجم است؛ حجم هر سه تایم‌فریم زیر ۰٫۵ برابر میانگین است و سیگنال قابل اتکا نیست. فعلاً انتظار."
        elif buy_ok and hourly.get("ut_bot") != "نزولی" and hourly_volume_ok:
            verdict = "هم‌جهتی صعودی در هر سه تایم‌فریم؛ همچنان نیازمند بررسی ریسک و کارمزد."
        elif sell_ok and hourly.get("ut_bot") != "صعودی" and hourly_volume_ok:
            verdict = "هم‌جهتی نزولی در هر سه تایم‌فریم؛ همچنان نیازمند بررسی ریسک."
        else:
            verdict = "تأیید کامل وجود ندارد؛ فعلاً وضعیت انتظار و بررسی بیشتر."
    return "\n".join(lines + ["", "نتیجه فیلتر: " + verdict,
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


async def list_markets_page(page: int = 1, page_size: int = 15) -> str:
    """List every market returned by Nobitex public stats, in stable pages."""
    stats = await get_market_stats()
    rows = []
    for key, value in stats.items():
        if key == "global" or not isinstance(value, dict) or "-" not in key:
            continue
        base, quote = key.split("-", 1)
        if not base or quote not in ("rls", "usdt"):
            continue
        symbol = base.upper() + ("IRT" if quote == "rls" else "USDT")
        rows.append((symbol, bool(value.get("isClosed"))))
    rows.sort(key=lambda x: (x[1], x[0]))
    total = len(rows)
    pages = max(1, (total + page_size - 1) // page_size)
    page = max(1, min(page, pages))
    chunk = rows[(page - 1) * page_size:page * page_size]
    lines = [f"📚 فهرست بازارهای نوبیتکس | صفحه {page}/{pages}",
             f"تعداد بازارهای دریافت‌شده: {total}", ""]
    lines.extend(f"{i + (page - 1) * page_size}. {symbol}" + (" — بسته" if closed else "")
                 for i, (symbol, closed) in enumerate(chunk, 1))
    lines += ["", f"صفحه بعد: /markets {page + 1}" if page < pages else "به آخر فهرست رسیدی."]
    lines.append("برای جست‌وجو: /find BTC")
    return "\n".join(lines)


async def find_markets(query: str) -> str:
    stats = await get_market_stats()
    needle = query.upper().replace("-", "").strip()
    if not needle:
        return "عبارت جست‌وجو را بنویس. نمونه: /find BTC"
    matches = []
    for key, value in stats.items():
        if key == "global" or not isinstance(value, dict) or "-" not in key:
            continue
        base, quote = key.split("-", 1)
        if quote not in ("rls", "usdt"):
            continue
        symbol = base.upper() + ("IRT" if quote == "rls" else "USDT")
        if needle in symbol:
            matches.append((symbol, bool(value.get("isClosed"))))
    matches.sort()
    if not matches:
        return f"نمادی شامل «{needle}» پیدا نشد."
    return f"🔎 نتیجه جست‌وجو ({len(matches)} بازار):\n" + "\n".join(
        f"• {symbol}" + (" — بسته" if closed else "") for symbol, closed in matches[:40]
    )


def mini_ai_explain(result: dict) -> str:
    if result.get("status") != "ok":
        return result.get("message", "داده کافی برای تحلیل موجود نیست.")
    ind = result.get("indicators", {})
    signal = result.get("signal", "انتظار")
    score = result.get("score", 0)
    volume = ind.get("volume_ratio", 0) or 0
    ut = ind.get("ut_bot", "نامشخص")
    if signal == "خرید احتمالی":
        headline = "نشانه‌های کوتاه‌مدت بیشتر به نفع خریداران است."
    elif signal == "فروش/خروج احتمالی":
        headline = "فشار فروش بیشتر است؛ ورود عجولانه ریسک بالایی دارد."
    else:
        headline = "نشانه‌ها هنوز هم‌جهت نیستند؛ صبر منطقی‌تر از ورود عجولانه است."
    notes = []
    rsi_value = ind.get("rsi_14")
    if rsi_value is not None:
        notes.append("RSI پایین است و می‌تواند نشانه ضعف/فروش بیش‌ازحد باشد." if rsi_value < 30
                     else "RSI بالاست و احتمال داغ‌شدن حرکت وجود دارد." if rsi_value > 70
                     else "RSI در محدوده میانی است و به‌تنهایی جهت قطعی نمی‌دهد.")
    notes.append("MACD مثبت است." if (ind.get("macd_histogram") or 0) > 0 else "MACD منفی است.")
    notes.append("میانگین‌های EMA کوتاه‌مدت صعودی‌اند." if (ind.get("ema_9") or 0) > (ind.get("ema_21") or 0)
                 else "EMA ۹ زیر EMA ۲۱ است؛ روند کوتاه‌مدت ضعیف‌تر است.")
    notes.append(f"UT Bot وضعیت {ut} دارد.")
    notes.append("حجم برای تأیید حرکت ضعیف است." if volume < 0.5 else "حجم نسبت به میانگین قابل‌قبول است.")
    action, action_reason = scalp_decision(result)
    return (f"🤖 جمع‌بندی دستیار کوچک برای {result['symbol']} ({TIMEFRAMES.get(result['timeframe'])}):\n"
            f"{headline}\nامتیاز الگوریتم: {score}/100\n"
            f"📌 تصمیم: {action}\nدلیل: {action_reason}\n"
            + "\n".join("• " + x for x in notes)
            + "\n\nاین توضیح بر اساس قواعد ثابت و داده فعلی است، نه پیش‌بینی قطعی یا مدل زبانی؛ سود تضمین نمی‌شود.")


async def mini_ai_reply(question: str) -> str:
    q = question.strip()
    low = q.lower()
    if not q:
        return ("🤖 دستیار کوچک آماده است. نمونه‌ها:\n"
                "/ai BTCIRT 15 — تحلیل و توضیح نماد\n"
                "/ai RSI — توضیح شاخص RSI\n"
                "/ai MACD — توضیح MACD\n"
                "/ai EMA — توضیح میانگین‌ها\n"
                "/ai UT — توضیح UT Bot\n"
                "/ai volume — توضیح حجم معاملات")
    definitions = [
        (("rsi", "آر اس آی"), "RSI قدرت و سرعت حرکت قیمت را در بازه اخیر می‌سنجد. زیر ۳۰ معمولاً ناحیه ضعف/اشباع فروش و بالای ۷۰ ناحیه اشباع خرید تلقی می‌شود؛ به‌تنهایی سیگنال ورود نیست."),
        (("macd", "مکدی"), "MACD رابطه میانگین‌های متحرک را می‌سنجد. مثبت‌بودن هیستوگرام از شتاب صعودی و منفی‌بودن آن از شتاب نزولی خبر می‌دهد؛ بهتر است همراه روند و حجم بررسی شود."),
        (("ema", "ایما"), "EMA میانگین متحرک با وزن بیشتر برای قیمت‌های جدید است. قرارگرفتن EMA ۹ بالای EMA ۲۱ می‌تواند نشانه برتری روند کوتاه‌مدت باشد، اما در بازار خنثی خطا می‌دهد."),
        (("ut", "یو تی"), "UT Bot در این ربات با تقریب تقاطع قیمت و حدضرر دنباله‌رو مبتنی بر ATR محاسبه می‌شود؛ پیاده‌سازی رسمی اندیکاتور نیست و باید به‌عنوان فیلتر کمکی استفاده شود."),
        (("volume", "حجم"), "نسبت حجم، حجم آخرین کندل را با میانگین ۲۰ کندل قبلی مقایسه می‌کند. حجم کم تأیید حرکت را ضعیف می‌کند؛ حجم بالا هم به‌تنهایی جهت بازار را مشخص نمی‌کند."),
    ]
    for keys, answer in definitions:
        if any(k in low for k in keys):
            return "🤖 توضیح دستیار کوچک:\n" + answer
    parts = q.split()
    if parts and len(parts[0]) <= 20 and parts[0].upper().replace("-", "").isalnum():
        symbol = parts[0].upper().replace("-", "")
        timeframe = parts[1] if len(parts) > 1 and parts[1] in TIMEFRAMES else "5"
        try:
            result = await analyse_symbol(symbol, timeframe)
            return mini_ai_explain(result)
        except Exception:
            pass
    if any(k in low for k in ("بازار", "وضعیت", "market")):
        try:
            stats = await get_market_stats()
            active = sum(1 for k, v in stats.items() if k != "global" and isinstance(v, dict)
                         and k.endswith(("-rls", "-usdt")) and not v.get("isClosed"))
            closed = sum(1 for k, v in stats.items() if k != "global" and isinstance(v, dict)
                         and k.endswith(("-rls", "-usdt")) and v.get("isClosed"))
            return f"🤖 نمای کلی: {active} بازار باز و {closed} بازار بسته در آمار عمومی نوبیتکس دریافت شد. برای فهرست کامل /markets و برای بررسی نماد /ai BTCIRT را بفرست."
        except Exception:
            return "فعلاً دریافت وضعیت بازار ممکن نیست؛ کمی بعد دوباره تلاش کن."
    return ("🤖 برای تحلیل یک نماد بنویس: /ai BTCIRT 15\n"
            "برای آموزش شاخص‌ها بنویس /ai RSI یا /ai MACD یا /ai EMA یا /ai UT یا /ai volume. "
            "من دستیار سبک مبتنی بر قواعد هستم و پاسخ آزاد مانند ChatGPT تولید نمی‌کنم.")


async def handle_text(client: httpx.AsyncClient, chat_id: str, text: str) -> None:
    command = text.split()
    if not command or command[0] in ("/start", "/help", "راهنما"):
        await send_text(client, chat_id, HELP)
        return
    if command[0] in ("/markets", "بازارها"):
        try:
            page = int(command[1]) if len(command) > 1 else 1
            await send_text(client, chat_id, await list_markets_page(page))
        except ValueError:
            await send_text(client, chat_id, "شماره صفحه باید عدد باشد. نمونه: /markets 2")
        except Exception as exc:
            log.warning("Market list failed: %s", exc)
            await send_text(client, chat_id, "دریافت فهرست بازارها ناموفق بود؛ اتصال را بررسی کن.")
        return
    if command[0] in ("/find", "جستجو"):
        try:
            await send_text(client, chat_id, await find_markets(command[1] if len(command) > 1 else ""))
        except Exception as exc:
            log.warning("Market search failed: %s", exc)
            await send_text(client, chat_id, "جست‌وجوی بازارها ناموفق بود؛ اتصال را بررسی کن.")
        return
    if command[0] in ("/ai", "/ask", "هوش"):
        question = " ".join(command[1:])
        await send_text(client, chat_id, await mini_ai_reply(question))
        return
    if command[0] in ("/scalp", "اسکالپ"):
        if len(command) < 2:
            await send_text(client, chat_id, "نماد را وارد کن. نمونه: /scalp XAUTIRT")
            return
        symbol = command[1].upper()
        await send_text(client, chat_id, f"در حال بررسی اسکالپ {symbol} در ۵، ۱۵ و ۶۰ دقیقه...")
        try:
            await send_text(client, chat_id, await scalp_report(symbol))
        except Exception as exc:
            log.warning("Scalp analysis failed: %s", exc)
            await send_text(client, chat_id, "تحلیل اسکالپ انجام نشد؛ نماد یا اتصال را بررسی کن.")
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
                    chat_id, message_text = extract_message(update)
                    if chat_id and message_text:
                        try:
                            await handle_text(client, chat_id, message_text)
                        except Exception as exc:
                            # Isolate a bad update so the remaining updates are processed
                            # and the same batch is not replayed because of one send failure.
                            log.warning("Could not process one Rubika update: %s", exc)
                offset_id = page.get("next_offset_id") or offset_id
                await asyncio.sleep(1)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Rubika polling error: %s", exc)
                await asyncio.sleep(5)
