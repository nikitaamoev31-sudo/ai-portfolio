"""Writer agent: drafts the application message from the profile and the posting."""
from __future__ import annotations

import llm
from screener import PROFILE, posting_text

RULES = """RULES:
- Language: the language of the posting (Russian or English).
- 4-5 short sentences, plain text, one paragraph. No greeting with an unknown name, no signature, no bullet points.
- Sentence 1: about the company's concrete task or product from the posting (not about the candidate).
- Sentence 2: ONE real case from the profile that best matches the posting (Sber B2B support, or an automation/AI project,
  or SQL/web freelance).
- Sentences 3-4: what he can take over in the first month, tied to the posting's duties. If the posting asks a direct
  question or a code word for applicants, answer it.
- Last sentence: offer a short call or a demo. Mention github.com/nikitaamoev31-sudo only for technical roles.
- Never start with a weakness ("no experience", "honestly", "к сожалению"). Never invent numbers, employers, tools or results:
  every fact must come from the profile or the posting.
- Forbidden words: "excited", "passionate", "leverage", "dynamic", "fast learner", "quick learner", "I believe I would be",
  "готов приступить", "быстро обучаюсь", "заинтересовала ваша вакансия", "команда профессионалов", "в вашей компании",
  "уверен, что", em-dash chains, emojis, exclamation marks.
- Sound like a real person writing carefully, not like a template."""

SYSTEM = f"""You are the WRITER in a job-search team. Write a short application message in the candidate's voice.

CANDIDATE (the only facts you may use about him):
{PROFILE}

{RULES}
Output only the message text."""


LANG = {"ru": "Russian", "en": "English"}


def write(job: dict, verdict: dict) -> str:
    lang = LANG.get(verdict.get("vacancy_language", ""), "the language of the posting")
    system = f"You MUST write the message ONLY in {lang}.\n\n" + SYSTEM
    hint = (f"\n\nScreener notes: role={verdict.get('role')}; key duties={'; '.join(verdict.get('key_duties', []))}; "
            f"language={verdict.get('vacancy_language')}")
    return (llm.generate(system, posting_text(job) + hint, temperature=0.7,
                         thinking="minimal", role="write") or "").strip()
