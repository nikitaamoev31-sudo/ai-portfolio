"""Reviewer agent: double-checks the screener's decision and the writer's letter, and fixes the letter.

Two layers:
1. Deterministic checks (free): length, forbidden phrases, language, emojis, numbers that appear nowhere
   in the profile or the posting (= invented facts).
2. LLM review (one call): adversarial second opinion on the decision + a corrected letter.
After the LLM fix the deterministic checks run again; whatever is still wrong is shown on the card.
"""
from __future__ import annotations

import re

import llm
from screener import PROFILE, posting_text
from writer import RULES

FORBIDDEN = ("excited", "passionate", "leverage", "dynamic", "fast learner", "quick learner",
             "i believe i would be", "готов приступить", "быстро обучаюсь", "заинтересовала ваша вакансия",
             "команда профессионалов", "в вашей компании", "уверен, что", "as an ai", "language model",
             "[", "{", "<", "к сожалению")
EMOJI_RE = re.compile("[\U0001F300-\U0001FAFF☀-➿]")
NUM_RE = re.compile(r"\d+(?:[.,]\d+)?")
CYR_RE = re.compile(r"[А-Яа-яЁё]")
LAT_RE = re.compile(r"[A-Za-z]")


def rule_issues(letter: str, job: dict, lang: str) -> list[str]:
    issues = []
    text = letter.strip()
    if not text:
        return ["пустое письмо"]
    low = text.lower()
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", text) if len(s.strip()) > 3]
    if len(sentences) > 6:
        issues.append(f"слишком длинное: {len(sentences)} предложений")
    if len(sentences) < 3:
        issues.append("слишком короткое")
    if len(text) > 1000:
        issues.append(f"{len(text)} символов (> 1000)")
    for w in FORBIDDEN:
        if w in low:
            issues.append(f"запрещённое: «{w}»")
    if "!" in text:
        issues.append("восклицательный знак")
    if EMOJI_RE.search(text):
        issues.append("эмодзи")
    if text.count("—") > 1:
        issues.append("много длинных тире")
    cyr, lat = len(CYR_RE.findall(text)), len(LAT_RE.findall(text))
    if lang == "ru" and cyr < lat:
        issues.append("язык письма не совпадает с вакансией (нужен русский)")
    if lang == "en" and cyr > lat * 0.2:
        issues.append("язык письма не совпадает с вакансией (нужен английский)")
    source = (PROFILE + " " + posting_text(job)).replace(" ", "").replace(" ", "")
    for n in set(NUM_RE.findall(text)):
        if n not in source and n.replace(",", ".") not in source:
            issues.append(f"число «{n}» не из профиля и не из вакансии")
    return issues


SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "decision_ok": {"type": "BOOLEAN"},
        "decision_issues": {"type": "ARRAY", "items": {"type": "STRING"}},
        "letter_issues": {"type": "ARRAY", "items": {"type": "STRING"}},
        "fixed_letter": {"type": "STRING"},
    },
    "required": ["decision_ok", "decision_issues", "letter_issues", "fixed_letter"],
}

SYSTEM = f"""You are the REVIEWER in a job-search team. Another agent decided the candidate should apply and another
agent wrote the message. Your job is to catch their mistakes.

CANDIDATE:
{PROFILE}

1) Decision: the candidate WANTS to apply even when skills, years or education are below the stated requirements —
   a missing tool (e.g. Flutter), "higher education", "1-3 years" are NOT reasons to reject, mention them only as
   notes. Reject (decision_ok=false) ONLY for hard blockers written explicitly in the posting: Senior/Lead level or
   4+ years, location he can't meet (US/EU/UK only, office/hybrid outside Tbilisi, Russian residents only),
   a required language he doesn't speak (anything except Russian and English) or fluent/C1+ English for constant calls,
   sales, scam signs, pay below 80 000 RUB / 1000 USD a month, non-IT work, internship.
   Quote the exact words from the posting in decision_issues (Russian). Never reject based on guesses or on what
   "is probably needed" — if it is not written, it is not a blocker.
2) Letter: check it against the rules below and against the facts. Any fact about the candidate that is not in the
   profile is a lie and must be removed. List problems in letter_issues (Russian, short).
   fixed_letter: the corrected full letter that satisfies every rule; if there were no problems, return it unchanged.

{RULES}"""


def review(job: dict, verdict: dict, letter: str) -> dict:
    """Returns {approved, decision_issues, letter, letter_issues, fixed}."""
    lang = verdict.get("vacancy_language", "")
    before = rule_issues(letter, job, lang)
    user = (posting_text(job) + f"\n\n=== SCREENER VERDICT ===\nscore={verdict.get('score')} reason={verdict.get('reason')}"
            f"\nred_flags={verdict.get('red_flags')}\n\n=== LETTER ===\n{letter}\n\n=== AUTOMATIC CHECKS FOUND ===\n"
            + ("\n".join(before) or "nothing"))
    lang_rule = {"ru": "The letter MUST be in Russian.", "en": "The letter MUST be in English."}.get(lang, "")
    res = llm.generate_json(SYSTEM + "\n" + lang_rule, user, SCHEMA, temperature=0.3, role="review")
    if not res:  # reviewer unavailable: keep the draft, show the rule check result
        return {"approved": True, "decision_issues": [], "letter": letter,
                "letter_issues": before, "fixed": False}
    fixed = (res.get("fixed_letter") or "").strip() or letter
    after = rule_issues(fixed, job, lang)
    if len(after) > len(before):  # the "fix" made it worse -> keep the original
        fixed, after = letter, before
    return {"approved": bool(res.get("decision_ok", True)),
            "decision_issues": [str(x) for x in res.get("decision_issues") or []],
            "letter": fixed, "letter_issues": after, "fixed": fixed != letter}
