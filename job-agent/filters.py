"""Rule filter: cheap checks before any AI call."""
from __future__ import annotations

import re

import safety
import settings

NUM_RE = re.compile(r"\d[\d\s  ]*\d|\d")


def parse_salary(s: str):
    """-> (max_amount, currency) or (None, None). currency in {'RUB','USD','EUR', other}."""
    if not s:
        return None, None
    low = s.lower()
    if "не указан" in low:
        return None, None
    low_k = re.sub(r"(\d)\s*k\b", r"\g<1>000", low)          # 45k -> 45000
    nums = [int(re.sub(r"\D", "", n)) for n in NUM_RE.findall(low_k)]
    hourly = any(w in low for w in ("в час", "per hour", "/hr", "/hour", "p/hour"))
    nums = [n for n in nums if n >= (5 if hourly else 100)]
    if not nums:
        return None, None
    if "₽" in s or "руб" in low or "rur" in low or "rub" in low:
        cur = "RUB"
    elif "$" in s or "usd" in low or "долл" in low:
        cur = "USD"
    elif "€" in s or "eur" in low or "евро" in low:
        cur = "EUR"
    elif re.search(r"[а-яё]", low) and max(nums) >= 10000:
        cur = "RUB"
    else:
        cur = "OTHER"
    amount = max(nums)
    yearly = any(w in low for w in ("в год", "per year", "/yr", "a year", "yearly", "per annum", "annually"))
    if yearly or ("annual" in low and amount >= (300_000 if cur == "RUB" else 12_000)):
        amount //= 12
    if hourly:
        amount *= 160
    return amount, cur


def reject_reason(job: dict) -> str | None:
    title = " " + job["title"].lower() + " "
    for w in settings.STOP_TITLE:
        k = w.strip()
        if re.fullmatch(r"[a-z .+-]+", k):          # Latin: whole word only
            hit = re.search(r"(?<![a-z])" + re.escape(k) + r"(?![a-z])", title)
        else:                                        # Cyrillic stems: стаж -> стажёр, стажировка
            hit = re.search(r"(?<![а-яё])" + re.escape(k), title)
        if hit:
            return f"title:{k}"
    comp = job.get("company", "").lower()
    if any(b in comp for b in settings.BLACKLIST_COMPANIES):
        return "blacklist"
    amount, cur = parse_salary(job.get("salary", ""))
    if amount:
        if cur == "RUB" and amount < settings.MIN_SALARY_RUB:
            return f"salary:{amount}RUB"
        if cur in ("USD", "EUR") and amount < settings.MIN_SALARY_USD:
            return f"salary:{amount}{cur}"
    text = job.get("text", "").lower()
    if any(m in text for m in settings.US_ONLY_MARKERS):
        return "location"
    why = _hard_requirements(job)
    if why:
        return why
    lang = foreign_language(job)
    if lang:
        return f"lang:text-{lang}"
    hard, soft = safety.check(job)
    if hard:
        return f"scam:{hard}"
    job["_safety_flags"] = soft
    return None


YEARS_RE = re.compile(r"(?i)(?:at least|minimum|min\.?|от|не менее)?\s*(\d{1,2})\s*\+?\s*(?:-\s*\d+\s*)?"
                      r"(?:years?|yrs?|лет|года?)\s*(?:of\s+)?(?:\w+\s+){0,3}(?:experience|опыт)")
LANG_NEED_RE = None
COUNTRY_TITLE_RE = re.compile(r"\((?!remote|worldwide|anywhere|global|emea|europe|eu\b|cet|georgia|tbilisi|cis\b|"
                              r"снг|грузия|тбилиси|удал[её]нно|m/w/d|f/m/d|"
                              r"w/m/d|m/f/d|remote eligible)([a-z][a-z .,&-]{2,30})\)\s*$", re.I)


def _hard_requirements(job: dict) -> str | None:
    global LANG_NEED_RE
    if LANG_NEED_RE is None:
        langs = "|".join(re.escape(l) for l in settings.FOREIGN_LANGS)
        LANG_NEED_RE = re.compile(r"(?i)(fluent|native|business|proficient|excellent|strong|advanced|c1|c2|"
                                  r"bilingual|speaking|свободн\w*|владение)\W+(?:\w+\W+){0,3}(" + langs + r")|"
                                  r"(" + langs + r")\W+(?:\w+\W+){0,2}(is |are )?(required|mandatory|must|"
                                  r"fluent|native|c1|c2|обязател)")
    title, text = job.get("title", ""), job.get("text", "")
    t = title.lower()
    if any(l in t for l in settings.FOREIGN_LANGS) or re.search(r"(?i)bilingual|\b(de|fr|es|it|nl|pt|pl)/(de|fr|es|it|nl|pt|pl|en)\b", title):
        return "lang:title"
    m = COUNTRY_TITLE_RE.search(title)
    if m and not re.search(r"(?i)remote|anywhere|worldwide", m.group(1)):
        return f"country:{m.group(1).strip()[:20]}"
    for m in LANG_NEED_RE.finditer(text[:4000]):
        tail = text[m.end():m.end() + 50].lower()
        if not re.search(r"plus|nice to have|preferred|not required|не требуется|плюсом|будет плюсом|желательно|advantage",
                         tail + " " + text[max(0, m.start() - 30):m.start()].lower()):
            return "lang:" + (m.group(2) or m.group(3) or "")
    years = [int(mt.group(1)) for mt in YEARS_RE.finditer(text[:4000])
             if mt.group(1).isdigit() and int(mt.group(1)) < 20
             and not re.search(r"(?i)на рынке|in business|компани|company|we have|мы ", text[max(0, mt.start() - 25):mt.end()])]
    if years and min(years) >= settings.MAX_YEARS_REQUIRED:
        return f"years:{min(years)}+"
    return None


FOREIGN_WORDS = {
    "fr": (" le ", " la ", " les ", " des ", " vous ", " nous ", " avec ", " pour ", " est ", " une ", " sur ", " développeur"),
    "de": (" und ", " der ", " die ", " das ", " mit ", " für ", " wir ", " sie ", " ist ", " ihre ", " eine ", "(m/w/d)"),
    "es": (" el ", " los ", " las ", " con ", " para ", " una ", " somos ", " buscamos ", " del ", " por "),
    "it": (" il ", " gli ", " della ", " per ", " con ", " una ", " siamo ", " cerchiamo "),
    "pt": (" os ", " as ", " com ", " para ", " uma ", " somos ", " procuramos ", " não "),
    "nl": (" het ", " een ", " wij ", " voor ", " met ", " zijn ", " jouw ", " bent "),
}


def foreign_language(job: dict) -> str | None:
    blob = " " + re.sub(r"\s+", " ", (job.get("title", "") + " " + job.get("text", "")[:2500]).lower()) + " "
    if re.search(r"[а-яё]{4,}", blob):
        return None
    en = sum(blob.count(w) for w in (" the ", " and ", " you ", " with ", " for ", " our ", " are ", " will "))
    best = max(FOREIGN_WORDS, key=lambda k: sum(blob.count(w) for w in FOREIGN_WORDS[k]))
    score = sum(blob.count(w) for w in FOREIGN_WORDS[best])
    return best if score >= 6 and score > en * 1.5 else None
