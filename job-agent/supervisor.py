"""Supervisor: watches the other agents. No LLM - plain checks, so it never burns quota.

- after every scan: per-source counts, crashes, Gemini errors/quota, review rejections
- alerts in Telegram only when something is wrong; the same alert at most once per ALERT_COOLDOWN
- startup self-check (/health shows the same report)
"""
from __future__ import annotations

import json
import logging
import time

import db
import llm
import settings

log = logging.getLogger("supervisor")
ALERT_COOLDOWN = 12 * 3600


class RunReport:
    def __init__(self):
        self.started = time.time()
        self.sources: dict = {}
        self.counts = {"collected": 0, "new": 0, "filtered": 0, "screened": 0, "sent": 0,
                       "review_rejected": 0, "letters_fixed": 0, "errors": 0}
        self.problems: list[tuple[str, str]] = []   # (alert_key, message)
        self.quota_hit = False

    def problem(self, key: str, msg: str):
        log.warning("problem %s: %s", key, msg)
        self.problems.append((key, msg))

    def summary(self) -> str:
        c = self.counts
        s = (f"Скан: собрано {c['collected']}, новых {c['new']}, отсеяно фильтром {c['filtered']}, "
             f"оценено {c['screened']}, проверяющий отклонил {c['review_rejected']}, "
             f"исправил писем {c['letters_fixed']}, отправлено {c['sent']}")
        if self.quota_hit:
            s += ". Дневной лимит всех моделей Gemini исчерпан, остальное оценю в следующем скане"
        return s + "."


def after_scan(con, rep: RunReport) -> list[str]:
    """Analyse a finished run, persist history, return alert texts that should be sent now."""
    hist = json.loads(db.kv_get(con, "source_history", "{}"))
    for name, n in rep.sources.items():
        seq = (hist.get(name, []) + [n])[-3:]
        hist[name] = seq
        if n == -1:
            rep.problem(f"src:{name}", f"Источник {name} упал с ошибкой — подробности в data/agent.log")
        elif len(seq) >= 2 and all(x == 0 for x in seq[-2:]):
            rep.problem(f"src0:{name}", f"Источник {name} два скана подряд не отдаёт вакансий: "
                                        f"проверь адреса в settings.py")
    db.kv_set(con, "source_history", json.dumps(hist))
    if rep.counts["screened"] and rep.counts["errors"] > rep.counts["screened"] // 2:
        rep.problem("llm_errors", f"Gemini часто не отвечает ({rep.counts['errors']} ошибок за скан)")
    if rep.quota_hit:
        rep.problem("quota", "Все бесплатные модели Gemini исчерпали дневной лимит. Агент продолжит после сброса "
                             "(около 11:00 по Тбилиси).")
    db.kv_set(con, "last_report", json.dumps({"at": time.time(), "sources": rep.sources, "counts": rep.counts,
                                              "duration": round(time.time() - rep.started)}))
    return due_alerts(con, rep.problems)


def due_alerts(con, problems) -> list[str]:
    sent = json.loads(db.kv_get(con, "alerts_sent", "{}"))
    now, out = time.time(), []
    for key, msg in problems:
        if now - sent.get(key, 0) > ALERT_COOLDOWN:
            sent[key] = now
            out.append("🛠 " + msg)
    db.kv_set(con, "alerts_sent", json.dumps(sent))
    return out


def watchdog(con) -> list[str]:
    """Called from the main loop: alerts if scans stopped happening."""
    last = float(db.kv_get(con, "last_scan_done", 0) or 0)
    started = float(db.kv_get(con, "started_at", time.time()))
    ref = last or started
    if time.time() - ref > settings.SCAN_INTERVAL_HOURS * 3600 * 2 + 1800:
        return due_alerts(con, [("stalled", "Сканы не выполняются дольше обычного — проверь data/agent.log")])
    return []


def health(con) -> str:
    lines = []
    try:
        lines.append(f"✅ Gemini работает, модель: {llm.check()}")
        used = llm.last_used()
        if used:
            lines.append("Модели агентов: " + ", ".join(f"{k}: {v}" for k, v in used.items()))
    except llm.QuotaExhausted:
        lines.append("⚠️ Gemini: дневной лимит исчерпан")
    except Exception as e:
        lines.append(f"❌ Gemini: {e}")
    rep = json.loads(db.kv_get(con, "last_report", "{}") or "{}")
    if rep:
        ago = round((time.time() - rep["at"]) / 60)
        lines.append(f"Последний скан {ago} мин назад, длился {rep.get('duration', '?')} с")
        for name, n in rep.get("sources", {}).items():
            lines.append(f"{'❌' if n == -1 else '⚠️' if n == 0 else '✅'} {name}: "
                         f"{'ошибка' if n == -1 else str(n) + ' вакансий'}")
        c = rep.get("counts", {})
        lines.append(f"Оценено {c.get('screened', 0)}, отправлено {c.get('sent', 0)}, "
                     f"отклонено проверяющим {c.get('review_rejected', 0)}")
    else:
        lines.append("Сканов ещё не было")
    import mailman
    if mailman.configured():
        ok = float(db.kv_get(con, "last_mail_ok", 0) or 0)
        lines.append(f"📬 Почтальон: последняя проверка {round((time.time() - ok) / 60)} мин назад" if ok
                     else "📬 Почтальон: включён, проверок ещё не было")
    else:
        lines.append("📭 Почтальон выключен (нет GMAIL_APP_PASSWORD в .env)")
    return "\n".join(lines)
