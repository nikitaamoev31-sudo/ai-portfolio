"""Screener agent: decides if a vacancy is worth applying to. Strict JSON output."""
from __future__ import annotations

import re
from pathlib import Path

import llm

_p = Path(__file__).parent / "profile.md"
PROFILE = (_p if _p.exists() else Path(__file__).parent / "profile.example.md").read_text(encoding="utf-8")

SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "score": {"type": "INTEGER"},
        "apply": {"type": "BOOLEAN"},
        "level_ok": {"type": "BOOLEAN"},
        "location_ok": {"type": "BOOLEAN"},
        "language_ok": {"type": "BOOLEAN"},
        "salary_ok": {"type": "BOOLEAN"},
        "is_it": {"type": "BOOLEAN"},
        "is_sales": {"type": "BOOLEAN"},
        "is_scam_risk": {"type": "BOOLEAN"},
        "vacancy_language": {"type": "STRING", "enum": ["ru", "en", "other"]},
        "company": {"type": "STRING"},
        "role": {"type": "STRING"},
        "salary": {"type": "STRING"},
        "key_duties": {"type": "ARRAY", "items": {"type": "STRING"}},
        "red_flags": {"type": "ARRAY", "items": {"type": "STRING"}},
        "reason": {"type": "STRING"},
    },
    "required": ["score", "apply", "level_ok", "location_ok", "language_ok", "salary_ok", "is_it",
                 "is_sales", "is_scam_risk", "vacancy_language", "company", "role", "salary",
                 "key_duties", "red_flags", "reason"],
}

SYSTEM = f"""You are the SCREENER in a job-search team. You screen one job posting for one candidate.
Be strict: a wasted application is worse than a missed one. Judge only by the posting text; never invent facts.
If the text is too short to judge a criterion, assume it is OK and lower the score a little.

CANDIDATE:
{PROFILE}

SCORING 0-100. Start from how well the duties match the candidate's real skills and experience, then:
- The candidate wants to apply even when skills, years or education are somewhat above his level: missing tools,
  "1-3 years", "higher education" only lower the score a little (5-10) and go to red_flags; they never set level_ok=false.
- level_ok=false only for Senior/Lead/Middle+ scope, 4+ years required, leading people/teams, or owning architecture.
- Judge only by what is written; never assume extra requirements (e.g. a local language) that the text doesn't state.
- location_ok=false if: US/EU/UK only, a work permit in a specific country, office or hybrid,
  "only residents of Russia", "only employment under Russian labor code, no work from abroad".
  +10 if worldwide / any country / contractor / ГПХ / самозанятость / ИП is stated.
- language_ok=false (and -40) if fluent/C1+/native English is required or the job is mostly live voice calls with US/UK clients.
  +5 for async / written communication.
- salary_ok=false if the stated pay is below 80 000 RUB or 1000 USD per month. Unstated pay is OK.
- is_it=false for non-IT work (billing, call-center, warehouse, SMM, copywriting, recruiting): score below 40.
- is_sales=true for sales, cold calling, account executive, SDR/BDR, "find clients", commission-heavy pay.
- is_scam_risk=true for: paying to start/training/equipment, likes/reviews/tasks for money, receiving money transfers,
  contact only via a personal Telegram/WhatsApp with no company, pay far above market with no experience,
  "29 000 - 185 000" style ranges (tiny base + commission), crypto/investment/arbitrage schemes, unpaid trial period,
  pay only after the whole project is finished, a "company" with no name, website or product described,
  vague duties with high pay, urgency pressure ("only today", "places are limited"), asking for passport/card data.
- Non-payment risk (employer may not pay): add to red_flags (do not set is_scam_risk by itself) when you see
  no legal entity / no contract or ГПХ mentioned for a freelance-like gig, pay "by results", huge unpaid test task,
  salary only in crypto from an unknown company, or the same posting reposted many times.
- Internship / trainee / unpaid -> apply=false.

apply=true only if score>=60 and level_ok, location_ok, salary_ok, is_it are true and is_sales, is_scam_risk are false.
Fill company, role, salary from the text ("" if unknown). key_duties: 3-5 short phrases from the posting.
red_flags: short phrases. reason: one sentence in Russian, max 180 chars, why it fits or not."""


