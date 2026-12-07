"""Orchestrator. Runs the team of agents and the Telegram bot.

  Collector -> rule filter -> Screener (LLM) -> Writer (LLM) -> Reviewer (LLM + rules, fixes) -> Telegram card
                                    Supervisor watches every step and alerts on problems

Run:  ./start.sh            bot + scan every N hours
      ./start.sh --once     one scan, then exit
      ./start.sh --dry      one scan into a separate test DB, cards printed to the console, no Telegram
      ./start.sh --check    only check keys, model and sources
"""
from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

import bot
import collector
import db
import applier as applier_mod
import filters
import finder
import llm
import mailman
import responder as responder_mod
import reviewer
import screener
import settings
import supervisor
import writer

ROOT = Path(__file__).parent
(ROOT / "data").mkdir(exist_ok=True)
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    handlers=[logging.StreamHandler(),
              RotatingFileHandler(ROOT / "data" / "agent.log", maxBytes=2_000_000, backupCount=2,
                                  encoding="utf-8")])
logging.getLogger("urllib3").setLevel(logging.WARNING)
log = logging.getLogger("agent")
scan_lock = threading.Lock()
APPLIER = None   # created in main() for the live bot only
STOP_BTN, GO_BTN = "⏹ Стоп", "▶️ Старт"
KEYBOARD = {"keyboard": [[{"text": STOP_BTN}, {"text": GO_BTN}]], "resize_keyboard": True, "is_persistent": True}
LAUNCHD_LABEL = "com.jobagent"


def paused(con=None) -> bool:
    """⏹ Стоп: everything (scans, mail, auto-apply, raising resumes) waits until ▶️ Старт."""
    c = con or db.connect()
    try:
        return db.kv_get(c, "paused") == "1"
    finally:
        if con is None:
            c.close()


def _on_signal(*_):
    print("\nОстановлено.")
    (ROOT / "data" / "agent.pid").unlink(missing_ok=True)
    os._exit(0)          # exit code 0 -> launchd does not restart it


def shutdown(code=0):
    """Full exit: no restart by launchd, browser closed together with the process."""
    try:
        (ROOT / "data" / "agent.pid").unlink(missing_ok=True)
    except Exception:
        pass
    if code == 0 and sys.platform == "darwin":
        uid = os.getuid()
        if subprocess.run(["launchctl", "print", f"gui/{uid}/{LAUNCHD_LABEL}"],
                          capture_output=True).returncode == 0:
            subprocess.Popen(["launchctl", "bootout", f"gui/{uid}/{LAUNCHD_LABEL}"], start_new_session=True)
            time.sleep(5)          # bootout kills us; this is only a fallback
    os._exit(code)
RESPONDER = None


def queue_apply(con, job_id, url, letter, title, lang, auto=False):
    """Hands a vacancy to the Applier (browser on this Mac). Returns a text for the user or None."""
    if APPLIER is None:
        return "Автоотклик работает только в режиме бота."
    if paused(con):
        return "⏹ Агент на стопе. Нажми ▶️ Старт."
    if auto:
        day = time.strftime("%Y-%m-%d")
        done = int(db.kv_get(con, f"auto_applied:{day}", 0) or 0)
        pending = con.execute("SELECT COUNT(*) FROM jobs WHERE status='applying'").fetchone()[0]
        if done + pending >= settings.AUTO_APPLY_DAILY_LIMIT:
            return None
    cur = con.execute("UPDATE jobs SET status='applying' WHERE id=? AND status NOT IN ('applying','applied')",
                      (job_id,))
    con.commit()
    if cur.rowcount != 1:
        return "Уже откликаюсь / откликнулся"
    if auto:
        db.kv_set(con, f"auto_job:{job_id}", 1)
    APPLIER.submit(job_id, url, letter or "", title, lang)
    return "🤖 Откликаюсь, это займёт пару минут…"


