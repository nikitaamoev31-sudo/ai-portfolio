"""Finder agent (no AI): for vacancies from paid boards/channels, finds the same job on the employer's own
careers page via free public ATS APIs (Greenhouse, Lever, Ashby, Workable, SmartRecruiters, Recruitee),
so you can apply directly without a paid subscription. Falls back to a ready search link."""
from __future__ import annotations

import json
import logging
import re
from difflib import SequenceMatcher
from urllib.parse import quote_plus

import collector
import settings

log = logging.getLogger("finder")
SUFFIX = re.compile(r"\b(inc|llc|ltd|gmbh|corp|corporation|co|company|limited|ag|sa|bv|oy|ab|plc|ооо|ао|пао|group|labs?|technologies|tech|hq)\b\.?", re.I)


def is_paid(job: dict) -> bool:
    src = str(job.get("source", ""))
    return src in settings.PAID_SOURCES or src.removeprefix("tg:") in settings.PAID_TG_CHANNELS


def slugs(company: str) -> list[str]:
    base = SUFFIX.sub(" ", company.lower())
    base = re.sub(r"[^a-z0-9\s-]", "", base).strip()
    if not base:
        return []
    words = base.split()
    out = ["".join(words), "-".join(words)]
    if len(words) > 1:
        out.append(words[0])
    return list(dict.fromkeys(s for s in out if len(s) >= 2))


def _sim(a: str, b: str) -> float:
    norm = lambda s: re.sub(r"[^a-z0-9а-яё ]", " ", s.lower())
    a, b = norm(a), norm(b)
    ta, tb = set(a.split()), set(b.split())
    jac = len(ta & tb) / max(1, len(ta | tb))
    return max(jac, SequenceMatcher(None, a, b).ratio())


def _json(url):
    raw = collector.get(url, timeout=15)
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


ATS = [  # (name, url template, function -> list of (title, url))
    ("greenhouse", "https://boards-api.greenhouse.io/v1/boards/{s}/jobs",
     lambda d: [(j.get("title", ""), j.get("absolute_url", "")) for j in (d or {}).get("jobs", [])]),
    ("lever", "https://api.lever.co/v0/postings/{s}?mode=json",
     lambda d: [(j.get("text", ""), j.get("hostedUrl", "")) for j in (d if isinstance(d, list) else [])]),
    ("ashby", "https://api.ashbyhq.com/posting-api/job-board/{s}",
     lambda d: [(j.get("title", ""), j.get("jobUrl", "")) for j in (d or {}).get("jobs", [])]),
    ("workable", "https://apply.workable.com/api/v1/widget/accounts/{s}",
     lambda d: [(j.get("title", ""), j.get("url", "")) for j in (d or {}).get("jobs", [])]),
    ("smartrecruiters", "https://api.smartrecruiters.com/v1/companies/{s}/postings",
     lambda d: [(j.get("name", ""), f"https://jobs.smartrecruiters.com/{j.get('company', {}).get('identifier', '')}/{j.get('id', '')}")
                for j in (d or {}).get("content", [])]),
    ("recruitee", "https://{s}.recruitee.com/api/offers/",
     lambda d: [(j.get("title", ""), j.get("careers_url", "")) for j in (d or {}).get("offers", [])]),
]


def find_direct(company: str, title: str) -> tuple[str, str] | None:
    """-> (url, ats_name) of the same job on the employer's own board, or None."""
    for s in slugs(company or ""):
        for name, tpl, parse in ATS:
            items = parse(_json(tpl.format(s=s)))
            if not items:
                continue
            best = max(items, key=lambda t: _sim(title, t[0]))
            score = _sim(title, best[0])
            log.info("finder %s/%s: best '%s' %.2f", name, s, best[0][:60], score)
            if score >= 0.6 and best[1]:
                return best[1], name
            return None          # company found on this ATS, but no such role there (already closed)
    return None


def search_url(company: str, title: str) -> str:
    q = f'"{company}" "{title}" careers OR jobs OR вакансия' if company else f'"{title}" careers apply'
    return "https://www.google.com/search?q=" + quote_plus(q)


def resolve(job: dict, company: str) -> dict:
    """-> {"direct": url|None, "ats": str, "search": url}"""
    res = {"direct": None, "ats": "", "search": search_url(company, job["title"])}
    if not company:
        return res
    try:
        hit = find_direct(company, job["title"])
    except Exception as e:     # never let the finder break the scan
        log.warning("finder failed for %s: %s", company, e)
        hit = None
    if hit:
        res["direct"], res["ats"] = hit
    return res
