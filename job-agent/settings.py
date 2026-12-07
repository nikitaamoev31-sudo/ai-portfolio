"""Search settings. Edit freely: queries, channels, thresholds."""
from urllib.parse import quote

SCAN_INTERVAL_HOURS = 2        # how often to collect vacancies
MAIL_INTERVAL_MIN = 20         # how often the mailman checks Gmail for replies
MIN_SCORE = 60                 # cards below this score are not sent
MAX_AGE_HOURS = 7 * 24         # only vacancies published in the last 7 days
MIN_SALARY_RUB = 80_000        # hard floor when a salary is stated
MIN_SALARY_USD = 1_000
GEMINI_PAUSE_SEC = 4.5         # pause between Gemini calls: keeps us under 15 requests/minute

# Model chains per agent (free tier, checked 2026-11-25). When a model hits its daily limit or is overloaded,
# the next one in the chain is used. gemini-3-flash-preview is the smartest but allows only 20 requests a day,
# so it is reserved for writing and reviewing letters.
MODELS = {
    "screen": ["gemini-flash-lite-latest", "gemini-3.1-flash-lite", "gemini-3-flash-preview"],
    "write": ["gemini-3-flash-preview", "gemini-flash-lite-latest", "gemini-3.1-flash-lite"],
    "review": ["gemini-3-flash-preview", "gemini-flash-lite-latest", "gemini-3.1-flash-lite"],
    "mail": ["gemini-flash-lite-latest", "gemini-3.1-flash-lite", "gemini-3-flash-preview"],
}
MAX_SCORED_PER_RUN = 90        # max vacancies screened by the LLM per scan
SCREEN_BATCH = 6               # vacancies per Gemini request

# --- hh.ru (RSS) -------------------------------------------------------------
HH_TEXTS = [
    "техподдержка OR \"технической поддержки\" OR \"support engineer\"",
    "n8n OR \"AI-автоматизац\" OR \"ИИ-агент\" OR \"автоматизация бизнес-процессов\" OR LLM",
    "python junior OR \"python-разработчик\"",
    "\"SQL\" аналитик junior",
    "\"java junior\" OR \"junior java\"",
    "QA OR тестировщик junior",
    "интегратор OR \"внедрение\" crm",
    "\"технический специалист\" OR \"специалист по внедрению\" OR helpdesk",
    "frontend junior OR \"веб-разработчик\" OR верстальщик",
    "\"аналитик данных\" OR \"BI-аналитик\" OR \"продуктовый аналитик\" junior",
    "prompt OR \"AI-разработчик\" OR \"ИИ-разработчик\" OR chatbot",
]


def hh_rss_urls():
    base = "https://hh.ru/search/vacancy/rss?order_by=publication_time&search_period=7"
    urls = []
    for t in HH_TEXTS:
        q = quote(t)
        # Georgia, any format (many are remote / Tbilisi)
        urls.append(f"{base}&area=28&text={q}")
        # Remote vacancies across hh, no experience, salary floor (unstated salary still included)
        urls.append(f"{base}&work_format=REMOTE&experience=noExperience&salary={MIN_SALARY_RUB}&text={q}")
        # 1-3 years too: he wants to apply even when the stated experience is above his own
        urls.append(f"{base}&work_format=REMOTE&experience=between1And3&salary={MIN_SALARY_RUB}&text={q}")
    return urls


# --- We Work Remotely (RSS with full text) -----------------------------------
# Off: applying on We Work Remotely now needs a paid account. Put the feeds back here to re-enable:
#   https://weworkremotely.com/categories/remote-customer-support-jobs.rss
#   https://weworkremotely.com/categories/remote-back-end-programming-jobs.rss
WWR_FEEDS: list = [
    "https://weworkremotely.com/categories/remote-customer-support-jobs.rss",
    "https://weworkremotely.com/categories/remote-back-end-programming-jobs.rss",
    "https://weworkremotely.com/categories/remote-full-stack-programming-jobs.rss",
    "https://weworkremotely.com/categories/remote-front-end-programming-jobs.rss",
]
WWR_OK_REGIONS = ("anywhere", "worldwide", "europe", "emea", "georgia")

# --- Telegram channels (public web preview t.me/s/<name>) ---------------------
# checked live on 2026-11-24
TG_CHANNELS = ["normrabota", "habr_career", "jun_jobs", "remocate", "zarubezhom_jobs"]
TG_KEYWORDS = ("поддерж", "support", "python", "n8n", "автоматиз", "automation", " ai ", "ai-",
               "ии-", " ии ", "llm", "sql", "java", "qa ", "тестиров", "аналитик", "analyst",
               "junior", "джун", "интегра", "integration")