def apply_done(job_id, status, note):
    con = db.connect()
    try:
        cid = chat_id(con)
        job = db.get(con, job_id)
        name = f"{(job['company'] or '').strip()} — {job['title']}" if job else str(job_id)
        if status == "applied":
            db.update(con, job_id, status="applied", applied_at=time.time())
            if db.kv_get(con, f"auto_job:{job_id}"):
                day = time.strftime("%Y-%m-%d")
                db.kv_set(con, f"auto_applied:{day}", int(db.kv_get(con, f"auto_applied:{day}", 0) or 0) + 1)
            text = f"✅ Откликнулся: {name}\n({note})"
        elif status == "need_you":
            db.update(con, job_id, status="sent")
            text = f"✋ Нужна твоя помощь: {name}\n{note}\nВкладка открыта в окне агента на Mac."
        else:
            db.update(con, job_id, status="sent")
            text = f"❌ Не смог откликнуться: {name}\n{note}"
        db.export_csv(con)
        responder_mod.event({"applied": "applied", "need_you": "need_you"}.get(status, "apply_failed"),
                            f"{name}: {note}" if status != "applied" else name, job_id)
        if cid:
            bot.send(cid, text, html=False)
    finally:
        con.close()


def load_env():
    env = ROOT / ".env"
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            v = v.strip()
            if v[:1] in ("'", '"') and v[0] in v[1:]:
                v = v[1:v.index(v[0], 1)]
            else:
                v = v.split(" #", 1)[0].strip()
            if v:
                os.environ.setdefault(k.strip(), v)


def chat_id(con):
    return os.environ.get("TELEGRAM_CHAT_ID") or db.kv_get(con, "chat_id")


def notify(cid, text, dry):
    if dry or not cid:
        print("\n" + text)
    else:
        bot.send(cid, text)


def prepare(con, rep, j) -> bool:
    """Fetch the full hh.ru text and re-run the rule filter. False -> vacancy dropped."""
    if j["source"] == "hh.ru" and not j.get("text"):
        j["text"] = collector.hh_details(j["url"])
        if len((j["text"] or "").strip()) < 80:       # hh didn't give the text (block/captcha): retry next scan
            rep.counts["errors"] += 1
            return False
        why = filters.reject_reason(j)
        if why:
            db.add_job(con, j, status="filtered", reason=why)
            rep.counts["filtered"] += 1
            return False
    return True


