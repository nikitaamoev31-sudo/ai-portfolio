"""Minimal Telegram Bot API client (long polling, inline buttons)."""
from __future__ import annotations

import html
import logging
import os
import re

import requests

log = logging.getLogger("bot")
LIMIT = 4000


def _url(method):
    return f"https://api.telegram.org/bot{os.environ.get('TELEGRAM_BOT_TOKEN', '').strip()}/{method}"


def api(method, http_timeout=30, files=None, _retry=True, **params):
    try:
        if files:
            r = requests.post(_url(method), data=params, files=files, timeout=http_timeout)
        else:
            r = requests.post(_url(method), json=params, timeout=http_timeout)
        data = r.json()
        if not data.get("ok"):
            log.warning("telegram %s failed: %s", method, str(data)[:300])
        return data
    except (requests.RequestException, ValueError) as e:
        log.warning("telegram %s error: %s", method, e)
        if _retry and method != "getUpdates" and not files:   # flaky network: one more try, don't lose messages
            import time
            time.sleep(3)
            return api(method, http_timeout, files, _retry=False, **params)
        return {"ok": False, "network_error": True}


def send(chat_id, text, buttons=None, html=True, keyboard=None):
    params = {"chat_id": chat_id, "text": text[:LIMIT], "link_preview_options": {"is_disabled": True}}
    if html:
        params["parse_mode"] = "HTML"
    if buttons:
        params["reply_markup"] = {"inline_keyboard": buttons}
    elif keyboard:
        params["reply_markup"] = keyboard
    r = api("sendMessage", **params)
    if html and not r.get("ok") and "parse" in str(r.get("description", "")).lower():
        params.pop("parse_mode", None)
        params["text"] = plain(text)[:LIMIT]
        r = api("sendMessage", **params)
    return r


def send_file(chat_id, path, caption=""):
    with open(path, "rb") as f:
        return api("sendDocument", files={"document": (path.name, f)}, chat_id=chat_id, caption=caption)


def plain(html_text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", html_text))


def job_buttons(job_id, url, company="", lang="ru", search_url=None):
    import safety
    rows = [[{"text": "🔗 Открыть вакансию", "url": url}]]
    if search_url:
        rows.append([{"text": "🔎 Найти на сайте компании", "url": search_url}])
    if company and company != "—":
        rows.append([{"text": "🛡 Отзывы о компании (не платят? скам?)", "url": safety.reviews_url(company, lang)}])
    rows.append([{"text": "🤖 Откликнуться за меня", "callback_data": f"ap:{job_id}"},
                 {"text": "🎯 Подготовиться", "callback_data": f"pr:{job_id}"}])
    return rows + [[{"text": "✅ Откликнулся", "callback_data": f"a:{job_id}"},
             {"text": "❌ Пропустить", "callback_data": f"s:{job_id}"}]]


def _ago(job: dict) -> str:
    from datetime import datetime, timezone
    dt = job.get("_dt")
    if not dt:
        return "дата неизвестна"
    days = (datetime.now(timezone.utc) - dt).days
    d = dt.strftime("%d.%m")
    return f"{d} (сегодня)" if days <= 0 else f"{d} ({days} дн. назад)"


def card(job: dict, verdict: dict, review: dict) -> str:
    """Builds the card so that it always fits in one message with valid HTML."""
    e = html.escape
    company = verdict.get("company") or job.get("company") or "—"
    salary = verdict.get("salary") or job.get("salary") or "не указана"
    head = [f"<b>{e((verdict.get('role') or job['title'])[:150])}</b>",
            f"🏢 {e(company[:80])}   💰 {e(salary[:60])}",
            f"⭐ {verdict['score']}/100 · {e(job['source'])} · 📅 {_ago(job)}",
            f"💬 {e(verdict.get('reason', '')[:300])}"]
    if verdict.get("red_flags"):
        head.append(f"⚠️ {e(', '.join(verdict['red_flags'])[:250])}")
    if job.get("_direct_note"):
        head.append(e(job["_direct_note"]))
    if job.get("_safety_flags"):
        head.append(f"🛡 Безопасность: {e(', '.join(job['_safety_flags'])[:250])}")
    if review.get("fixed"):
        head.append("🧐 Проверяющий поправил письмо")
    if review.get("letter_issues"):
        head.append(f"❗ Проверь письмо: {e('; '.join(review['letter_issues'])[:250])}")
    out = "\n".join(head)
    letter = review.get("letter") or ""
    if letter:
        room, n = LIMIT - len(out) - 80, len(letter)
        while n > 0 and len(e(letter[:n])) > room:
            n -= 50
        out += "\n\n✉️ Письмо (нажми, чтобы скопировать):\n<code>" + e(letter[:max(0, n)]) + "</code>"
    return out


def get_updates(offset, timeout=25):
    """List of updates, or None when Telegram is unreachable (caller backs off)."""
    data = api("getUpdates", http_timeout=timeout + 15, offset=offset, timeout=timeout,
               allowed_updates=["message", "callback_query"])
    if data.get("ok"):
        return data.get("result", [])
    if data.get("error_code") == 409:   # another copy of the agent is running
        log.error("другой экземпляр агента уже запущен с этим токеном")
    return None