# --- hard filter (no AI) ------------------------------------------------------
STOP_TITLE = (
    "senior", "sr.", "lead", "head of", "principal", "staff ", "architect", "director",
    "старш", "ведущ", "руководител", "тимлид", "middle+",
    "intern", "internship", "trainee", "стаж", "practice", "werkstudent", "working student",
    "sales", "продаж", "account executive", "sdr", "bdr", "оператор call", "колл-центр",
    "таргетолог", "smm", "копирайтер",
)
BLACKLIST_COMPANIES = ("aston", "астон")
US_ONLY_MARKERS = ("us only", "usa only", "u.s. only", "must be located in the us",
                   "authorized to work in the united states", "us citizens", "us-based only",
                   "eu citizens only", "uk only", "right to work in the uk")

# --- Global remote job boards (free public JSON APIs) -------------------------
GLOBAL_SOURCES = {
    "remotive": ["https://remotive.com/api/remote-jobs?category=software-dev&limit=150",
                 "https://remotive.com/api/remote-jobs?category=customer-support&limit=100",
                 "https://remotive.com/api/remote-jobs?category=qa&limit=100",
                 "https://remotive.com/api/remote-jobs?category=data&limit=100"],
    "remoteok": ["https://remoteok.com/api"],
    "himalayas": ["https://himalayas.app/jobs/api?limit=100", "https://himalayas.app/jobs/api?limit=100&offset=100"],
    "jobicy": ["https://jobicy.com/api/v2/remote-jobs?count=50&industry=dev",
               "https://jobicy.com/api/v2/remote-jobs?count=50&industry=supporting",
               "https://jobicy.com/api/v2/remote-jobs?count=50&industry=data-science"],
    "workingnomads": ["https://www.workingnomads.com/api/exposed_jobs/"],
    "arbeitnow": ["https://www.arbeitnow.com/api/job-board-api"],
}
# a vacancy from a global board is kept only if its title/tags contain one of these
GLOBAL_KEYWORDS = ("support", "helpdesk", "help desk", "customer success", "technical", "python", "java",
                   "automation", "n8n", "zapier", "make.com", "integration", "ai ", "ai-", "llm", "prompt",
                   "sql", "data analyst", "analyst", "qa", "test", "junior", "entry", "react", "frontend",
                   "front-end", "web developer", "backend", "back-end", "implementation", "no-code", "low-code")
# location must be open to Georgia/Europe/worldwide
GLOBAL_OK_LOCATIONS = ("worldwide", "anywhere", "global", "europe", "emea", "georgia", "eastern europe",
                       "cet", "remote")
GLOBAL_BAD_LOCATIONS = ("usa", "united states", "us only", "u.s.", "canada", "latam", "latin america",
                        "americas", "uk only", "india", "philippines", "australia", "brazil", "mexico")

# --- Paid boards / channels: the agent reads the public preview, then looks for the same job on the employer's
# own careers page (free ATS APIs) so you can apply directly. Add paid Telegram channel usernames here
# (their public t.me/s/<name> preview must be open) and put them into TG_CHANNELS too.
PAID_SOURCES = {"weworkremotely"}
PAID_TG_CHANNELS: set = set()

# --- Auto-apply (applier.py) ----------------------------------------------------
AUTO_APPLY = True              # apply by itself to good matches (otherwise only on the "Откликнуться за меня" button)
AUTO_APPLY_MIN_SCORE = 60      # auto-apply only from this score; lower cards wait for your button
AUTO_APPLY_DAILY_LIMIT = 50    # max automatic applications per day (protects your hh.ru account)

# --- cheap pre-LLM filters ---------------------------------------------------------
MAX_YEARS_REQUIRED = 4         # "5+ years of experience" -> dropped without Gemini
FOREIGN_LANGS = ("german", "deutsch", "french", "français", "spanish", "español", "italian", "dutch", "portuguese",
                 "polish", "turkish", "farsi", "persian", "cantonese", "mandarin", "japanese", "korean", "vietnamese",
                 "arabic", "hebrew", "thai", "swedish", "norwegian", "danish", "finnish", "czech", "greek", "romanian",
                 "hungarian", "ukrainian speaking", "немецк", "испанск", "французск", "итальянск", "китайск")

# --- Responder: answers to employers, questionnaires, test tasks, daily report --------------
AUTO_REPLY = True              # answer positive replies / questions / invitations by itself
FILL_FORMS = True              # fill questionnaire links by itself
AUTO_REPLY_DAILY_LIMIT = 20
AVAILABILITY = "будни 11:00–20:00 по Тбилиси (UTC+4), это 10:00–19:00 по Москве; могу подстроиться под время команды"
REPORT_HOUR = 21               # daily report in Telegram at this local hour
RAISE_RESUMES = True           # press "Поднять в поиске" on hh.ru every 4 hours (free, no Gemini)

# --- Habr Career (RSS): product IT teams; qid=3 junior, qid=4 middle (filtered by rules/Gemini anyway) ---
HABR_FEEDS = [
    "https://career.habr.com/vacancies/rss?remote=true&qid=3&type=all&sort=date",
    "https://career.habr.com/vacancies/rss?remote=true&type=all&sort=date&q=" + quote("поддержка OR support OR n8n OR SQL"),
]