def process(con, rep, j, cid, dry, verdict=None):
    """One vacancy through screener -> writer -> reviewer. Returns False to stop the run."""
    if verdict is None and not prepare(con, rep, j):
        return True
    try:
        verdict = verdict or screener.screen(j)
    except llm.QuotaExhausted:
        rep.quota_hit = True
        return False
    except llm.LLMError as e:
        rep.problem("llm_fatal", f"Gemini отказал: {e}. Проверь GEMINI_API_KEY в .env")
        return False
    if not verdict:
        rep.counts["errors"] += 1
        rep.llm_fails = getattr(rep, "llm_fails", 0) + 1
        if rep.llm_fails >= 3:          # Gemini is overloaded: stop now, these vacancies are retried next scan
            rep.problem("llm_busy", "Gemini перегружен (503), часть вакансий оценю в следующем скане.")
            return False
        return True
    rep.llm_fails = 0
    rep.counts["screened"] += 1
    job_id = db.add_job(con, j)
    if not job_id:
        return True
    db.update(con, job_id, score=verdict["score"], reason=verdict["reason"],
              red_flags=", ".join(verdict["red_flags"]), company=verdict["company"] or j.get("company", ""))
    if not verdict["apply"]:
        db.update(con, job_id, status="low")
        return True

    time.sleep(settings.GEMINI_PAUSE_SEC)
    draft = ""
    try:
        draft = writer.write(j, verdict)
        time.sleep(settings.GEMINI_PAUSE_SEC)
        rev = reviewer.review(j, verdict, draft)
    except llm.QuotaExhausted:
        rep.quota_hit = True
        if not draft:   # nothing written yet: forget this vacancy so the next scan handles it fully
            con.execute("DELETE FROM jobs WHERE id=?", (job_id,))
            con.commit()
            return False
        rev = {"approved": True, "decision_issues": [], "letter": draft,
               "letter_issues": reviewer.rule_issues(draft, j, verdict["vacancy_language"]), "fixed": False}
    except llm.LLMError as e:
        rep.problem("llm_fatal", f"Gemini отказал: {e}")
        return False
    if not rev["approved"]:
        rep.counts["review_rejected"] += 1
        db.update(con, job_id, status="rejected",
                  reason=verdict["reason"] + " | Проверяющий: " + "; ".join(rev["decision_issues"]))
        return not rep.quota_hit
    rep.counts["letters_fixed"] += int(rev["fixed"])
    company = verdict["company"] or j.get("company", "")
    if finder.is_paid(j):
        found = finder.resolve(j, company)
        j["_paid_source_url"] = j["url"]
        if found["direct"]:
            j["url"] = found["direct"]
            j["_direct_note"] = f"✅ Нашёл эту вакансию на сайте компании ({found['ats']}) — откликайся там, бесплатно"
        else:
            j["_direct_note"] = "🔎 Платная площадка: прямую ссылку не нашёл, жми «Найти на сайте компании»"
            j["_search_url"] = found["search"]
    db.update(con, job_id, letter=rev["letter"], status="sent")
    msg = bot.card(j, verdict, rev)
    if dry or not cid:
        print("\n" + "=" * 60 + "\n" + bot.plain(msg) + f"\n{j['url']}")
    else:
        db.kv_set(con, f"apply:{job_id}", __import__("json").dumps(
            {"url": j["url"], "title": j["title"], "lang": verdict["vacancy_language"]}, ensure_ascii=False))
        r = bot.send(cid, msg, bot.job_buttons(job_id, j["url"], company, verdict["vacancy_language"], j.get("_search_url")))
        if not r.get("ok"):
            bot.send(cid, bot.plain(msg), bot.job_buttons(job_id, j["url"], company, verdict["vacancy_language"], j.get("_search_url")), html=False)
    rep.counts["sent"] += 1
    if not dry and cid and settings.AUTO_APPLY and verdict["score"] >= settings.AUTO_APPLY_MIN_SCORE:
        queue_apply(con, job_id, j["url"], rev["letter"], j["title"], verdict["vacancy_language"], auto=True)
    return not rep.quota_hit


