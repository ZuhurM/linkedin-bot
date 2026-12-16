# ============================================================
#  НАСТРОЙКИ БОТА
# ============================================================

ANTHROPIC_API_KEY = ""  # ключ — в Связке ключей macOS, см. keychain.py

LINKEDIN_EMAIL = "your@email.com"
# Пароль боту не нужен: входишь сам в открывшемся браузере, дальше работают cookies.

MY_NAME = "Зухур"

# Единственный источник фактов о кандидате для генератора сообщений.
# Модели прямо запрещено выходить за пределы этого блока, поэтому чем
# конкретнее здесь, тем предметнее получаются письма. Взято из резюме.
MY_PITCH_BA = """
Business Analyst with 5+ years in IT, e-commerce and fintech. Turns ambiguous
business problems into structured requirements and delivered process changes:
elicitation, documentation, specification, and validation of the result with
the delivery team.

CORE SKILLS
- Business analysis: requirements elicitation, documentation and prioritisation
  (BRD/FRD, functional specifications, user stories, acceptance criteria);
  AS-IS / TO-BE process analysis, gap analysis, discovery; UAT and testing of
  delivered changes; backlog management, RICE, OKR; stakeholder management; CJM.
  Reads BPMN notation but does NOT model in it — never claim BPMN modelling.
- Delivery: works with development teams in Scrum and Kanban (backlog grooming,
  sprint planning, acceptance of delivered changes). Jira, Confluence, Miro,
  Notion.
- Data & BI, used to support the analysis rather than as the main job: SQL,
  Power BI, DataLens, Tableau, Grafana, Power Query, advanced Excel; cohort,
  funnel and unit-economics analysis; P&L, revenue / GMV / SLA.
- No experience with API/integration work (REST, JSON, Postman) or data
  modelling — never claim it.

EXPERIENCE
- Sber (financial services, 111M clients), 2023 - present. Business Analyst /
  Division Manager, premium client segment. Analysed the premium client channel
  and found growth levers contributing to ~13.5% annual revenue increase.
  Gathered requirements, wrote the specification and tested the delivered
  recommendation logic in the CRM for personal managers, increasing revenue by
  19%. Standardised the regular-proposals process for Product Owners (~30% QoQ
  NPV growth). Built a unified backlog and requirements management system,
  raising team launch throughput by 27%. Designed a customer psychographic
  profiling methodology (PVI) and documented the data requirements for it,
  including an audit of 428 client-level fields consolidated into ~48 features.
  Built an error-monitoring dashboard in Grafana for release tracking.
- Yandex.Market (e-commerce, 18M clients), 2023. Business Analyst / Process
  Optimization Manager across commerce, logistics and marketing. Analysed the
  return cycle end to end, defined the new target process chain and handed it to
  the delivery team as requirements, improving logistics SLA by 50%. Diagnosed a
  dead-stock issue and specified DataLens reporting for it, contributing to a
  20% GMV increase.
- OZON (e-commerce, 58M clients), 2021 - 2023. Business Analyst / Process
  Optimization Manager, commercial department. Gathered requirements and
  documented the target parallel-import process, launched it with $10M turnover
  in 2022. Analysed the return cycle, found the bottleneck and specified the
  process change, cutting GMV losses by 35%. Collected reporting requirements
  from category managers and specified the automation that replaced manual work
  (4 hours -> 2 minutes per report). Built a Power BI analytics system for the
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

MY_PITCH_PM = """
Project Manager with 5+ years leading cross-functional initiatives in IT,
e-commerce and fintech: scoping, stakeholder alignment, Agile delivery with
development teams and post-launch review. Manages and mentors direct reports.

CORE SKILLS
- Project & delivery management: end-to-end delivery ownership, roadmap
  management, risk and issue management, business case development,
  prioritisation (RICE, OKR), stakeholder management, cross-functional team
  leadership, people management (goal-setting, performance reviews).
- Agile delivery: Scrum, Kanban, sprint planning and backlog grooming with
  development teams; Jira, Confluence, Miro, Notion.
- Requirements & analysis: requirements gathering and documentation (BRD/FRD,
  user stories, acceptance criteria), AS-IS / TO-BE process analysis, gap
  analysis, discovery, UAT and acceptance testing, CJM.
- Data & BI, used to ground delivery decisions: SQL, Power BI, DataLens,
  Tableau, Grafana, advanced Excel; cohort, funnel and unit-economics analysis;
  P&L, revenue / GMV / SLA.
- No PMP / PRINCE2 / Agile certification — never claim one. No experience with
  construction, engineering or oil & gas projects, none with API/integration
  work or data modelling, and does not model in BPMN — never claim any of it.

