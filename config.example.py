# ============================================================
#  ШАБЛОН НАСТРОЕК — скопируй в config.py и заполни своими данными
#  (config.py в git не попадает: в нём ключ и пароль)
# ============================================================

ANTHROPIC_API_KEY = "sk-ant-ЗАПОЛНИ"

LINKEDIN_EMAIL    = "you@example.com"
LINKEDIN_PASSWORD = "ЗАПОЛНИ"

MY_NAME = "Зухур"
MY_SIGNATURE = "Zukhur"          # подпись в письмах (они на английском)
MY_ROLE = "Business Analyst"

# Единственный источник фактов о кандидате для генератора сообщений.
# Модели прямо запрещено выходить за пределы этого блока, поэтому чем
# конкретнее здесь, тем предметнее получаются письма. Взято из резюме.
MY_PITCH = """
Business Analyst with 5+ years in IT, e-commerce and fintech. Works at the
intersection of business processes, data and product: requirements gathering,
process analysis, and analytical tooling for data-driven decisions across
cross-functional teams.

CORE SKILLS
- Business analysis: AS-IS / TO-BE process analysis, requirements gathering and
  documentation, BPMN, CJM, stakeholder management, gap analysis, discovery,
  hypothesis testing, A/B testing, post-release analysis, RICE, OKR.
- Data & BI: SQL, Power BI, DataLens, Tableau, Grafana, Power Query, advanced
  Excel; cohort, funnel and unit-economics analysis; P&L, revenue / GMV / SLA.
- Methodologies & tools: Agile, Scrum, Kanban, sprints, Jira, Confluence, Miro,
  Notion.

EXPERIENCE
- Sber (financial services, 111M clients), 2023 - present. Business Analyst /
  Division Manager, premium client segment. Analysed the premium client channel
  and found growth levers contributing to ~13.5% annual revenue increase. Built
  a unified backlog and requirements management system, raising team launch
  throughput by 27%. Built an error-monitoring dashboard in Grafana for release
  tracking. Standardised the regular-proposals process for Product Owners
  (~30% QoQ NPV growth). Designed recommendation logic in the CRM for personal
  managers, increasing revenue by 19%.
- Yandex.Market (e-commerce, 18M clients), 2023. Business Analyst / Process
  Optimization Manager across commerce, logistics and marketing. Diagnosed a
  dead-stock issue and built DataLens reporting, contributing to a 20% GMV
  increase. End-to-end analysis of the return cycle and its automation,
  improving logistics SLA by 50%.
- OZON (e-commerce, 58M clients), 2021 - 2023. Business Analyst / Process
  Optimization Manager, commercial department. Designed and launched a
  parallel-import process supporting $10M turnover in 2022. Automated category
  manager reporting (4 hours -> 2 minutes per report). Optimised the return
  cycle, cutting GMV losses by 35%. Built a Power BI analytics system for the
  commercial department, increasing GMV by 18% in the first quarter.

EDUCATION
- RSU Moscow: MSc (2020-2022) and BSc (2016-2020) in Computer Science and
  Engineering. Yandex Practicum: Product Management for Experienced
  Professionals (2024).

OTHER
- English C1, Russian native, German A2.
- Looking for a Business Analyst role (also open to adjacent product/analytics
  roles) in fintech, e-commerce or marketplace businesses.
- Open to relocation: UAE, UK, EU.
"""

MY_LINKEDIN_URL = "https://linkedin.com/in/zuhur-mirzomamadov/"

# --- Поиск ---
SEARCH_QUERIES = [
    "Business Analyst",
    # раскомментируй, чтобы добавить смежные направления
    # (каждый запрос = отдельный проход поиска):
#    "Product Owner",
#    "Product Manager",
]

SEARCH_LOCATIONS = [
    "Dubai",
    "Abu Dhabi",
    # поиск по всей стране ("United Arab Emirates") новых вакансий не даёт:
    # его первые результаты совпадают с Дубаем и Абу-Даби
]

# Не брать вакансии с пометкой "(Remote)" в карточке. Hybrid/On-site остаются.
EXCLUDE_REMOTE_JOBS = True