def run_scan(dry=False):
    if not scan_lock.acquire(blocking=False):
        return "Скан уже идёт."
    con = db.connect(dry=dry)
    # rows left half-done by an interrupted run (crash, Mac went to sleep, restart) are retried
    con.execute("DELETE FROM jobs WHERE status IN ('new','error')")
    con.commit()
    rep = supervisor.RunReport()
    cid = None if dry else chat_id(con)
    try:
        jobs = collector.collect_all(rep.sources)
        jobs.sort(key=lambda j: j["_dt"].timestamp() if j.get("_dt") else 0, reverse=True)
        rep.counts["collected"] = len(jobs)
        fresh, seen = [], set()
        for j in jobs:
            key = db.dedup_key(j)
            if key in seen or db.is_known(con, j["url"], key):
                continue
            seen.add(key)
            rep.counts["new"] += 1
            why = filters.reject_reason(j)
            if why:
                db.add_job(con, j, status="filtered", reason=why)
                rep.counts["filtered"] += 1
            else:
                fresh.append(j)
        batch = fresh[: settings.MAX_SCORED_PER_RUN]
        if batch and cid and not dry:
            bot.send(cid, f"🔎 {len(batch)} новых вакансий прошли базовый фильтр, проверяю их на соответствие "
                          f"(примерно {max(1, len(batch) // 6)} мин). Пришлю только те, что наберут {settings.MIN_SCORE}+.", html=False)
        stop = False
        for start in range(0, len(batch), settings.SCREEN_BATCH):
            if paused(con):
                log.info("scan stopped by user")
                break
            chunk = [j for j in batch[start:start + settings.SCREEN_BATCH] if prepare(con, rep, j)]
            if not chunk:
                continue
            try:
                verdicts = screener.screen_batch(chunk)
            except llm.QuotaExhausted:
                rep.quota_hit = True
                break
            except llm.LLMError as e:
                rep.problem("llm_fatal", f"Gemini отказал: {e}. Проверь GEMINI_API_KEY в .env")
                break
            if not verdicts:
                rep.counts["errors"] += len(chunk)
                rep.llm_fails = getattr(rep, "llm_fails", 0) + 1
                if rep.llm_fails >= 2:
                    rep.problem("llm_busy", "Gemini перегружен (503), остальные вакансии оценю в следующем скане.")
                    break
                continue
            rep.llm_fails = 0
            for i, j in enumerate(chunk):
                if i not in verdicts:       # model skipped it: not saved, retried next scan
                    continue
                if paused(con):
                    stop = True
                    break
                try:
                    if not process(con, rep, j, cid, dry, verdicts[i]):
                        stop = True
                        break
                except Exception as e:  # never let one vacancy kill the run
                    rep.counts["errors"] += 1
                    log.exception("vacancy failed %s: %s", j.get("url"), e)
            if stop:
                break
            time.sleep(settings.GEMINI_PAUSE_SEC)
        summary = rep.summary()
        log.info(summary)
        alerts = supervisor.after_scan(con, rep)
        db.kv_set(con, "last_scan_done", time.time())
        if not dry and any(k == "llm_busy" for k, _ in rep.problems):   # Gemini busy -> retry in 30 min, not 3 h
            db.kv_set(con, "last_scan", time.time() - settings.SCAN_INTERVAL_HOURS * 3600 + 1800)
        if rep.counts["sent"] or dry:
            notify(cid, summary, dry)
        elif batch and cid and not dry and rep.counts["screened"] == 0:
            bot.send(cid, f"⏳ Gemini сейчас не отвечает (перегрузка у Google). {len(batch)} вакансий ждут оценки — "
                          f"повторю скан через 30 минут.", html=False)
        elif batch and cid:
            urls = [j["url"] for j in batch]
            q = ",".join("?" * len(urls))
            best = con.execute(f"SELECT title, score, url FROM jobs WHERE url IN ({q}) AND score IS NOT NULL "
                               f"ORDER BY score DESC LIMIT 3", urls).fetchall()
            lines = [f"🤷 Оценил {rep.counts['screened']} из {len(batch)}: ни одна не набрала {settings.MIN_SCORE}+, "
                     f"карточек нет."]
            if rep.quota_hit:
                lines.append("Лимит Gemini исчерпан — остальные оценю в следующем скане.")
            if best:
                lines.append("Ближе всего были:")
                lines += [f"• {b['title'][:90]} — {b['score']}/100\n  {b['url']}" for b in best]
            bot.send(cid, "\n".join(lines), html=False)
        for a in alerts:
            notify(cid, a, dry)
        return summary
    except Exception as e:
        log.exception("scan crashed: %s", e)
        for a in supervisor.due_alerts(con, [("crash", f"Скан упал: {e}")]):
            notify(cid, a, dry)
        return f"Скан упал: {e}"
    finally:
        con.close()
        scan_lock.release()


mail_lock = threading.Lock()


def run_mail(manual=False):
    if not mail_lock.acquire(blocking=False):
        return
    con = db.connect()
    cid = chat_id(con)
    try:
        if not mailman.configured():
            if manual:
                bot.send(cid, "Почтальон выключен: добавь GMAIL_ADDRESS и GMAIL_APP_PASSWORD в .env и перезапусти агента.",
                         html=False)
            return
        msgs = mailman.check_mail(con, RESPONDER)
        for m in msgs:
            bot.send(cid, m)
        for _, m in mailman.due_followups(con):
            bot.send(cid, m)
        if msgs:
            db.export_csv(con)
        if manual and not msgs:
            bot.send(cid, "📭 Новых ответов от работодателей нет.", html=False)
        db.kv_set(con, "last_mail_ok", time.time())
    except mailman.MailAuthError as e:
        log.error("gmail login failed: %s", e)
        for a in supervisor.due_alerts(con, [("mail_auth", "Почтальон не может войти в Gmail: проверь GMAIL_ADDRESS "
                                                           "и пароль приложения в .env")]):
            bot.send(cid, a, html=False)
    except llm.QuotaExhausted:
        log.warning("mail: gemini quota")
    except Exception as e:
        log.exception("mail check failed: %s", e)
        for a in supervisor.due_alerts(con, [("mail_err", f"Почтальон упал: {e}")]):
            bot.send(cid, a, html=False)
    finally:
        con.close()
        mail_lock.release()


