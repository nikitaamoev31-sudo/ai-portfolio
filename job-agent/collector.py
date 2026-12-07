"""Collector agent: hh.ru RSS, We Work Remotely RSS, public Telegram channels, global remote boards (JSON APIs).
No LLM here - pure fetching and parsing."""
from __future__ import annotations

import html
import logging
import os
import random
import re
import time
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from xml.etree import ElementTree as ET

import requests

import settings

log = logging.getLogger("collector")
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
S = requests.Session()
S.headers.update({"User-Agent": UA, "Accept-Language": "ru,en;q=0.8"})


def strip_html(s: str) -> str:
    s = re.sub(r"<(br|/p|/li|/div|/h\d)[^>]*>", "\n", s or "", flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    return re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n", s)).strip()


_blocked: dict = {}   # host -> time when it started refusing us (403/429/captcha)
BLOCK_PAUSE = 6 * 3600


def host_of(url: str) -> str:
    return url.split("/")[2] if "//" in url else url


def get(url: str, timeout=20):
    host = host_of(url)
    if time.time() - _blocked.get(host, 0) < BLOCK_PAUSE:
        return None
    for attempt in range(2):
        try:
            r = S.get(url, timeout=timeout)
            if r.status_code == 200 and "captcha" not in r.url.lower():
                return r.text
            log.warning("HTTP %s for %s", r.status_code, url[:90])
            if r.status_code in (403, 429) or "captcha" in r.url.lower():
                _blocked[host] = time.time()   # stop hammering this site for a while
                log.warning("%s refuses requests, pausing it for %d h", host, BLOCK_PAUSE // 3600)
                return None
        except requests.RequestException as e:
            log.warning("request failed %s: %s", url[:90], e)
        time.sleep(2)
    return None


def too_old(dt) -> bool:
    if not dt:
        return True
    return datetime.now(timezone.utc) - dt > timedelta(hours=settings.MAX_AGE_HOURS)


# ---------------- hh.ru ----------------
HH_DESC_RE = {
    "company": re.compile(r"Вакансия компании:\s*(.+?)</p>", re.S),
    "salary": re.compile(r"уровень месячного дохода:\s*(.+?)</p>", re.S),
    "region": re.compile(r"Регион:\s*(.+?)</p>", re.S),
}


def parse_hh_rss(xml_text: str):
    out = []
    root = ET.fromstring(xml_text)
    for it in root.iter("item"):
        desc = it.findtext("description") or ""
        f = {k: (m.group(1).strip() if (m := rx.search(desc)) else "") for k, rx in HH_DESC_RE.items()}
        try:
            dt = datetime.fromisoformat(it.findtext("pubDate"))
        except (TypeError, ValueError):
            dt = None
        out.append({
            "source": "hh.ru",
            "url": (it.findtext("link") or "").split("?")[0],
            "title": html.unescape(it.findtext("title") or "").strip(),
            "company": html.unescape(f["company"]),
            "salary": html.unescape(f["salary"]),
            "region": html.unescape(f["region"]),
            "published": dt.isoformat() if dt else "",
            "_dt": dt,
            "text": "",
        })
    return out


class _HHPage(HTMLParser):
    """Pulls text of elements with data-qa in WANT from a vacancy page."""
    WANT = {"vacancy-description", "vacancy-experience", "vacancy-salary", "work-formats-text",
            "vacancy-view-employment-mode", "vacancy-view-raw-address"}

    def __init__(self):
        super().__init__()
        self.stack = []      # (tag, qa or None)
        self.buf = {}

    def handle_starttag(self, tag, attrs):
        if tag in ("br", "img", "input", "meta", "link", "hr"):
            if tag == "br":
                self._add("\n")
            return
        qa = dict(attrs).get("data-qa")
        self.stack.append((tag, qa if qa in self.WANT else None))
        if tag in ("p", "li", "div"):
            self._add("\n")

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        self._add(data)

    def _add(self, s):
        for _, qa in self.stack:
            if qa:
                self.buf[qa] = self.buf.get(qa, "") + s


def hh_api_details(url: str) -> str:
    """Fallback: public hh API. Needs HH_USER_AGENT in .env, e.g. JobAgent/1.0 (your@mail)."""
    ua = os.environ.get("HH_USER_AGENT")
    m = re.search(r"/vacancy/(\d+)", url)
    if not ua or not m:
        return ""
    try:
        r = S.get(f"https://api.hh.ru/vacancies/{m.group(1)}", headers={"HH-User-Agent": ua}, timeout=20)
        if r.status_code != 200:
            log.warning("hh api HTTP %s", r.status_code)
            return ""
        v = r.json()
    except (requests.RequestException, ValueError):
        return ""
    sal = v.get("salary") or {}
    head = [f"Опыт: {(v.get('experience') or {}).get('name', '')}",
            f"Зарплата: {sal.get('from') or ''}-{sal.get('to') or ''} {sal.get('currency') or ''}",
            "Формат: " + ", ".join(w.get("name", "") for w in v.get("work_format") or [])]
    return ("\n".join(head) + "\n" + strip_html(v.get("description", "")))[:4500]


def hh_details(url: str) -> str:
    api = hh_api_details(url)               # official public API: no HTML scraping when HH_USER_AGENT is set
    if len(api) > 200:
        return api
    time.sleep(random.uniform(1.5, 3.5))   # look like a person, not a crawler
    page = get(url)
    if not page:
        return hh_api_details(url)
    p = _HHPage()
    try:
        p.feed(page)
    except Exception:  # malformed html — use what we have
        pass
    parts = []
    for qa, label in (("vacancy-salary", "Зарплата"), ("vacancy-experience", "Опыт"),
                      ("work-formats-text", "Формат"), ("vacancy-view-employment-mode", "Занятость")):
        if p.buf.get(qa):
            parts.append(f"{label}: {' '.join(p.buf[qa].split())}")
    desc = re.sub(r"\n\s*\n+", "\n", p.buf.get("vacancy-description", "")).strip()
    text = "\n".join(parts + [desc]).strip()
    return text[:4500] if desc else (hh_api_details(url) or text)


def collect_hh():
    jobs, ok = [], 0
    urls = settings.hh_rss_urls()
    for url in urls:
        x = get(url)
        if x:
            try:
                jobs += parse_hh_rss(x)
                ok += 1
            except ET.ParseError:
                log.warning("hh rss parse error (captcha?) %s", url[:80])
        time.sleep(random.uniform(2, 4))
    if urls and not ok:
        raise RuntimeError("hh.ru не ответил ни на один запрос (сеть или капча)")
    return jobs


# ---------------- We Work Remotely ----------------
def parse_wwr_rss(xml_text: str):
    out = []
    root = ET.fromstring(xml_text)
    for it in root.iter("item"):
        raw_title = it.findtext("title") or ""
        company, _, title = raw_title.partition(": ")
        if not title:
            company, title = "", raw_title
        try:
            dt = parsedate_to_datetime(it.findtext("pubDate"))
        except (TypeError, ValueError):
            dt = None
        out.append({
            "source": "weworkremotely",
            "url": it.findtext("link") or it.findtext("guid") or "",
            "title": html.unescape(title).strip(),
            "company": html.unescape(company).strip(),
            "salary": "",
            "region": (it.findtext("region") or "").strip(),
            "published": dt.isoformat() if dt else "",
            "_dt": dt,
            "text": strip_html(it.findtext("description") or "")[:4500],
        })
    return out


def collect_wwr():
    jobs, ok = [], 0
    for url in settings.WWR_FEEDS:
        x = get(url)
        if not x:
            continue
        try:
            for j in parse_wwr_rss(x):
                if any(r in j["region"].lower() for r in settings.WWR_OK_REGIONS) and \
                        any(k in " " + j["title"].lower() + " " for k in settings.GLOBAL_KEYWORDS):
                    jobs.append(j)
            ok += 1
        except ET.ParseError:
            log.warning("wwr rss parse error %s", url)
    if settings.WWR_FEEDS and not ok:
        raise RuntimeError("We Work Remotely не ответил")
    return jobs


# ---------------- Telegram channels ----------------
class _TGPage(HTMLParser):
    VOID = {"br", "img", "hr", "input", "meta", "link", "source", "wbr"}

    def __init__(self):
        super().__init__()
        self.posts = []
        self.cur = None
        self.depth = 0          # >0 while inside the message text block

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = " " + (a.get("class") or "") + " "
        if " tgme_widget_message " in cls and a.get("data-post"):
            self.cur = {"post": a["data-post"], "text": "", "dt": None}
            self.posts.append(self.cur)
            self.depth = 0
        if self.cur is None:
            return
        if tag == "time" and a.get("datetime"):
            try:
                self.cur["dt"] = datetime.fromisoformat(a["datetime"])
            except ValueError:
                pass
        if tag in self.VOID:
            if tag == "br" and self.depth:
                self.cur["text"] += "\n"
            return
        if self.depth:
            self.depth += 1
        elif " tgme_widget_message_text " in cls:
            self.depth = 1

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)   # void tags never change depth

    def handle_endtag(self, tag):
        if self.depth and tag not in self.VOID:
            self.depth -= 1

    def handle_data(self, data):
        if self.cur is not None and self.depth:
            self.cur["text"] += data


TG_KW_RE = re.compile(r"(?i)(" + "|".join(re.escape(k) for k in settings.TG_KEYWORDS) + r")")


def parse_tg_page(page: str, channel: str):
    p = _TGPage()
    p.feed(page)
    out = []
    for post in p.posts:
        text = post["text"].strip()
        if len(text) < 60:
            continue
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        meaningful = [ln for ln in lines if re.search(r"[A-Za-zА-Яа-яЁё]{3,}", re.sub(r"#\S+", "", ln))]
        first = (meaningful or lines or [""])[0][:120]
        out.append({
            "source": f"tg:{channel}",
            "url": f"https://t.me/{post['post']}",
            "title": first,
            "company": "",
            "salary": "",
            "region": "",
            "published": post["dt"].isoformat() if post["dt"] else "",
            "_dt": post["dt"],
            "text": text[:4500],
        })
    return out


def collect_tg():
    jobs, ok = [], 0
    for ch in settings.TG_CHANNELS:
        page = get(f"https://t.me/s/{ch}")
        if not page:
            continue
        posts = parse_tg_page(page, ch)
        if posts:
            ok += 1
        else:
            log.warning("telegram channel %s: no posts (renamed or closed?)", ch)
        jobs += [j for j in posts if TG_KW_RE.search(j["text"])]
        time.sleep(1)
    if settings.TG_CHANNELS and not ok:
        raise RuntimeError("Telegram-каналы недоступны")
    return jobs


# ---------------- Habr Career (RSS) ----------------
def parse_habr_rss(xml_text: str):
    out = []
    for it in ET.fromstring(xml_text).iter("item"):
        raw = html.unescape(it.findtext("title") or "").strip()
        m = re.match(r"(?:Требуется\s+)?«?(.+?)»?\s*(?:\(|$)", raw)
        title = (m.group(1) if m else raw)[:200]
        company = (it.findtext("author") or "").strip()
        try:
            dt = parsedate_to_datetime(it.findtext("pubDate"))
        except (TypeError, ValueError):
            dt = None
        out.append({"source": "habr", "url": (it.findtext("link") or it.findtext("guid") or "").strip(),
                    "title": title, "company": company, "salary": "", "region": "",
                    "published": dt.isoformat() if dt else "", "_dt": dt,
                    "text": (raw + "\n" + strip_html(it.findtext("description") or ""))[:4500]})
    return out


def collect_habr():
    jobs, ok = [], 0
    for url in settings.HABR_FEEDS:
        x = get(url)
        if not x:
            continue
        try:
            jobs += parse_habr_rss(x)
            ok += 1
        except ET.ParseError:
            log.warning("habr rss parse error %s", url[:80])
    if settings.HABR_FEEDS and not ok:
        raise RuntimeError("Хабр Карьера не ответила")
    seen = set()
    return [j for j in jobs if j["url"] and not (j["url"] in seen or seen.add(j["url"]))]


# ---------------- Global remote boards (JSON APIs) ----------------
def _dt_any(v):
    if v in (None, ""):
        return None
    try:
        if isinstance(v, (int, float)) or str(v).isdigit():
            v = float(v)
            if v > 1e12:
                v /= 1000
            return datetime.fromtimestamp(v, timezone.utc)
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00").replace(" ", "T", 1))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (ValueError, OSError):
        return None


def _salary(lo, hi, cur="USD"):
    lo, hi = lo or "", hi or ""
    if not (lo or hi):
        return ""
    return f"{lo}-{hi} {cur or 'USD'} per year" if (str(hi or lo).isdigit() and int(hi or lo) > 20000) \
        else f"{lo}-{hi} {cur or 'USD'}"


def _norm(source, url, title, company, location, published, text, salary="", tags=""):
    dt = _dt_any(published)
    loc = location if isinstance(location, str) else ", ".join(map(str, location or []))
    tags = tags if isinstance(tags, str) else ", ".join(map(str, tags or []))
    return {"source": source, "url": url or "", "title": html.unescape(title or "").strip(),
            "company": html.unescape(company or "").strip(), "salary": salary or "", "region": loc,
            "published": dt.isoformat() if dt else "", "_dt": dt, "_tags": tags,
            "text": (f"Location: {loc or 'not stated'}\nTags: {tags}\n" + strip_html(text or ""))[:4500]}


def _parse_global(name, data):
    out = []
    if name == "remotive":
        for j in data.get("jobs", []):
            out.append(_norm(name, j.get("url"), j.get("title"), j.get("company_name"),
                             j.get("candidate_required_location"), j.get("publication_date"),
                             j.get("description"), j.get("salary"), j.get("tags")))
    elif name == "remoteok":
        for j in data if isinstance(data, list) else []:
            if not isinstance(j, dict) or not j.get("position"):
                continue
            out.append(_norm(name, j.get("url"), j.get("position"), j.get("company"), j.get("location"),
                             j.get("epoch") or j.get("date"), j.get("description"),
                             _salary(j.get("salary_min"), j.get("salary_max")), j.get("tags")))
    elif name == "himalayas":
        for j in data.get("jobs", []):
            out.append(_norm(name, j.get("applicationLink") or j.get("guid"), j.get("title"), j.get("companyName"),
                             j.get("locationRestrictions") or "worldwide", j.get("pubDate"),
                             j.get("description") or j.get("excerpt"),
                             _salary(j.get("minSalary"), j.get("maxSalary"), j.get("currency")),
                             j.get("categories")))
    elif name == "jobicy":
        for j in data.get("jobs", []):
            out.append(_norm(name, j.get("url"), j.get("jobTitle"), j.get("companyName"), j.get("jobGeo"),
                             j.get("pubDate"), j.get("jobDescription") or j.get("jobExcerpt"),
                             _salary(j.get("annualSalaryMin"), j.get("annualSalaryMax"), j.get("salaryCurrency")),
                             j.get("jobIndustry")))
    elif name == "workingnomads":
        for j in data if isinstance(data, list) else []:
            out.append(_norm(name, j.get("url"), j.get("title"), j.get("company_name"), j.get("location"),
                             j.get("pub_date"), j.get("description"), "", j.get("tags")))
    elif name == "arbeitnow":
        for j in data.get("data", []):
            if not j.get("remote"):
                continue
            out.append(_norm(name, j.get("url"), j.get("title"), j.get("company_name"), j.get("location"),
                             j.get("created_at"), j.get("description"), "", j.get("tags")))
    return out


def _global_ok(j) -> bool:
    blob = (" " + j["title"] + " " + j.get("_tags", "") + " ").lower()
    if not any(k in blob for k in settings.GLOBAL_KEYWORDS):
        return False
    loc = (j.get("region") or "").lower()
    if not loc or any(k in loc for k in settings.GLOBAL_OK_LOCATIONS):
        return True
    return not any(k in loc for k in settings.GLOBAL_BAD_LOCATIONS)


def collect_global():
    import json
    jobs, ok, seen = [], 0, set()
    for name, urls in settings.GLOBAL_SOURCES.items():
        n = 0
        for url in urls:
            raw = get(url, timeout=30)
            if not raw:
                continue
            try:
                items = _parse_global(name, json.loads(raw))
            except (ValueError, AttributeError, TypeError) as e:
                log.warning("%s parse error: %s", name, e)
                continue
            ok += 1
            for j in items:
                if j["url"] and j["url"] not in seen and _global_ok(j):
                    seen.add(j["url"])
                    jobs.append(j)
                    n += 1
            time.sleep(1)
        log.info("global/%s: %d relevant", name, n)
    if settings.GLOBAL_SOURCES and not ok:
        raise RuntimeError("Глобальные площадки не ответили")
    return jobs


SOURCES = (("hh.ru", "collect_hh"), ("weworkremotely", "collect_wwr"), ("telegram", "collect_tg"),
           ("habr", "collect_habr"), ("global", "collect_global"))



def collect_all(report: dict | None = None):
    """Returns fresh jobs. Fills report[source] = item count, or -1 if the source crashed."""
    jobs = []
    report = report if report is not None else {}
    for name, fn in SOURCES:
        if name == "weworkremotely" and not settings.WWR_FEEDS:
            continue          # source switched off in settings
        try:
            got = globals()[fn]()
            report[name] = len(got)
            log.info("%s: %d items", name, len(got))
            jobs += got
        except Exception as e:  # one broken source must not stop the rest
            report[name] = -1
            log.exception("source %s failed: %s", name, e)
    return [j for j in jobs if j["url"] and not too_old(j.get("_dt"))]