EXPERIENCE
- Sber (financial services, 111M clients), 2023 - present. Business Analyst /
  Division Manager, premium client segment. Leads end-to-end delivery of process
  initiatives and manages a team of direct reports (goal-setting, prioritisation,
  performance reviews). Led requirements gathering and delivery of CRM
  recommendation logic for personal managers, increasing revenue by 19%.
  Directed analysis of the premium client channel (~13.5% annual revenue
  increase). Led standardisation of the regular-proposals process (~30% QoQ NPV
  growth). Owned design and rollout of a unified backlog and requirements
  management system (+27% team launch throughput). Led a customer psychographic
  profiling initiative (PVI) and a full audit of 428 client-level data fields
  consolidated into ~48 features.
- Yandex.Market (e-commerce, 18M clients), 2023. Led process-improvement
  initiatives across commerce, logistics and marketing. Led an end-to-end review
  of the return cycle and directed the rollout of the new target process,
  improving logistics SLA by 50%. Led the dead-stock initiative from diagnosis
  through delivery of the DataLens solution, contributing to a 20% GMV increase.
- OZON (e-commerce, 58M clients), 2021 - 2023. Led commercial process-improvement
  initiatives. Led the parallel-import initiative end to end, from requirements
  through launch, supporting $10M turnover in 2022. Directed the return-cycle
  review and the process change that cut GMV losses by 35%. Led automation of
  category-manager reporting (4 hours -> 2 minutes per report). Directed the
  build of a Power BI analytics system for the commercial department (+18% GMV
  in the first quarter).

EDUCATION
- RSU Moscow: MSc (2020-2022) and BSc (2016-2020) in Computer Science and
  Engineering. Yandex Practicum: Product Management for Experienced
  Professionals (2024).

OTHER
- English C1, Russian native, German A2.
- Looking for a Project Manager / delivery role in fintech, e-commerce or
  marketplace businesses. Open to relocation: UAE, UK, EU.