HELP = ("⏹ Стоп — остановить всё (скан, отклики, почту)\n▶️ Старт — продолжить\n/off — выключить агента полностью\n/run — найти вакансии сейчас\n/login — войти в hh.ru в окне автоотклика\n/mail — проверить ответы работодателей в почте\n/report — отчёт за сегодня\n/raise — поднять резюме на hh\n/retry — повторить отклики, где была нужна помощь\n/restart — перезапустить агента\n/health — состояние агентов и источников\n/stats — статистика\n"
        "/tracker — таблица откликов (CSV)\n/help — команды\n\nАвтоскан каждые {h} ч.")


def handle(con, upd):
    cid = chat_id(con)
    if "callback_query" in upd:
        q = upd["callback_query"]
        msg = q.get("message") or {}
        if not cid or str(msg.get("chat", {}).get("id")) != str(cid):
            return
        action, _, jid = (q.get("data") or "").partition(":")
        if action == "pr" and jid.isdigit() and RESPONDER:
            RESPONDER.prepare_interview(int(jid))
            bot.api("answerCallbackQuery", callback_query_id=q["id"], text="Готовлю шпаргалку, пришлю файлом")
            return
        if action == "ap" and jid.isdigit():
            import json
            info = json.loads(db.kv_get(con, f"apply:{jid}", "{}") or "{}")
            job = db.get(con, int(jid))
            if not job:
                return
            if job["status"] in ("applied", "applying"):
                bot.api("answerCallbackQuery", callback_query_id=q["id"], text="Уже откликаюсь / откликнулся")
                return
            note = queue_apply(con, int(jid), info.get("url") or job["url"], job["letter"], job["title"],
                               info.get("lang", "ru"))
            bot.api("answerCallbackQuery", callback_query_id=q["id"], text=(note or "")[:190])
            return
        status = {"a": "applied", "s": "skipped"}.get(action)
        if not (status and jid.isdigit()):
            return
        if status == "applied":
            db.update(con, int(jid), status=status, applied_at=time.time())
        else:
            db.update(con, int(jid), status=status)
        db.export_csv(con)
        label = "✅ Откликнулся" if status == "applied" else "❌ Пропущено"
        bot.api("answerCallbackQuery", callback_query_id=q["id"], text=label)
        job = db.get(con, int(jid))
        if job:
            bot.api("editMessageReplyMarkup", chat_id=cid, message_id=msg.get("message_id"),
                    reply_markup={"inline_keyboard": [[{"text": label + " · открыть", "url": job["url"]}]]})
        return

    msg = upd.get("message") or {}
    from_id = str(msg.get("chat", {}).get("id", ""))
    text = (msg.get("text") or "").strip()
    if not from_id:
        return
    if not cid:
        if text.startswith("/start"):
            db.kv_set(con, "chat_id", from_id)
            log.info("bound to chat %s", from_id)
            bot.send(from_id, "Готово, бот привязан к этому чату. Первый скан начинаю сейчас.\n\n"
                     + HELP.format(h=settings.SCAN_INTERVAL_HOURS), keyboard=KEYBOARD)
        return
    if from_id != str(cid):
        return  # strangers are ignored
    cmd = text.split()[0].split("@")[0] if text else ""
    if text == STOP_BTN or cmd in ("/stop", "/pause"):
        db.kv_set(con, "paused", "1")
        n = APPLIER.stop() if APPLIER else 0
        con.execute("UPDATE jobs SET status='sent' WHERE status='applying'")
        con.commit()
        bot.send(cid, "⏹ Остановил: сканы, автоотклики, почта и поднятие резюме на паузе"
                 + (f" (отменил {n} в очереди)" if n else "") + ".\nПродолжить — ▶️ Старт. Выключить совсем — /off",
                 html=False, keyboard=KEYBOARD)
        return
    if text == GO_BTN or cmd in ("/go", "/resume"):
        db.kv_set(con, "paused", "0")
        if APPLIER:
            APPLIER.resume()
        bot.send(cid, "▶️ Работаю дальше.", html=False, keyboard=KEYBOARD)
        return
    if cmd == "/off":
        db.kv_set(con, "paused", "1")
        con.commit()
        bot.send(cid, "⏻ Выключаюсь полностью. Включить снова — «Запустить агента» на Mac.", html=False)
        shutdown(0)
    if paused(con) and cmd in ("/run", "/mail", "/raise", "/retry"):
        bot.send(cid, "⏹ Агент на стопе. Сначала нажми ▶️ Старт.", html=False, keyboard=KEYBOARD)
        return
    if cmd == "/run":
        bot.send(cid, "Запускаю скан, это займёт несколько минут…")
        threading.Thread(target=run_scan, daemon=True).start()
    elif cmd == "/mail":
        bot.send(cid, "Проверяю почту…", html=False)
        threading.Thread(target=run_mail, kwargs={"manual": True}, daemon=True).start()
    elif cmd == "/restart":
        # launchd (KeepAlive) starts the agent again within seconds and picks up new code
        bot.send(cid, "🔄 Перезапускаюсь с новым кодом…", html=False)
        con.commit()
        os._exit(75)
    elif cmd == "/raise" and APPLIER:
        APPLIER.run("raise_resumes", done=lambda r: bot.send(cid, f"⬆️ Резюме подняты: {r[1]}" if r[0] == "done"
                                                             else f"✋ Поднятие резюме: {r[1]}", html=False))
        bot.send(cid, "Поднимаю резюме на hh…", html=False)
    elif cmd == "/retry":
        import json as _json
        t0 = time.time() - 86400
        ids = [r[0] for r in con.execute(
            "SELECT DISTINCT e.job_id FROM events e JOIN jobs j ON j.id=e.job_id WHERE e.kind IN ('need_you','apply_failed') "
            "AND e.ts>? AND e.job_id>0 AND j.status='sent'", (t0,)).fetchall()]
        n = 0
        for jid in ids:
            job = db.get(con, jid)
            info = _json.loads(db.kv_get(con, f"apply:{jid}", "{}") or "{}")
            if job and queue_apply(con, jid, info.get("url") or job["url"], job["letter"], job["title"],
                                   info.get("lang", "ru")) == "🤖 Откликаюсь, это займёт пару минут…":
                n += 1
        bot.send(cid, f"🔁 Повторяю отклики: {n}" if n else "Нечего повторять.", html=False)
    elif cmd == "/report":
        bot.send(cid, responder_mod.daily_report(con), html=False)
    elif cmd == "/login":
        if APPLIER is None:
            bot.send(cid, "Автоотклик выключен.", html=False)
        else:
            APPLIER.login()
            bot.send(cid, "Открыл hh.ru в окне агента на Mac — войди там один раз (пароль вводишь сам). "
                          "Окно потом не закрывай, вход сохранится.", html=False)
    elif cmd == "/health":
        bot.send(cid, supervisor.health(con), html=False)
    elif cmd == "/stats":
        st = db.stats(con)
        names = {"sent": "отправлено", "applied": "откликнулся", "skipped": "пропущено", "low": "низкий балл",
                 "filtered": "отсеяно фильтром", "rejected": "отклонил проверяющий", "error": "ошибки",
                 "interview": "приглашения", "test": "тестовые", "replied": "вопросы от работодателя",
                 "offer": "офферы", "rejected_by_employer": "отказы работодателя"}
        text = "\n".join(f"{names.get(k, k)}: {v}" for k, v in st.items()) or "Пока пусто."
        rows = con.execute(
            "SELECT CASE WHEN source LIKE 'tg:%' THEN 'telegram' ELSE source END src,"
            " SUM(status IN ('sent','applied','applying','interview','test','replied','offer','rejected_by_employer')) cards,"
            " SUM(applied_at IS NOT NULL) applied,"
            " SUM(CASE WHEN reply_kind IN ('invitation','test_task','question','offer') THEN 1 ELSE 0 END) positive"
            " FROM jobs GROUP BY src HAVING cards > 0 ORDER BY applied DESC, cards DESC").fetchall()
        if rows:
            text += "\n\nПо площадкам (карточки → отклики → положительные ответы):\n" + "\n".join(
                f"{r['src']}: {r['cards']} → {r['applied']} → {r['positive']}"
                + (f" ({round(100 * r['positive'] / r['applied'])}%)" if r["applied"] else "") for r in rows)
        bot.send(cid, text, html=False)
    elif cmd == "/tracker":
        bot.send_file(cid, db.export_csv(con), "Трекер откликов")
    else:
        bot.send(cid, HELP.format(h=settings.SCAN_INTERVAL_HOURS), html=False, keyboard=KEYBOARD)


