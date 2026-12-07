"""Offline tests for every agent + an end-to-end run with fake HTTP (hh, WWR, Telegram, Gemini)."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import bot  # noqa: E402
import collector  # noqa: E402
import db  # noqa: E402
import filters  # noqa: E402
import llm  # noqa: E402
import reviewer  # noqa: E402
import screener  # noqa: E402
import supervisor  # noqa: E402

HH_RSS = """<?xml version='1.0' encoding='utf-8'?>
<rss version="2.0"><channel><title>HeadHunter Vacancy</title>
<item><pubDate>2099-11-24T12:05:17.305+03:00</pubDate><title>Специалист техподдержки (удалённо)</title>
<link>https://hh.ru/vacancy/111?from=rss</link><guid>https://hh.ru/vacancy/111</guid>
<description>&lt;p&gt;Вакансия компании: Plumsail&lt;/p&gt; &lt;p&gt;Регион: Тбилиси&lt;/p&gt; &lt;p&gt;Предполагаемый уровень месячного дохода: от 1 000 до 1 500 USD&lt;/p&gt;</description></item>
<item><pubDate>2099-11-24T10:00:00+03:00</pubDate><title>Оператор поддержки</title>
<link>https://hh.ru/vacancy/222</link><guid>https://hh.ru/vacancy/222</guid>
<description>&lt;p&gt;Вакансия компании: Дешёвый колл&lt;/p&gt; &lt;p&gt;Предполагаемый уровень месячного дохода: от 35 000 до 55 000 руб.&lt;/p&gt;</description></item>
<item><pubDate>2099-11-24T09:00:00+03:00</pubDate><title>Senior Python Developer</title>
<link>https://hh.ru/vacancy/333</link><guid>https://hh.ru/vacancy/333</guid>
<description>&lt;p&gt;Вакансия компании: Big&lt;/p&gt; &lt;p&gt;Предполагаемый уровень месячного дохода: не указан&lt;/p&gt;</description></item>
</channel></rss>"""

WWR_RSS = """<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>
<item><title>Tines: Technical Support Engineer I</title><region>Anywhere in the World</region>
<description>&lt;p&gt;Help customers with automation workflows.&lt;/p&gt;</description>
<pubDate>Tue, 24 Nov 2099 18:32:09 +0000</pubDate><link>https://weworkremotely.com/remote-jobs/tines-tse</link></item>
<item><title>Acme: Support Rep</title><region>USA Only</region><description>x</description>
<pubDate>Tue, 24 Nov 2099 18:32:09 +0000</pubDate><link>https://weworkremotely.com/remote-jobs/acme</link></item>
</channel></rss>"""

TG_HTML = """<div class="tgme_widget_message_wrap"><div class="tgme_widget_message text_not_supported_wrap js-widget_message" data-post="jun_jobs/501">
<div class="tgme_widget_message_text js-message_text" dir="auto">#вакансия #удаленка<br/><b>Junior Python Developer</b><br/>Удалённо, компания X, 120 000 руб.<br/>Пишите <a href="#">@hr</a>, нужен SQL и API.</div>
<a class="tgme_widget_message_date"><time datetime="2099-11-24T12:29:28+00:00">12:29</time></a></div></div>
<div class="tgme_widget_message js-widget_message" data-post="jun_jobs/502"><div class="tgme_widget_message_text">short</div></div>"""

HH_PAGE = """<html><body><div data-qa="vacancy-salary"><span>от 1 000 до 1 500 $</span></div>
<p data-qa="vacancy-experience">не требуется</p>
<div data-qa="vacancy-description"><p>Отвечать клиентам Plumsail про формы.</p><ul><li>SQL</li><li>Jira</li></ul></div>
<div>footer</div></body></html>"""


class Resp:
    def __init__(self, code=200, text="", js=None):
        self.status_code, self.text, self._js = code, text, js

    def json(self):
        if self._js is None:
            raise ValueError("no json")
        return self._js


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(db, "DRY_DB_PATH", tmp_path / "dry.db")
    monkeypatch.setattr(db, "CSV_PATH", tmp_path / "t.csv")
    monkeypatch.setattr(collector.time, "sleep", lambda s: None)
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    monkeypatch.setattr(llm.settings, "MODELS", {r: ["m-lite", "m-backup", "m-smart"] for r in ("screen", "write", "review", "mail")})
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    llm._skip_until.clear()
    llm._no_thinking_cfg.clear()
    llm._last_used.clear()
    collector._blocked.clear()
    yield


# ---------------- collector ----------------
def test_hh_rss_parse():
    jobs = collector.parse_hh_rss(HH_RSS)
    assert len(jobs) == 3
    assert jobs[0]["url"] == "https://hh.ru/vacancy/111"
    assert jobs[0]["company"] == "Plumsail" and "1 500 USD" in jobs[0]["salary"]


def test_wwr_parse_and_region():
    jobs = collector.parse_wwr_rss(WWR_RSS)
    assert jobs[0]["company"] == "Tines" and "automation" in jobs[0]["text"]
    ok = [j for j in jobs if any(r in j["region"].lower() for r in collector.settings.WWR_OK_REGIONS)]
    assert [j["company"] for j in ok] == ["Tines"]


def test_tg_parse_skips_hashtag_title():
    jobs = collector.parse_tg_page(TG_HTML, "jun_jobs")
    assert len(jobs) == 1
    assert jobs[0]["title"] == "Junior Python Developer"
    assert jobs[0]["url"] == "https://t.me/jun_jobs/501"
    assert collector.TG_KW_RE.search(jobs[0]["text"])


def test_hh_page_details(monkeypatch):
    monkeypatch.setattr(collector, "get", lambda url, timeout=20: HH_PAGE)
    t = collector.hh_details("https://hh.ru/vacancy/1")
    assert "Опыт: не требуется" in t and "Plumsail" in t and "footer" not in t


def test_source_failure_is_reported(monkeypatch):
    monkeypatch.setattr(collector, "get", lambda url, timeout=20: None)
    rep = {}
    assert collector.collect_all(rep) == []
    assert rep == {"hh.ru": -1, "weworkremotely": -1, "telegram": -1, "habr": -1, "global": -1}


# ---------------- filters ----------------
@pytest.mark.parametrize("salary,expected", [
    ("от 35 000 до 55 000 руб.", "salary"), ("от 100 000 ₽", None), ("$20 per hour", None),
    ("$500 - $700", "salary"), ("не указан", None), ("", None), ("$45K–$65K per year", None)])
def test_salary(salary, expected):
    r = filters.reject_reason({"title": "Junior support", "salary": salary, "company": "", "text": ""})
    assert (r or "").startswith(expected) if expected else r is None


@pytest.mark.parametrize("title", ["Senior Support Engineer", "Стажёр-аналитик", "Менеджер по продажам",
                                   "Team Lead QA", "Account Executive"])
def test_title_stops(title):
    assert filters.reject_reason({"title": title, "salary": "", "company": "", "text": ""})


def test_location_and_blacklist():
    assert filters.reject_reason({"title": "Support", "salary": "", "company": "", "text": "Role is US only."}) == "location"
    assert filters.reject_reason({"title": "QA", "salary": "", "company": "ASTON", "text": ""}) == "blacklist"


# ---------------- dedup ----------------
def test_dedup_keys():
    a = {"company": "Plumsail", "title": "Support Engineer (remote)", "text": ""}
    b = {"company": "plumsail", "title": "Support engineer", "text": "other"}
    assert db.dedup_key(a) == db.dedup_key(b)
    t1 = {"company": "", "title": "#вакансия", "text": "Junior Python в X"}
    t2 = {"company": "", "title": "#вакансия", "text": "QA в Y"}
    assert db.dedup_key(t1) != db.dedup_key(t2)


# ---------------- llm client ----------------
def test_llm_skips_thought_parts(monkeypatch):
    monkeypatch.setattr(llm.requests, "post", lambda *a, **k: Resp(200, js={"candidates": [{"content": {"parts": [
        {"text": "thinking...", "thought": True}, {"text": '{"a": 1}'}]}}]}))
    assert llm.generate_json("s", "u", {"type": "OBJECT"}) == {"a": 1}


# ---------------- screener ----------------
def test_screener_hard_stop(monkeypatch):
    monkeypatch.setattr(llm, "generate_json", lambda *a, **k: {
        "score": 95, "apply": True, "level_ok": True, "location_ok": False, "language_ok": True,
        "salary_ok": True, "is_it": True, "is_sales": False, "is_scam_risk": False, "vacancy_language": "en",
        "company": "", "role": "", "salary": "", "key_duties": [], "red_flags": ["US only"], "reason": "x"})
    assert screener.screen({"source": "x", "title": "t", "url": "u"})["apply"] is False


# ---------------- reviewer ----------------
JOB = {"source": "hh.ru", "title": "Техподдержка", "url": "https://hh.ru/vacancy/111", "company": "Plumsail",
       "text": "Поддержка клиентов, SQL, Jira, 1500 USD"}
GOOD = ("В Plumsail клиенты собирают формы и документы, и им нужна быстрая помощь. В Сбере я почти два года вёл "
        "B2B-клиентов и закрывал их обращения от начала до конца. В первый месяц могу взять на себя первую линию "
        "и разбор запросов через SQL. Удобно созвониться на 15 минут?")


def test_rule_issues_good_letter():
    assert reviewer.rule_issues(GOOD, JOB, "ru") == []
    assert "слишком короткое" in reviewer.rule_issues("Привет.", JOB, "ru")


def test_rule_issues_catches_problems():
    bad = "I am excited to apply! I increased sales by 300% at Google. Thanks. 🙂"
    issues = " | ".join(reviewer.rule_issues(bad, JOB, "ru"))
    for part in ("excited", "восклицательный", "эмодзи", "300", "язык"):
        assert part in issues, (part, issues)


def test_reviewer_fixes_and_rejects(monkeypatch):
    monkeypatch.setattr(llm, "generate_json", lambda *a, **k: {
        "decision_ok": True, "decision_issues": [], "letter_issues": ["штамп"], "fixed_letter": GOOD})
    r = reviewer.review(JOB, {"vacancy_language": "ru"}, "Я быстро обучаюсь! Готов приступить.")
    assert r["approved"] and r["fixed"] and r["letter"] == GOOD and r["letter_issues"] == []
    monkeypatch.setattr(llm, "generate_json", lambda *a, **k: {
        "decision_ok": False, "decision_issues": ["нужен опыт 3 года"], "letter_issues": [], "fixed_letter": GOOD})
    assert reviewer.review(JOB, {"vacancy_language": "ru"}, GOOD)["approved"] is False


def test_reviewer_keeps_original_if_fix_is_worse(monkeypatch):
    monkeypatch.setattr(llm, "generate_json", lambda *a, **k: {
        "decision_ok": True, "decision_issues": [], "letter_issues": [], "fixed_letter": "Wow!!! 🙂"})
    r = reviewer.review(JOB, {"vacancy_language": "ru"}, GOOD)
    assert r["letter"] == GOOD and not r["fixed"]


def test_reviewer_unavailable_keeps_draft(monkeypatch):
    monkeypatch.setattr(llm, "generate_json", lambda *a, **k: None)
    r = reviewer.review(JOB, {"vacancy_language": "ru"}, GOOD)
    assert r["approved"] and r["letter"] == GOOD


# ---------------- bot ----------------
def test_card_always_fits_and_is_valid():
    long_letter = ("Очень <длинное> & письмо. " * 400)
    c = bot.card(JOB, {"score": 80, "reason": "ok", "red_flags": ["a"] * 50, "role": "R" * 500,
                       "company": "C", "salary": ""}, {"letter": long_letter, "fixed": True, "letter_issues": ["x"]})
    assert len(c) <= bot.LIMIT
    assert c.count("<code>") == 1 and c.endswith("</code>")
    assert "&lt;длинное&gt;" in c


# ---------------- supervisor ----------------
def test_supervisor_alerts_and_cooldown():
    con = db.connect()
    rep = supervisor.RunReport()
    rep.sources = {"hh.ru": -1, "telegram": 0, "weworkremotely": 5}
    rep.quota_hit = True
    a1 = supervisor.after_scan(con, rep)
    assert any("hh.ru" in a for a in a1) and any("лимит" in a for a in a1)
    rep2 = supervisor.RunReport()
    rep2.sources = {"hh.ru": -1, "telegram": 0, "weworkremotely": 5}
    a2 = supervisor.after_scan(con, rep2)
    assert not any("hh.ru" in a for a in a2)              # cooldown: no repeat
    assert any("telegram" in a for a in a2)               # 0 items two scans in a row


# ---------------- end-to-end ----------------
def _screen_one(user):
    good = any(w in user for w in ("Plumsail", "Tines", "Junior Python"))
    return {"score": 85 if good else 30, "apply": good, "level_ok": True, "location_ok": True,
            "language_ok": True, "salary_ok": True, "is_it": True, "is_sales": False, "is_scam_risk": False,
            "vacancy_language": "en" if "Tines" in user else "ru", "company": "Tines" if "Tines" in user else "Plumsail",
            "role": "Support", "salary": "", "key_duties": ["support"], "red_flags": [], "reason": "Подходит."}


def fake_gemini_post(url, json=None, timeout=None, headers=None):
    import re as _re
    system = json["systemInstruction"]["parts"][0]["text"]
    user = json["contents"][0]["parts"][0]["text"]
    if "SCREENER" in system and "### ID" in user:
        parts = _re.split(r"### ID (\d+)\n", user)[1:]
        results = [dict(_screen_one(parts[i + 1]), id=int(parts[i])) for i in range(0, len(parts), 2)]
        text = __import__("json").dumps({"results": results})
    elif "SCREENER" in system:
        text = __import__("json").dumps(_screen_one(user))
    elif "REVIEWER" in system:
        reject = "Tines" in user
        text = __import__("json").dumps({"decision_ok": not reject, "decision_issues": ["нужен C1"] if reject else [],
                                         "letter_issues": [], "fixed_letter": GOOD})
    else:  # writer
        text = GOOD
    return Resp(200, js={"candidates": [{"content": {"parts": [{"text": text}]}}]})


def test_end_to_end(monkeypatch):
    import agent
    pages = {"hh.ru/search": HH_RSS, "weworkremotely": WWR_RSS, "t.me/s/": TG_HTML, "hh.ru/vacancy": HH_PAGE}

    def fake_get(url, timeout=20):
        for k, v in pages.items():
            if k in url:
                return v
        return None
    monkeypatch.setattr(collector, "get", fake_get)
    monkeypatch.setattr(collector.settings, "WWR_FEEDS", ["https://weworkremotely.com/x.rss"])
    monkeypatch.setattr(llm.requests, "post", fake_gemini_post)
    monkeypatch.setattr(agent.settings, "GEMINI_PAUSE_SEC", 0)
    monkeypatch.setattr(agent.time, "sleep", lambda s: None)
    sent = []
    monkeypatch.setattr(bot, "api", lambda method, **p: sent.append((method, p)) or {"ok": True, "result": {}})
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")

    summary = agent.run_scan()
    cards = [p for m, p in sent if m == "sendMessage" and "reply_markup" in p]
    assert len(cards) == 2, summary                          # Plumsail (hh) + Junior Python (tg); Tines rejected by reviewer
    assert all(len(c["text"]) <= bot.LIMIT for c in cards)
    assert "проверяющий отклонил 1" in summary, summary
    con = db.connect()
    st = db.stats(con)
    assert st.get("sent") == 2 and st.get("rejected") == 1 and st.get("filtered", 0) >= 2

    # second run: nothing new, nothing sent
    sent.clear()
    s2 = agent.run_scan()
    assert "новых 0" in s2 and not [1 for m, p in sent if "reply_markup" in p]

    # button press -> status + csv
    jid = con.execute("SELECT id FROM jobs WHERE status='sent' LIMIT 1").fetchone()[0]
    agent.handle(con, {"callback_query": {"id": "1", "data": f"a:{jid}", "message": {"chat": {"id": 42}, "message_id": 7}}})
    assert db.get(con, jid)["status"] == "applied"
    assert "applied" in db.CSV_PATH.read_text(encoding="utf-8-sig")

    # strangers are ignored, commands work
    sent.clear()
    agent.handle(con, {"message": {"chat": {"id": 999}, "text": "/stats"}})
    assert not sent
    agent.handle(con, {"message": {"chat": {"id": 42}, "text": "/stats"}})
    assert sent and "отправлено" in sent[-1][1]["text"]


def test_bind_chat_on_start(monkeypatch):
    import agent
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    sent = []
    monkeypatch.setattr(bot, "api", lambda method, **p: sent.append((method, p)) or {"ok": True})
    con = db.connect()
    agent.handle(con, {"message": {"chat": {"id": 7}, "text": "/start"}})
    assert db.kv_get(con, "chat_id") == "7" and sent
    sent.clear()
    agent.handle(con, {"message": {"chat": {"id": 8}, "text": "/start"}})   # a second person cannot take over
    assert db.kv_get(con, "chat_id") == "7" and not sent


def test_quota_stops_run_cleanly(monkeypatch):
    import agent
    monkeypatch.setattr(collector, "get", lambda url, timeout=20: HH_RSS if "hh.ru/search" in url else HH_PAGE if "vacancy" in url else None)
    monkeypatch.setattr(llm.requests, "post", lambda *a, **k: _q429("day", 30000))
    monkeypatch.setattr(agent.settings, "GEMINI_PAUSE_SEC", 0)
    monkeypatch.setattr(agent.time, "sleep", lambda s: None)
    msgs = []
    monkeypatch.setattr(bot, "api", lambda method, **p: msgs.append(p.get("text", "")) or {"ok": True})
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    s = agent.run_scan()
    assert "лимит" in s and any("лимит" in m for m in msgs)
    # the vacancy that hit the quota is not marked as processed -> retried next time
    con = db.connect()
    assert con.execute("SELECT COUNT(*) FROM jobs WHERE url='https://hh.ru/vacancy/111'").fetchone()[0] == 0


def test_env_loader(tmp_path, monkeypatch):
    import agent
    monkeypatch.setattr(agent, "ROOT", tmp_path)
    (tmp_path / ".env").write_text('﻿GEMINI_MODEL="gemini-x" # comment\nEMPTY=\n', encoding="utf-8")
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    agent.load_env()
    import os
    assert os.environ["GEMINI_MODEL"] == "gemini-x" and "EMPTY" not in os.environ
    monkeypatch.delenv("GEMINI_MODEL")


def test_json_fenced(monkeypatch):
    monkeypatch.setattr(llm, "generate", lambda *a, **k: '```json\n{"score": 5}\n```')
    assert llm.generate_json("s", "u", {}) == {"score": 5}


def test_blocked_host_is_paused(monkeypatch):
    calls = []

    class R:
        status_code, text, url = 403, "", "https://hh.ru/x"
    monkeypatch.setattr(collector.S, "get", lambda url, timeout=20: calls.append(url) or R())
    collector._blocked.clear()
    assert collector.get("https://hh.ru/a") is None
    assert collector.get("https://hh.ru/b") is None
    assert len(calls) == 1                     # second request never sent
    collector._blocked.clear()


def test_writer_language_lock(monkeypatch):
    import writer
    seen = {}
    monkeypatch.setattr(llm, "generate", lambda system, user, **k: seen.update(s=system) or "ok")
    writer.write({"source": "x", "title": "t", "url": "u"}, {"vacancy_language": "en"})
    assert seen["s"].startswith("You MUST write the message ONLY in English")


def test_tg_template_posts_not_merged():
    intro = "🔥 Вакансия дня! Мы продуктовая компания, делаем сервисы для бизнеса. " * 5
    a = {"company": "", "title": "x", "text": intro + "Ищем QA"}
    b = {"company": "", "title": "x", "text": intro + "Ищем Python"}
    assert db.dedup_key(a) != db.dedup_key(b)


def test_quota_in_writer_leaves_job_for_retry(monkeypatch):
    import agent
    monkeypatch.setattr(collector, "get", lambda url, timeout=20: HH_RSS if "hh.ru/search" in url else HH_PAGE if "vacancy" in url else None)

    def post(url, json=None, timeout=None, headers=None):
        if "SCREENER" in json["systemInstruction"]["parts"][0]["text"]:
            return fake_gemini_post(url, json)
        return _q429("day", 30000)
    monkeypatch.setattr(llm.requests, "post", post)
    monkeypatch.setattr(agent.settings, "GEMINI_PAUSE_SEC", 0)
    monkeypatch.setattr(agent.time, "sleep", lambda s: None)
    monkeypatch.setattr(bot, "api", lambda method, **p: {"ok": True})
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    agent.run_scan()
    con = db.connect()
    assert con.execute("SELECT COUNT(*) FROM jobs WHERE url='https://hh.ru/vacancy/111'").fetchone()[0] == 0


# ---------------- mailman ----------------
def _mk_eml(frm, subj, body):
    from email.mime.text import MIMEText
    m = MIMEText(body, "plain", "utf-8")
    m["From"], m["Subject"] = frm, subj
    return m.as_bytes()


class FakeIMAP:
    boxes = {}

    def __init__(self, *a, **k):
        pass

    def login(self, user, pwd):
        if pwd != "goodpassword1234":
            import imaplib
            raise imaplib.IMAP4.error("AUTHENTICATIONFAILED")

    def select(self, box, readonly=False):
        assert readonly is True
        return "OK", [b"3"]

    def response(self, code):
        return code, [b"1"]

    def uid(self, cmd, *args):
        if cmd == "search":
            q = args[-1]
            lo = int(q.split()[1].split(":")[0]) if q.startswith("UID") else 0
            return "OK", [b" ".join(str(u).encode() for u in sorted(self.boxes) if u >= lo)]
        uid = int(args[0])
        return "OK", [(b"x", self.boxes[uid])]

    def logout(self):
        pass


def _setup_mail(monkeypatch):
    import mailman
    monkeypatch.setenv("GMAIL_ADDRESS", "me@example.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "good pass word 1234".replace(" ", ""))
    monkeypatch.setattr(mailman.imaplib, "IMAP4_SSL", FakeIMAP)
    monkeypatch.setattr(mailman.time, "sleep", lambda s: None)
    FakeIMAP.boxes = {
        10: _mk_eml("Anna HR <anna@plumsail.com>", "Приглашение на интервью", "Добрый день! Приглашаем на звонок в четверг 15:00."),
        11: _mk_eml("Shop <promo@shop.com>", "Скидки 50%", "Купите сейчас"),
        12: _mk_eml("hh.ru <noreply@hh.ru>", "Новые вакансии для вас", "Подборка вакансий: Python, QA"),
    }
    return mailman


def test_mailman_flow(monkeypatch):
    mailman = _setup_mail(monkeypatch)
    con = db.connect()
    jid = db.add_job(con, {"url": "u1", "source": "hh.ru", "title": "Техподдержка", "company": "Plumsail"})
    db.update(con, jid, status="applied", applied_at=1)
    seen = []

    def fake_json(system, user, schema, **k):
        seen.append(user)
        if "plumsail" in user.lower() and "Приглашение" in user:
            return {"is_job_reply": True, "kind": "invitation", "job_id": jid, "company": "Plumsail",
                    "summary": "Зовут на звонок", "deadline": "четверг 15:00", "next_step": "подтверди время"}
        return {"is_job_reply": False, "kind": "other", "job_id": 0, "company": "", "summary": "", "deadline": "",
                "next_step": ""}
    monkeypatch.setattr(llm, "generate_json", fake_json)
    msgs = mailman.check_mail(con)
    assert len(msgs) == 1 and "приглашение" in msgs[0] and "четверг 15:00" in msgs[0]
    assert len(seen) == 2                      # the shop promo never reached Gemini
    row = db.get(con, jid)
    assert row["status"] == "interview" and row["reply_kind"] == "invitation"
    assert mailman.check_mail(con) == []       # same letters are not processed twice
    FakeIMAP.boxes[13] = _mk_eml("Anna HR <anna@plumsail.com>", "Re: интервью", "Ссылка на встречу")
    mailman.check_mail(con)
    assert len(seen) == 3                      # only the new letter


def test_mailman_bad_password(monkeypatch):
    mailman = _setup_mail(monkeypatch)
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "wrong")
    with pytest.raises(mailman.MailAuthError):
        mailman.check_mail(db.connect())


def test_followup_after_7_days(monkeypatch):
    import mailman
    con = db.connect()
    jid = db.add_job(con, {"url": "u2", "source": "hh.ru", "title": "QA", "company": "Acme"})
    db.update(con, jid, status="applied", applied_at=__import__("time").time() - 8 * 86400, letter="hi")
    monkeypatch.setattr(llm, "generate", lambda *a, **k: "Хотел уточнить статус.")
    out = mailman.due_followups(con)
    assert len(out) == 1 and "Acme" in out[0][1] and "<code>" in out[0][1]
    assert mailman.due_followups(con) == []    # reminded only once


def test_apply_button_sets_time(monkeypatch):
    import agent
    con = db.connect()
    jid = db.add_job(con, {"url": "u3", "source": "x", "title": "t"})
    monkeypatch.setattr(bot, "api", lambda *a, **k: {"ok": True})
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    agent.handle(con, {"callback_query": {"id": "1", "data": f"a:{jid}", "message": {"chat": {"id": 42}, "message_id": 1}}})
    assert db.get(con, jid)["applied_at"]


def test_db_migration(tmp_path, monkeypatch):
    import sqlite3
    p = tmp_path / "old.db"
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY, url TEXT UNIQUE, dedup_key TEXT, source TEXT, title TEXT,"
              " company TEXT, salary TEXT, published TEXT, found_at REAL, score INTEGER, reason TEXT, red_flags TEXT,"
              " letter TEXT, status TEXT)")
    c.commit(); c.close()
    monkeypatch.setattr(db, "DB_PATH", p)
    cols = {r[1] for r in db.connect().execute("PRAGMA table_info(jobs)")}
    assert {"applied_at", "replied_at", "reply_kind", "reminded"} <= cols



# ---------------- llm free-tier logic ----------------
def _q429(kind, delay):
    qid = "GenerateRequestsPerDayPerProjectPerModel-FreeTier" if kind == "day" else "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"
    return Resp(429, "quota", js={"error": {"details": [
        {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [{"quotaId": qid}]},
        {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": f"{delay}s"}]}})


OK = Resp(200, js={"candidates": [{"content": {"parts": [{"text": "ok"}]}}]})


def test_daily_limit_switches_to_next_model(monkeypatch):
    calls = []

    def post(url, json=None, timeout=None, headers=None):
        calls.append(url.split("/models/")[1].split(":")[0])
        return _q429("day", 29000) if "m-lite" in url else OK
    monkeypatch.setattr(llm.requests, "post", post)
    assert llm.generate("s", "u") == "ok"
    assert calls == ["m-lite", "m-backup"]
    calls.clear()
    llm.generate("s", "u")
    assert calls == ["m-backup"]


def test_minute_limit_waits_and_retries_same_model(monkeypatch):
    calls, waits = [], []
    monkeypatch.setattr(llm.time, "sleep", lambda s: waits.append(s))

    def post(url, json=None, timeout=None, headers=None):
        calls.append(1)
        return _q429("minute", 16) if len(calls) == 1 else OK
    monkeypatch.setattr(llm.requests, "post", post)
    assert llm.generate("s", "u") == "ok"
    assert len(calls) == 2 and 17 in waits and all(w <= 4 or w == 17 for w in waits)   # + call spacing
    assert llm.last_used()["screen"] == "m-lite"


def test_all_models_exhausted_raises(monkeypatch):
    monkeypatch.setattr(llm.requests, "post", lambda *a, **k: _q429("day", 30000))
    with pytest.raises(llm.QuotaExhausted):
        llm.generate("s", "u")


def test_overload_and_404_switch(monkeypatch):
    seq = {"m-lite": Resp(503, "high demand"), "m-backup": Resp(404, "gone"), "m-smart": OK}
    monkeypatch.setattr(llm.requests, "post", lambda url, **k: seq[url.split("/models/")[1].split(":")[0]])
    assert llm.generate("s", "u") == "ok" and llm.model("screen") == "m-smart"


def test_timeout_switch(monkeypatch):
    def post(url, json=None, timeout=None, headers=None):
        if "m-lite" in url:
            raise llm.requests.exceptions.ReadTimeout("slow")
        return OK
    monkeypatch.setattr(llm.requests, "post", post)
    assert llm.generate("s", "u") == "ok"


def test_bad_key(monkeypatch):
    monkeypatch.setattr(llm.requests, "post", lambda *a, **k: Resp(400, "API key not valid"))
    with pytest.raises(llm.LLMError):
        llm.generate("s", "u")


def test_roles_use_their_chain(monkeypatch):
    monkeypatch.setattr(llm.settings, "MODELS", {"screen": ["cheap"], "write": ["smart", "cheap"]})
    used = []
    monkeypatch.setattr(llm.requests, "post", lambda url, **k: used.append(url.split("/models/")[1].split(":")[0]) or OK)
    llm.generate("s", "u", role="screen"); llm.generate("s", "u", role="write")
    assert used == ["cheap", "smart"]


def test_thinking_only_for_gemini3_non_lite(monkeypatch):
    bodies = []
    monkeypatch.setattr(llm.settings, "MODELS", {"screen": ["gemini-3-flash-preview"], "write": ["gemini-3.1-flash-lite"]})

    def post(url, json=None, timeout=None, headers=None):
        bodies.append(json["generationConfig"].get("thinkingConfig"))
        if len(bodies) == 1:
            return Resp(400, "Unknown field thinking_config")
        return OK
    monkeypatch.setattr(llm.requests, "post", post)
    llm.generate("s", "u", thinking="minimal")
    llm.generate("s", "u", role="write")
    assert bodies == [{"thinkingLevel": "minimal"}, None, None]


def test_wwr_off_is_not_reported(monkeypatch):
    monkeypatch.setattr(collector, "get", lambda url, timeout=20: HH_RSS if "hh.ru" in url else TG_HTML)
    monkeypatch.setattr(collector.settings, "WWR_FEEDS", [])
    rep = {}
    collector.collect_all(rep)
    assert "weworkremotely" not in rep and rep["hh.ru"] > 0


# ---------------- safety + global boards ----------------
import safety


@pytest.mark.parametrize("text,hard", [
    ("Доход от 3000 руб в день", True), ("Нужно оплатить обучение", True), ("Принимать переводы на свою карту", True),
    ("Испытательный срок без оплаты", True), ("Remote SaaS company, worldwide, https://acme.io", False)])
def test_safety_hard(text, hard):
    why, _ = safety.check({"title": "Junior", "text": text, "company": "", "source": "hh.ru"})
    assert bool(why) == hard


def test_safety_soft_tg_personal_contact():
    why, soft = safety.check({"title": "Python", "text": "Пишите @hr_anna_job", "company": "", "source": "tg:x"})
    assert why is None and soft


def test_global_parse_and_location():
    jobs = collector._parse_global("remoteok", [{"legal": 1}, {"position": "Support Engineer", "company": "B",
                                   "location": "USA only", "epoch": 1795000000, "url": "https://r/1"}])
    assert len(jobs) == 1 and not collector._global_ok(jobs[0])
    jobs = collector._parse_global("remotive", {"jobs": [{"url": "https://r/2", "title": "Junior Python Developer",
                                   "candidate_required_location": "Worldwide", "publication_date": "2026-11-25T10:00:00"}]})
    assert collector._global_ok(jobs[0]) and jobs[0]["_dt"]


# ---------------- finder ----------------
import finder


def test_finder_direct_link(monkeypatch):
    import json as _j
    monkeypatch.setattr(collector, "get", lambda u, timeout=20: _j.dumps({"jobs": [
        {"title": "Customer Support Engineer - EMEA", "absolute_url": "https://boards.greenhouse.io/acme/jobs/1"}]})
        if "greenhouse" in u and "/acme/" in u else None)
    r = finder.resolve({"title": "Customer Support Engineer", "source": "weworkremotely"}, "Acme Inc")
    assert r["direct"] == "https://boards.greenhouse.io/acme/jobs/1"


def test_finder_fallback(monkeypatch):
    monkeypatch.setattr(collector, "get", lambda u, timeout=20: None)
    r = finder.resolve({"title": "QA", "source": "weworkremotely"}, "Nobody")
    assert r["direct"] is None and r["search"].startswith("https://www.google.com/search")


# ---------------- llm fallback ----------------
class _R:
    def __init__(self, code, text="ok"):
        self.status_code, self.text = code, text
    def json(self):
        return {"candidates": [{"content": {"parts": [{"text": self.text}]}}]}


def test_llm_busy_model_falls_through(monkeypatch):
    import llm
    calls = []
    def post(url, **k):
        calls.append(url)
        return _R(503) if "first" in url else _R(200, "answer")
    monkeypatch.setattr(llm.requests, "post", post)
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    monkeypatch.setattr(llm, "chain", lambda role: ["first", "gemma-3-27b-it"])
    llm._skip_until.clear()
    assert llm.generate("sys", "user", role="screen") == "answer"
    assert sum("first" in c for c in calls) == 3          # two retries with backoff, then switch


def test_llm_all_busy_waits_then_answers(monkeypatch):
    import llm
    clock = {"t": 1000.0}
    state = {"n": 0}
    def post(url, **k):
        state["n"] += 1
        return _R(503) if state["n"] <= 2 else _R(200, "late")
    monkeypatch.setattr(llm.requests, "post", post)
    monkeypatch.setattr(llm.time, "time", lambda: clock["t"])
    monkeypatch.setattr(llm.time, "sleep", lambda s: clock.__setitem__("t", clock["t"] + s))
    monkeypatch.setattr(llm, "chain", lambda role: ["only"])
    monkeypatch.setattr(llm, "BUSY_PAUSE", 60)
    llm._skip_until.clear()
    assert llm.generate("sys", "user") == "late"


# ---------------- responder ----------------
import responder


def _responder(monkeypatch, plan):
    monkeypatch.setattr(llm, "generate_json", lambda *a, **k: plan)
    monkeypatch.setattr(llm, "generate", lambda *a, **k: "## Решение")
    monkeypatch.setattr(responder.db, "connect", lambda dry=False: _mem_con())
    monkeypatch.setattr(responder, "event", lambda *a, **k: None)
    import tempfile as _tf
    monkeypatch.setattr(responder, "TASKS", Path(_tf.mkdtemp()))
    calls, told = [], []

    class FakeApplier:
        def run(self, method, *args, done=None):
            calls.append((method, args))
            done(("done", "Тестовое задание: SQL " * 10) if method == "fetch_text" else ("done", "ok"))
    return responder.Responder(FakeApplier(), told.append, lambda p, c: told.append(c)), calls, told


_MEM = {}


def _mem_con():
    import sqlite3
    if "c" not in _MEM:
        c = sqlite3.connect(":memory:", check_same_thread=False)
        c.row_factory = sqlite3.Row
        c.executescript(db.SCHEMA)
        _MEM["c"] = c

    class Wrap:
        def __getattr__(self, n):
            return getattr(_MEM["c"], n)

        def close(self):
            pass
    return Wrap()


def test_responder_replies_fills_and_drafts(monkeypatch):
    con = _mem_con()
    plan = {"action": "reply", "reply": "Здравствуйте! Заполню анкету сегодня.", "need_you_reason": "",
            "form_urls": ["https://forms.gle/a", "https://evil.example/x"], "task_urls": [],
            "chat_url": "https://chatik.hh.ru/chat/1", "task_in_letter": True, "deadline": ""}
    r, calls, told = _responder(monkeypatch, plan)
    m = {"uid": 7, "msgid": "<m7>", "from": "noreply@hh.ru", "from_name": "hh", "subject": "Сообщение", "reply_to": "",
         "text": "Заполните анкету и сделайте тестовое: напишите SQL-запрос " * 3,
         "links": ["https://chatik.hh.ru/chat/1", "https://forms.gle/a"]}
    out = r.handle(con, m, {"kind": "test_task", "company": "Acme"}, None)
    import threading as _th
    for _ in range(30):                       # time.sleep is a no-op in tests (autouse fixture)
        if any("Решение тестового" in t for t in told):
            break
        _th.Event().wait(0.1)
    assert [c[0] for c in calls] == ["chat_reply", "questionnaire"]        # evil link ignored
    assert any("Решение тестового" in t for t in told), (told, out)
    assert r.handle(con, m, {"kind": "test_task"}, None) == []             # same letter only once


def test_responder_offer_needs_you(monkeypatch):
    con = _mem_con()
    plan = {"action": "need_you", "reply": "", "need_you_reason": "оффер", "form_urls": [], "task_urls": [],
            "chat_url": "", "task_in_letter": False, "deadline": ""}
    r, calls, told = _responder(monkeypatch, plan)
    m = {"uid": 8, "msgid": "<m8>", "from": "hr@acme.io", "from_name": "HR", "subject": "Offer", "reply_to": "",
         "text": "We are happy to offer", "links": []}
    out = r.handle(con, m, {"kind": "offer"}, None)
    assert out and out[0].startswith("✋") and not calls


# ---------------- fixes after the Gemini code review ----------------
@pytest.mark.parametrize("title,text,ok", [
    ("Support Engineer (Tbilisi)", "", True),
    ("QA Tester", "Знание испанского не требуется", True),
    ("QA Tester", "Fluent German is a plus", True),
    ("QA Tester", "Fluent German is required", False),
    ("Junior Support", "Мы 10 лет на рынке, ищем джуна", True),
    ("Junior Support", "Требуется 5+ лет опыта в поддержке", False),
])
def test_filter_review_cases(title, text, ok):
    r = filters.reject_reason({"title": title, "text": text, "company": "", "salary": ""})
    assert (r is None) == ok, r


def test_salary_review_cases():
    assert filters.parse_salary("1500 USD/month, annual bonus 1000 USD") == (1500, "USD")
    assert filters.parse_salary("ЗП 35 000")[1] == "RUB"
    assert filters.parse_salary("$45K–$65K per year") == (65000 // 12, "USD")


def test_no_double_apply(monkeypatch):
    import agent
    con = db.connect()
    jid = db.add_job(con, {"url": "u1", "source": "hh.ru", "title": "T"}, status="sent")
    got = []

    class A:
        def submit(self, *a):
            got.append(a)
    monkeypatch.setattr(agent, "APPLIER", A())
    agent.queue_apply(con, jid, "u1", "", "T", "ru")
    second = agent.queue_apply(con, jid, "u1", "", "T", "ru")
    assert len(got) == 1 and "Уже" in second


def test_mail_cursor_waits_when_gemini_fails(monkeypatch):
    import mailman
    con = db.connect()
    monkeypatch.setattr(mailman, "configured", lambda: True)
    monkeypatch.setattr(mailman, "fetch_new", lambda c: [
        {"uid": 5, "from": "hr@acme.io", "from_name": "HR", "subject": "Interview", "text": "interview", "links": []}])
    monkeypatch.setattr(mailman, "classify", lambda m, jobs: None)
    monkeypatch.setattr(mailman.time, "sleep", lambda s: None)
    mailman.check_mail(con)
    assert int(db.kv_get(con, "mail_last_uid", 0) or 0) == 0          # letter will be read again


def test_busy_models_are_not_daily_quota(monkeypatch):
    """One model out of daily quota + the others busy (503) -> no QuotaExhausted, just None (retry later)."""
    def post(url, json=None, timeout=None, headers=None):
        return _q429("day", 30000) if "m-smart" in url else Resp(503, text="busy")
    monkeypatch.setattr(llm.requests, "post", post)
    llm._skip_until.clear(); llm._day_until.clear()
    assert llm.generate("s", "u") is None


def test_groq_backup_when_gemini_busy(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "k")

    class G:
        status_code = 200
        text = ""

        def json(self):
            return {"choices": [{"message": {"content": '{"ok": 1}'}}]}

    def post(url, json=None, timeout=None, headers=None):
        return G() if "groq" in url else Resp(503, text="busy")
    monkeypatch.setattr(llm.requests, "post", post)
    llm._skip_until.clear(); llm._day_until.clear(); llm._groq_skip.clear()
    monkeypatch.setattr(llm, "_groq_models", ["openai/gpt-oss-120b"])
    assert llm.generate_json("s", "u", {"type": "OBJECT", "properties": {}}) == {"ok": 1}


def test_gemini_down_goes_straight_to_groq(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "k")
    calls = []

    class G:
        status_code = 200
        text = ""

        def json(self):
            return {"choices": [{"message": {"content": "ok"}}]}

    def post(url, json=None, timeout=None, headers=None):
        calls.append(url)
        return G() if "groq" in url else Resp(503, text="busy")
    monkeypatch.setattr(llm.requests, "post", post)
    monkeypatch.setattr(llm, "_groq_models", ["g"])
    llm._skip_until.clear(); llm._groq_skip.clear(); llm._gemini_down[0] = 0
    assert llm.generate("s", "u") == "ok"           # first call: Gemini fails, then Groq
    calls.clear()
    assert llm.generate("s", "u") == "ok"           # second call: straight to Groq
    assert all("groq" in c for c in calls)
    llm._gemini_down[0] = 0


def test_screen_batch_survives_broken_backup_answer(monkeypatch):
    monkeypatch.setattr(llm, "generate_json", lambda *a, **k: {"results": ["oops", {"id": "0", "score": 70}]})
    out = screener.screen_batch([{"source": "hh.ru", "title": "QA", "url": "u", "text": "x"}])
    assert 0 in out and out[0]["score"] == 70