def posting_text(job: dict) -> str:
    return (f"Source: {job['source']}\nTitle: {job['title']}\nCompany: {job.get('company', '')}\n"
            f"Salary: {job.get('salary', '')}\nRegion: {job.get('region', '')}\nURL: {job['url']}\n\n"
            f"{job.get('text', '')}")[:6000]


def screen(job: dict) -> dict | None:
    res = llm.generate_json(SYSTEM, posting_text(job), SCHEMA, role="screen")
    if not res:
        return None
    try:
        res["score"] = max(0, min(100, int(res.get("score", 0))))
    except (TypeError, ValueError):
        res["score"] = 0
    hard_stop = (not res.get("level_ok", True) or not res.get("location_ok", True)
                 or not res.get("salary_ok", True) or not res.get("is_it", True)
                 or res.get("is_sales") or res.get("is_scam_risk"))
    if hard_stop or res["score"] < 60:
        res["apply"] = False
    for k in ("company", "role", "salary", "reason", "vacancy_language"):
        res[k] = str(res.get(k) or "")
    for k in ("red_flags", "key_duties"):
        res[k] = [str(x) for x in (res.get(k) or [])]
    return res


# ---------------- batch mode: several vacancies in one request (fewer calls, faster) ----------------
BATCH_SCHEMA = {"type": "OBJECT", "properties": {"results": {"type": "ARRAY", "items": {
    "type": "OBJECT", "properties": {"id": {"type": "INTEGER"}, **SCHEMA["properties"]},
    "required": ["id"] + SCHEMA["required"]}}}, "required": ["results"]}
BATCH_SYSTEM = SYSTEM + """

You get SEVERAL postings, each starts with "### ID <n>". Judge each one separately and independently,
as if it were the only one. Return one result per posting with the same id. Never mix facts between postings."""


def _compact(job: dict, limit: int = 1800) -> str:
    """Title + key facts + the most useful part of the text (requirements first), to keep batches small."""
    text = job.get("text", "") or ""
    m = re.search(r"(?i)(requirements|qualifications|what you.ll need|you have|we.re looking for|требования|ожидаем|"
                  r"что мы ждём|кого мы ищем)", text)
    if m and m.start() > 300:
        text = text[:500] + "\n...\n" + text[m.start():]
    return (f"Source: {job['source']}\nTitle: {job['title']}\nCompany: {job.get('company', '')}\n"
            f"Salary: {job.get('salary', '')}\nRegion: {job.get('region', '')}\n\n{text[:limit]}")


def _post(res: dict) -> dict:
    try:
        res["score"] = max(0, min(100, int(res.get("score", 0))))
    except (TypeError, ValueError):
        res["score"] = 0
    hard_stop = (not res.get("level_ok", True) or not res.get("location_ok", True)
                 or not res.get("salary_ok", True) or not res.get("is_it", True)
                 or res.get("is_sales") or res.get("is_scam_risk"))
    if hard_stop or res["score"] < 60 or res.get("vacancy_language") not in ("ru", "en"):
        res["apply"] = False
    for k in ("company", "role", "salary", "reason", "vacancy_language"):
        res[k] = str(res.get(k) or "")
    for k in ("red_flags", "key_duties"):
        res[k] = [str(x) for x in (res.get(k) or [])]
    return res


def screen_batch(jobs: list[dict]) -> dict[int, dict]:
    """-> {index in jobs: verdict}. Postings missing from the answer are simply absent (retried next scan)."""
    if not jobs:
        return {}
    user = "\n\n".join(f"### ID {i}\n{_compact(j)}" for i, j in enumerate(jobs))
    res = llm.generate_json(BATCH_SYSTEM, user, BATCH_SCHEMA, role="screen", timeout=90) or {}
    out = {}
    results = res.get("results") if isinstance(res, dict) else None
    if isinstance(res, list):
        results = res
    for r in results if isinstance(results, list) else []:
        if not isinstance(r, dict):          # some backup models answer in a broken shape: skip, retried next scan
            continue
        i = r.get("id")
        if isinstance(i, str) and i.isdigit():
            i = int(i)
        if isinstance(i, int) and 0 <= i < len(jobs) and i not in out:
            out[i] = _post(r)
    return out