def self_check(exit_on_fail=True) -> bool:
    ok = True
    if not os.environ.get("GEMINI_API_KEY"):
        print("❌ Нет GEMINI_API_KEY в .env")
        ok = False
    else:
        try:
            print(f"✅ Gemini работает, модель: {llm.check()}")
        except llm.QuotaExhausted:
            print("⚠️ Gemini: дневной лимит исчерпан, агент подождёт")
        except Exception as e:
            print(f"❌ Gemini: {e}")
            ok = False
    if os.environ.get("TELEGRAM_BOT_TOKEN"):
        me = bot.api("getMe")
        if me.get("ok"):
            print(f"✅ Telegram-бот @{me['result']['username']}")
        elif me.get("network_error"):
            print("❌ Telegram: нет связи (интернет или VPN)")
            ok = False
        else:
            print("❌ Telegram: неверный TELEGRAM_BOT_TOKEN")
            ok = False
    if not ok and exit_on_fail:
        sys.exit(1)
    return ok


def main():
    load_env()
    args = set(sys.argv[1:])
    llm.discover()
    if "--check" in args:
        if not self_check(exit_on_fail=False):
            sys.exit(1)
        rep = {}
        collector.collect_all(rep)
        for k, v in rep.items():
            print(f"{'❌' if v == -1 else '⚠️' if v == 0 else '✅'} {k}: {'ошибка' if v == -1 else v}")
        return
    if "--dry" in args:
        if not os.environ.get("GEMINI_API_KEY"):
            sys.exit("Нет GEMINI_API_KEY в .env")
        print(run_scan(dry=True))
        return
    if not os.environ.get("TELEGRAM_BOT_TOKEN"):
        sys.exit("Заполни TELEGRAM_BOT_TOKEN в .env")
    self_check()
    if "--once" in args:
        print(run_scan())
        return

    global APPLIER, RESPONDER
    def _ping(text):
        c2 = db.connect()
        try:
            c = chat_id(c2)
            if c:
                bot.send(c, text, html=False)
        finally:
            c2.close()
    APPLIER = applier_mod.Applier(apply_done, _ping)
    con = db.connect()
    responder_mod.init(con)

    def _tell(text):
        c = chat_id(con2) if (con2 := db.connect()) else None
        try:
            if c:
                bot.send(c, text, html=False)
        finally:
            con2.close()

    def _file(path, caption):
        c2 = db.connect()
        try:
            c = chat_id(c2)
            if c:
                bot.send_file(c, path, caption[:1000])
        finally:
            c2.close()
    RESPONDER = responder_mod.Responder(APPLIER, _tell, _file)
    db.kv_set(con, "started_at", time.time())
    (ROOT / "data" / "agent.pid").write_text(str(os.getpid()))
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, _on_signal)
    if sys.stdin.isatty():       # started by hand -> the user wants it running
        db.kv_set(con, "paused", "0")
    # rules changed -> re-screen today's low/rejected vacancies once (flag file data/rescreen.flag)
    flag = ROOT / "data" / "rescreen.flag"
    if flag.exists():
        n = con.execute("DELETE FROM jobs WHERE status IN ('low','rejected') AND found_at > ?",
                        (time.time() - 86400,)).rowcount
        con.commit()
        flag.unlink(missing_ok=True)
        log.info("rescreen: %d vacancies will be checked again", n)
    # applications interrupted by a restart go back to "sent"
    con.execute("UPDATE jobs SET status='sent' WHERE status='applying'")
    con.commit()
    # the previous run was stopped in the middle of a scan -> scan again right away
    if float(db.kv_get(con, "last_scan_done", 0) or 0) < float(db.kv_get(con, "last_scan", 0) or 0):
        db.kv_set(con, "last_scan", 0)
    cid = chat_id(con)
    log.info("agent started; chat=%s", cid or "не привязан")
    if cid:
        bot.send(cid, "🟢 Агент запущен" + (" (на стопе — нажми ▶️ Старт)" if paused(con) else "")
                 + ". Остановить — кнопка ⏹ Стоп внизу.", html=False, keyboard=KEYBOARD)
    if not cid:
        print("\n👉 Открой своего бота в Telegram и отправь /start\n")
    offset = int(db.kv_get(con, "tg_offset", 0) or 0)
    fails, last_watch = 0, 0.0
    while True:
        cid = chat_id(con)
        if paused(con):
            cid = None          # background jobs below are skipped; commands still work
        last = float(db.kv_get(con, "last_scan", 0) or 0)
        if cid and time.time() - last > settings.SCAN_INTERVAL_HOURS * 3600:
            db.kv_set(con, "last_scan", time.time())
            threading.Thread(target=run_scan, daemon=True).start()
        last_mail = float(db.kv_get(con, "last_mail_try", 0) or 0)
        if cid and mailman.configured() and time.time() - last_mail > settings.MAIL_INTERVAL_MIN * 60:
            db.kv_set(con, "last_mail_try", time.time())
            threading.Thread(target=run_mail, daemon=True).start()
        if APPLIER and APPLIER.started and time.time() - float(db.kv_get(con, "last_cookie_save", 0) or 0) > 600:
            db.kv_set(con, "last_cookie_save", time.time())
            APPLIER.run("save_now")
        if cid and APPLIER and settings.RAISE_RESUMES and \
                time.time() - float(db.kv_get(con, "last_raise", 0) or 0) > 4 * 3600 + 300:
            db.kv_set(con, "last_raise", time.time())

            def _raised(r):
                if r[0] == "done":
                    responder_mod.event("resumes_raised", f"подняты резюме: {r[1]}")
                else:
                    responder_mod.event("need_you", f"поднятие резюме: {r[1]}")
            APPLIER.run("raise_resumes", done=_raised)
        today = time.strftime("%Y-%m-%d")
        if cid and time.localtime().tm_hour >= settings.REPORT_HOUR and db.kv_get(con, "report_day") != today:
            db.kv_set(con, "report_day", today)
            bot.send(cid, responder_mod.daily_report(con), html=False)
        if cid and time.time() - last_watch > 600:
            last_watch = time.time()
            for a in supervisor.watchdog(con):
                bot.send(cid, a, html=False)
        cid = chat_id(con)
        updates = bot.get_updates(offset, timeout=25)
        if updates is None:            # network problem: back off up to 5 minutes
            fails += 1
            time.sleep(min(300, 5 * 2 ** min(fails, 6)))
            continue
        fails = 0
        for upd in updates:
            offset = upd["update_id"] + 1
            db.kv_set(con, "tg_offset", offset)
            try:
                handle(con, upd)
            except Exception as e:
                log.exception("update failed: %s", e)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nОстановлено.")
        shutdown(0)