# --- Направление ---
# Работаем ТОЛЬКО с вакансиями, подходящими под направление. Это защита от
# ситуации, когда резюме Business Analyst уходит на продуктовую вакансию:
# такое уже случалось после смены направления, когда в очереди остались
# контакты, привязанные к вакансиям прошлого этапа.

TARGET_TITLE_KEYWORDS = [
    "business analyst", "business analysis", "ba /", "/ ba",
    "data analyst", "systems analyst", "system analyst",
    "product analyst", "reporting analyst", "process analyst",
    "analytics", "analyst",
]

# Явно чужие направления — не трогаем, даже если слово "analyst" затесалось
# в описание должности.
BLOCK_TITLE_KEYWORDS = [
    "product manager", "product owner", "project manager",
    "engineer", "developer", "designer", "architect",
    "sales", "account manager", "marketing manager", "recruiter",
    "accountant", "auditor", "trader",
]


def matches_direction(title: str) -> bool:
    """True, если вакансия соответствует текущему направлению."""
    import re
    t = (title or "").lower()
    if any(b in t for b in BLOCK_TITLE_KEYWORDS):
        return False
    if any(k in t for k in TARGET_TITLE_KEYWORDS):
        return True
    # Отдельное слово "BA" — частая аббревиатура в названиях
    # ("Senior BA Orchestrade"), по подстроке её не поймать.
    return bool(re.search(r"\bba\b", t))



# --- Кого просить о реферале ---
# Просим коллегу-ровню, а не начальство: руководителю такое письмо от
# незнакомого человека почти всегда бесполезно, а equal-level коллега
# реально может передать профиль в найм. Раньше в рефералы попадали
# "Head of Engineering", "CTO", "Senior Project Manager | PMO Lead".

SENIORITY_STOPWORDS = [
    "ceo", "cto", "coo", "cfo", "cmo", "cpo", "chief",
    "founder", "co-founder", "cofounder", "owner",
    "president", "vice president", " vp ", "vp,", "vp of", "head of",
    "director", "managing partner", "board member", "partner at",
]


def is_peer_level(text: str) -> bool:
    """False, если человек — руководитель/топ (ему реферал не пишем)."""
    t = f" {(text or '').lower()} "
    return not any(w in t for w in SENIORITY_STOPWORDS)


def matches_peer_profile(text: str) -> bool:
    """True, если профиль человека того же толка, что и наше направление."""
    t = (text or "").lower()
    if any(k in t for k in TARGET_TITLE_KEYWORDS):
        return True
    import re
    return bool(re.search(r"\bba\b", t))

# --- Лимиты ---
# Считаются ТОЛЬКО доставленные сообщения. Connect-запросы сюда не входят.
MAX_MESSAGES_PER_DAY = 10
# Потолок обращений к людям (сообщения + connect + неудачные попытки) за
# ОДИН прогон. Держим с запасом к дневной норме писем: письмо уходит не
# каждому — большинству сперва нужен connect, — и на 15 обращений прогон
# обрывался на трёх письмах из пяти. От поломки защищает не этот потолок,
# а серия неудач подряд (MAX_FAIL_STREAK).
MAX_ACTIONS_PER_RUN = 30
# Сколько неудач подряд считаем поломкой и останавливаем прогон. Это и есть
# настоящий признак «что-то сломалось»: при сбитом селекторе бот иначе
# прошёл бы живым трафиком по десяткам профилей.
MAX_FAIL_STREAK = 5
# Недельный потолок приглашений. У LinkedIn он свой (порядка 100-200 для
# бесплатного аккаунта) и при переборе запросы молча отклоняются. Держим
# запас, чтобы упереться в наш лимит раньше, чем в их.
MAX_CONNECTS_PER_WEEK = 80
MIN_DELAY_SECONDS    = 40
MAX_DELAY_SECONDS    = 100
WORK_HOURS_START     = 9
WORK_HOURS_END       = 23

# --- Файлы ---
LOG_FILE      = "log.csv"
COOKIES_FILE  = "linkedin_cookies.json"

# --- Резюме ---
CV_FILE = "cv_business_analyst.pdf"  # Путь к PDF резюме
