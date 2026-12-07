"""Safety agent (no AI): catches scams, fraud schemes and employers likely not to pay, before any letter is written.
Hard patterns -> vacancy is dropped. Soft patterns -> warning on the card. The Screener (LLM) does a second check."""
from __future__ import annotations

import re
from urllib.parse import quote_plus

HARD = [  # (regex, reason)
    (r"(оплат\w*|внес\w*|купи\w*|приобрет\w*)\s+(за\s+)?(обучени|курс|материал|оборудовани|стартов|доступ)", "платить за обучение/старт"),
    (r"(залог|страховой взнос|регистрационный взнос|вступительный взнос|предоплат)", "просят деньги вперёд"),
    (r"\b(pay|purchase|buy)\b.{0,30}\b(training|equipment|starter kit|onboarding fee|registration fee)", "pay to start"),
    (r"(ставить|ставь|писать)\s+(лайк|отзыв|оценк)|лайки за деньги|отзывы за деньги", "лайки/отзывы за деньги"),
    (r"(принимать|приём|прием|получать)\s+(денежн\w+\s+)?(перевод|платеж|платёж)|на (свою|вашу|твою) карт|дроп|обнал",
     "приём переводов на свою карту (дропы)"),
    (r"(receive|process)\s+(payments|money transfers)\s+(to|into)\s+your", "money mule"),
    (r"(инвестируй|вложи(те)?\s+(от\s+)?\d|вложени[ея]\s+от\s+\d|арбитраж\s+(трафика|крипт)|p2p[\s-]?арбитраж|"
     r"торгов\w+\s+на\s+(бирже|форекс)\s+за\s+вас|доверительн\w+\s+управлени)", "инвестиции/арбитраж-схема"),
    (r"(доход|заработ\w*)\s+от\s+\d[\d\s]*\s*(₽|руб|\$)?\s*в\s+(день|сутки)", "«доход в день» — типичный развод"),
    (r"работа\s+(на|с)\s+телефона|без вложений и опыта|пассивн\w+ доход|сетевой маркетинг|mlm", "сетевой/лёгкий заработок"),
    (r"(первые|испытательн\w+)\s.{0,25}(без оплаты|бесплатно|не оплачива)", "испытательный срок без оплаты"),
    (r"unpaid\s+(trial|test period|probation)", "unpaid trial"),
    (r"оплата\s+(только\s+)?(после|по)\s+(сдачи|завершени|окончани)\w*\s+проект", "оплата только после проекта"),
]
SOFT = [
    (r"(пиши|писать|обращаться|резюме)\s+(в\s+)?(лс|личк|личные)|только\s+в\s+(telegram|телеграм|whatsapp|ватсап)", "контакт только в личке"),
    (r"(whatsapp|ватсап|вотсап)", "контакт через WhatsApp"),
    (r"(оплата|зарплата|выплаты)\s+(раз\s+в\s+месяц\s+)?по\s+результат", "оплата «по результату»"),
    (r"(процент|%)\s+(от\s+)?(сделк|продаж|привлеч)", "оплата процентом"),
    (r"(large|big|huge)\s+test\s+task|тестовое.{0,40}(5|6|7|8|10)\s*(дней|часов)", "большое тестовое без оплаты"),
    (r"@gmail\.com|@mail\.ru|@yandex\.ru|@outlook\.com", "почта компании на бесплатном домене"),
]
HARD_RE = [(re.compile(p, re.I), r) for p, r in HARD]
SOFT_RE = [(re.compile(p, re.I), r) for p, r in SOFT]
TG_USER_RE = re.compile(r"(?<![\w/])@[A-Za-z][\w]{4,}")


def check(job: dict) -> tuple[str | None, list[str]]:
    """-> (hard_reason or None, soft_flags)."""
    blob = f"{job.get('title', '')}\n{job.get('company', '')}\n{job.get('salary', '')}\n{job.get('text', '')}"
    for rx, why in HARD_RE:
        if rx.search(blob):
            return why, []
    soft = [why for rx, why in SOFT_RE if rx.search(blob)]
    # Telegram posts: no company name and only a personal @username to contact
    if str(job.get("source", "")).startswith("tg:") and not job.get("company") and TG_USER_RE.search(blob) \
            and not re.search(r"https?://(?!t\.me)", blob):
        soft.append("нет компании и сайта, только личный @контакт")
    return None, soft


def reviews_url(company: str, lang: str = "ru") -> str:
    """Search link for employee reviews: unpaid salaries, scam reports."""
    if lang == "ru":
        q = f'"{company}" отзывы сотрудников зарплата не платят OR задержка OR мошенники'
    else:
        q = f'"{company}" reviews glassdoor OR "not paid" OR scam'
    return "https://www.google.com/search?q=" + quote_plus(q)