"""

MY_LINKEDIN_URL = "https://linkedin.com/in/zuhur-mirzomamadov/"

# --- Направления ---
# У каждого направления своё резюме, свой питч и свой фильтр названий.
# Вакансия, письмо и вложение должны совпадать: резюме Business Analyst на
# вакансию Project Manager (и наоборот) — это отклик мимо.
# Сверка — целыми словами (см. _has_word), поэтому формы, которые раньше
# ловились подстрокой, перечислены явно: "engineering" раньше сидел внутри
# "engineer".
_COMMON_BLOCK = [
    "engineer", "engineering", "developer", "designer", "architect", "sales",
    "account manager", "marketing manager", "recruiter", "accountant",
    "auditor", "trader", "product manager", "product owner",
    # Секретарские роли. 28.09 «Executive Assistant & Project Manager to
    # Chief Executive Officer» прошла в PM по слову в названии, и мы зря
    # отправили туда приглашение: работа там — расписание и переписка CEO.
    # Фраза целиком, а не "executive": «Executive Project Manager» — нормальная
    # senior-вакансия, её терять незачем.
    "executive assistant", "personal assistant", "secretary",
    # Только для граждан ОАЭ — требование, которое не выполнить: такие
    # вакансии проверка опыта отсеивает всегда, 05.10 две ушли в модель.
    "uae national", "emirati",
    "uaen",       # сокращение UAE National: «Product Analyst (UAEN)», 04.11
    # Арабский в названии — всегда требование («Arabic Speaker», «(Arabic)»),
    # а его в резюме нет. Модель такое пропускала: 11.10 «Business Analyst
    # (Arabic Speaker)» в Shory прошла проверку опыта. Целым словом, так что
    # «Arabian» и «Saudi Arabia» не задеты.
    "arabic",
]

DIRECTIONS = {
    "ba": {
        "role": "Business Analyst",
        "cv": "cv_business_analyst.pdf",
        "pitch": MY_PITCH_BA,
        # Один запрос «Business Analyst» видит не всё: аналитиков стратегии,
        # коммерции и продукта LinkedIn по нему почти не показывает, хотя по
        # названию они наши (см. "target"). 15.11 замерили одиннадцать
        # запросов по обоим городам — сколько подходящих по названию
        # вакансий каждый даёт сверх базового и сверх уже известных боту:
        # Senior Business Analyst +8, Strategy +9, Commercial +10, Product +15,
        # вчетвером 33 (базовый запрос в тот же день дал 10 новых).
        # У «Strategy» ещё и лучшая доля прошедших проверку опыта (8 из 18).
        # Не взяты: IT / Process / Systems — то же, что уже нашлось (сверх
        # выбранных 0–1), Operations +3.
        # «Data Analyst» (+14 сверх первых пяти) и «Business Intelligence
        # Analyst» (+9) добавлены на пробу: это чисто аналитические роли, и
        # из пяти таких вакансий в памяти проверку опыта не прошла ни одна.
        # Если через несколько прогонов они так и не дадут подходящих —
        # убрать: каждый запрос стоит четырёх страниц поиска за прогон.
        # 30.11: после ограничения аккаунта (16.11) оставлены два запроса.
        # Остальные из замера — "Senior Business Analyst", "Commercial
        # Analyst", "Product Analyst", "Data Analyst", "Business Intelligence
        # Analyst" — возвращать только вместе с решением о нагрузке.
        "queries": ["Business Analyst", "Strategy Analyst"],
        "target": [
            "business analyst", "business analysis", "ba /", "/ ba",
            "data analyst", "systems analyst", "system analyst",
            "product analyst", "reporting analyst", "process analyst",
            "analytics", "analyst",
        ],
        # «Senior BA Orchestrade» — подстрокой не взять, «ba» сидит внутри
        # «database» и «Abu Dhabi».
        "abbr": r"\bba\b",
        "block": _COMMON_BLOCK + ["project manager"],
    },
    "pm": {
        "role": "Project Manager",
        "cv": "cv_project_manager.pdf",
        "pitch": MY_PITCH_PM,
        # Широкий запрос + сузившие рядом. Историю стоит держать в голове:
        # 24.09 по одному «Project Manager» из 32 вакансий отсеялось 31, и
        # запрос сузили до IT/Digital/Technical. Но за 26–27.09 сузившие
        # запросы дали по 5–11 вакансий против сорока у широкого, и приток
        # PM упал до одной вакансии в день — столько их в окне и есть.
        # Стройку теперь снимают фильтр работодателя и чёрный список слов,
        # поэтому широкий запрос снова безопасен. Сузившие оставлены: у
        # широкого выборка обрезана на сороковой вакансии, и айтишные,
        # лежащие ниже, видны только по своему запросу.
        # 30.11: из четырёх оставлен широкий — см. выше про нагрузку.
        "queries": ["Project Manager"],
        # Приставки и хвосты не перечисляем: сверка идёт подстрокой по
        # названию в нижнем регистре, поэтому «Senior Project Manager»,
        # «Project Manager II» и «Assistant Project Manager» подходят сами.
        "target": [
            "project manager", "project management", "programme manager",
            "program manager", "delivery manager", "delivery lead",
            "project lead", "pmo",
        ],
        # Аббревиатура: «Senior PM», «PM - Digital Products». Подстрокой её
        # не взять — «pm» сидит внутри «PMP» и «5pm», поэтому по границам слов.
        "abbr": r"\bpm\b",
        # В ОАЭ «Project Manager» — чаще всего стройка и инженерные проекты.
        # Отсеиваем по названию, чтобы не тратить на них проверку и обращения.
        "block": _COMMON_BLOCK + [
            "construction", "civil", "mep", "hvac", "epc", "fit-out", "fitout",
            "interior", "structural", "marine", "site manager", "facade",
            "landscape", "oil & gas", "oil and gas",
            # Дошли до проверки опыта 28.09 и отсеялись там: стройка, которую
            # не выдаёт ни остальной список, ни работодатель (университет,
            # кадровое агентство).
            "high rise", "high-rise", "fabrication", "campus development",
            # Дошли до проверки 28.09 и 05.10 и отсеялись как стройка.
            "joinery", "villa", "real estate", "facility", "facilities",
            # 08.10: электросети и мебель. "infrastructure" намеренно нет —
            # под ним бывают и IT-роли (IT Infrastructure Project Manager).
            "substation", "cabling", "furniture",
        ],
        # Сужение запроса (24.09) стройку убавило, но не убрало: 25.09 до
        # проверки опыта дошли одиннадцать таких вакансий, и все отсеялись.
        # По названию их не отличить — «Senior Project Manager - Site»,
        # «PROJECT MANAGER» — выдаёт работодатель. Каждая такая проверка
        # стоит загрузки страницы и вызова модели, поэтому отсеиваем раньше.
        # Первая группа — имена, вторая — слова, по которым узнаётся отрасль
        # у компаний, которых в списке нет.
        "block_companies": [
            "aecom", "parsons", "ghd", "wsp", "jacobs", "worley", "arcadis",
            "atkins", "atkinsréalis", "atkinsrealis",  # новое имя Atkins с 2023
            "adnoc", "hill international", "turner & townsend",
            "mace", "dar al-handasah", "khatib", "danube",
            "larsen", "toubro", "kbr",
            # 28.09 и 05.10: застройщики и инженерные компании, чьи вакансии
            # с чистым названием дошли до проверки опыта и отсеялись там.
            "dorsch", "azizi", "arada", "structural", "westinghouse",
            "technip", "technipfmc",
            # 08.10: нефтегазовый инжиниринг, энергетика, стройка
            "penspen", "engie", "al marwan",
            "construction", "contracting", "contractors", "engineering",
            "properties", "property", "real estate", "developers", "developments",
            "builders", "interiors", "infrastructure",
        ],
    },
}

# Значения по умолчанию для старых имён (направление BA).
MY_ROLE = DIRECTIONS["ba"]["role"]
MY_PITCH = DIRECTIONS["ba"]["pitch"]
SEARCH_QUERIES = [q for d in DIRECTIONS.values() for q in d["queries"]]


# --- Поиск ---
SEARCH_LOCATIONS = [
    "Dubai",
    "Abu Dhabi",
    # "United Arab Emirates" проверяли 21.09: первые 40 результатов — те же
    # свежие вакансии Дубая и Абу-Даби, новых ноль. Только тратит время.
]

# Удалённые вакансии (пометка "(Remote)" в карточке) не берём: нужна работа
# с переездом в ОАЭ. Hybrid и On-site остаются.
EXCLUDE_REMOTE_JOBS = True


# Роли ниже текущего уровня: стажировки и джуниор-позиции. Отдельным
# выражением по границам слов, а не подстрокой: "intern" встречается внутри
# "international" и "internal", и такие вакансии отсеялись бы зря.
BELOW_LEVEL_PATTERN = r"\b(junior|jr|intern|interns|internship|trainee|graduate|entry[\s-]?level|apprentice)\b"


def is_below_level(title: str) -> bool:
    """True, если вакансия ниже текущего уровня (junior, стажировка)."""
    import re
    return bool(re.search(BELOW_LEVEL_PATTERN, (title or "").lower()))


# Название выдаёт, что вакансия не подойдёт, ещё до открытия страницы:
# платформа, на которой нужен опыт (SAP, Oracle, Salesforce, Murex, Endur…),
# или набор на будущий год (выпускные программы вроде «Services Program
# Analyst, Dubai, 2027»). По памяти бота на 11.12 такие названия встретились
# у 38 вакансий, и все 38 признаны неподходящими. Инструменты, которыми
# владеет кандидат (SQL, Power BI, Tableau, Jira, CRM), сюда не входят.
TITLE_MISMATCH_PATTERN = (
    r"\b(sap|oracle|d365|dynamics\s*(?:365|ax|nav|crm)|salesforce|servicenow|workday|"
    r"netsuite|successfactors|peoplesoft|power\s*platform|odoo|guidewire|temenos|"
    r"finacle|flexcube|murex|calypso|endur|pega|appian|mulesoft|ariba|coupa|"
    r"epicor|navision|s/?4\s*hana)\b"
    r"|\b202[78]\b"
)


def is_title_mismatch(title: str) -> bool:
    """True, если по одному названию видно: вакансия не подойдёт."""
    import re
    return bool(re.search(TITLE_MISMATCH_PATTERN, (title or "").lower()))


# Явный айтишный маркер в названии. Отменяет отсев по компании: у ADNOC и
# подобных есть свои IT-подразделения, и «Digital Project Manager» там —
# нормальная вакансия.
IT_TITLE_PATTERN = (
    r"\b(it|digital|software|erp|crm|sap|oracle|salesforce|data|platform|"
    r"cloud|cyber|application|e-?commerce)\b"
)


def _has_word(text: str, word: str) -> bool:
    """Есть ли в тексте слово (или фраза) целиком — с окончанием -s/-es.

    Чёрные списки сверяются только так, не подстрокой: "mace" сидит внутри
    "pharmaceuticals", "sales" — внутри "salesforce", "architect" — внутри
    "architecture". Подстрокой фильтр компаний отсеивал любую фармкомпанию
    (Julphar Pharmaceuticals, Hikma), а фильтр названий — "Salesforce
    Business Analyst" и "Enterprise Architecture Project Manager".

    Списки нужных названий (target) по-прежнему сверяются подстрокой: там
    это и нужно — «Senior Project Manager» должен подходить сам.
    """
    import re
    return bool(re.search(rf"\b{re.escape(word)}(?:s|es)?\b", text))


def is_blocked_company(company: str, title: str = "", direction: str = "") -> bool:
    """True, если работодатель строит и название не выдаёт айтишную роль.

    Проверка идёт по списку направления: у BA такого списка нет намеренно.
    Бизнес-аналитик в строительной компании — это всё те же требования,
    процессы и отчётность, терять такие вакансии незачем.
    """
    import re
    blocked = DIRECTIONS.get(direction, {}).get("block_companies")
    if not blocked:
        return False
    c = (company or "").lower()
    if not any(_has_word(c, b) for b in blocked):
        return False
    return not re.search(IT_TITLE_PATTERN, (title or "").lower())


def direction_of(title: str) -> str:
    """Ключ направления для вакансии ("ba" / "pm") или "" — вакансия не наша.

    От него зависит всё дальнейшее: какое резюме приложить, из какого питча
    писать и с чем сверять требования.
    """
    import re
    t = (title or "").lower()
    for key, d in DIRECTIONS.items():
        if any(_has_word(t, b) for b in d["block"]):
            continue
        if any(k in t for k in d["target"]):
            return key
        # Аббревиатура направления — только по границам слов: см. "abbr".
        if d.get("abbr") and re.search(d["abbr"], t):
            return key
    return ""


def matches_direction(title: str) -> bool:
    """True, если вакансия относится к одному из направлений."""
    return bool(direction_of(title))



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


def matches_peer_profile(text: str, direction: str = "ba") -> bool:
    """True, если профиль человека того же толка, что и вакансия.

    Реферал по вакансии Project Manager просим у менеджера проектов, а не
    у аналитика, поэтому сверяемся со списком названий её направления.
    """
    t = (text or "").lower()
    d = DIRECTIONS.get(direction) or DIRECTIONS["ba"]
    if any(k in t for k in d["target"]):
        return True
    # Аббревиатура — та же, что для названий вакансий (DIRECTIONS["abbr"]):
    # раньше здесь было вшито только "BA", и коллега с «Senior PM» в
    # заголовке для PM-вакансии не узнавался.
    import re
    return bool(d.get("abbr") and re.search(d["abbr"], t))

# --- Лимиты ---
# Считаются ТОЛЬКО доставленные сообщения. Connect-запросы сюда не входят.
MAX_MESSAGES_PER_DAY = 10
# Предохранитель: сколько всего обращений к людям (сообщения + connect +
# неудачные попытки) допустимо за ОДИН прогон. Нужен на случай, когда
# что-то ломается и бот иначе пошёл бы по десяткам живых профилей подряд.
MAX_ACTIONS_PER_RUN = 7

# --- Щадящий режим ---
# 16.11 LinkedIn временно ограничил аккаунт «за необычно большой объём данных
# профилей»: в тот день бот трижды прошёл по 22 поиска в две страницы, открыл
# около 150 вакансий и десятки профилей. Эти потолки режут объём одного
# прогона; безопасным LinkedIn не гарантирует никакой, а прогон — не чаще
# одного в день. Поднимать только осознанно.
# 11.12 по решению пользователя потолки подняты примерно в 1,5 раза
# (было: обращений 5, вакансий 15, поисков людей 12, профилей из очереди 5).
SEARCH_PAGES_PER_QUERY      = 1    # страниц выдачи на запрос и город
MAX_JOBS_PER_RUN            = 22   # открытых страниц вакансий
MAX_PEOPLE_SEARCHES_PER_RUN = 18   # поисков людей в компаниях
FOLLOW_UP_CHECKS_PER_RUN    = 8    # профилей из очереди приглашений
# Недельный потолок приглашений. У LinkedIn он свой (порядка 100-200 для
# бесплатного аккаунта) и при переборе запросы молча отклоняются. Держим
# запас, чтобы упереться в наш лимит раньше, чем в их.
MAX_CONNECTS_PER_WEEK = 80
MIN_DELAY_SECONDS    = 40
MAX_DELAY_SECONDS    = 100
WORK_HOURS_START     = 9
WORK_HOURS_END       = 23   # окно запуска 9:00–23:00 по часам Mac

# --- Файлы ---
LOG_FILE      = "log.csv"
import os
COOKIES_FILE  = os.path.expanduser("~/.linkedin-bot/linkedin_cookies.json")

# --- Резюме ---
# Путь к PDF по умолчанию; у каждого направления свой файл (DIRECTIONS).
CV_FILE = DIRECTIONS["ba"]["cv"]

# Подпись в письмах латиницей (письма на английском)
MY_SIGNATURE = "Zukhur"

# Сколько неудач подряд считаем поломкой и останавливаем прогон.
MAX_FAIL_STREAK = 5
