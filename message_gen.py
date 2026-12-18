import re

import anthropic
import config as _cfg
import keychain
from config import MY_NAME, MY_ROLE, MY_PITCH, MY_LINKEDIN_URL

# Подпись в письмах латиницей; если в config.py её нет — берём MY_NAME.
MY_SIGNATURE = getattr(_cfg, "MY_SIGNATURE", None) or MY_NAME

# Таймаут обязателен: у SDK по умолчанию 10 минут на запрос, и при зависании
# API бот молча стоял бы всё это время. Две повторные попытки — на сетевые
# сбои; дальше сработает шаблон.
# Ключ — из Связки ключей; значение из config.py запасное, для машины без неё.
client = anthropic.Anthropic(
    api_key=keychain.anthropic_api_key() or getattr(_cfg, "ANTHROPIC_API_KEY", ""),
    timeout=60.0, max_retries=2)

# Для текстов берём модель посильнее, чем для ранжирования: объём крошечный
# (единицы сообщений в день), а качество формулировок влияет на отклик.
MESSAGE_MODEL = "claude-sonnet-5"
RANKING_MODEL = "claude-haiku-4-5-20251001"


class ModelUnavailable(BaseException):
    """Модель недоступна для всей организации: ключ, доступ, оплата.

    Без модели бот не может проверить вакансию: каждая проходила бы с
    вердиктом «unknown», а письма уходили бы шаблоном. 03.11 так и вышло —
    Anthropic приостановил организацию до проверки (403), и бот начал бы
    писать по вакансиям, где опыта явно не хватает. Прогон останавливается.

    От BaseException — как SessionLost: широкие except Exception по коду
    иначе превратили бы её в обычный запасной шаблон.
    """


def _raise_if_fatal(e: Exception):
    """Ошибка API, которая не пройдёт сама, — остановить прогон.

    Ключ (401), доступ (403), неверная модель (404), нет денег на счёте.
    Перегрузка, лимит запросов и сеть — временные: их пережидает прежняя
    подстраховка (шаблон письма, вердикт «unknown»).
    """
    fatal = isinstance(e, (anthropic.AuthenticationError, anthropic.PermissionDeniedError,
                           anthropic.NotFoundError))
    if isinstance(e, anthropic.BadRequestError) and "credit balance" in str(e).lower():
        fatal = True
    if fatal:
        body = getattr(e, "body", None)
        detail = body.get("error", {}).get("message") if isinstance(body, dict) else None
        raise ModelUnavailable(detail or str(e)) from e


def check_model():
    """Отвечает ли модель — один крошечный вызов перед прогоном (около 10 токенов).

    Бросает ModelUnavailable, если доступа нет: тогда прогон не начинается
    вовсе и LinkedIn не открывается. Временный сбой прогон не отменяет.
    """
    # Без ключа SDK бросает не ошибку доступа, и она сошла бы за временный
    # сбой: прогон начался бы без проверки вакансий, с письмами по шаблону.
    if not client.api_key:
        raise ModelUnavailable("нет ключа Anthropic: ни в Связке ключей "
                               f"({keychain.SERVICE}), ни в config.py")
    try:
        client.messages.create(model=RANKING_MODEL, max_tokens=1,
                               messages=[{"role": "user", "content": "ping"}])
    except Exception as e:
        _raise_if_fatal(e)

# ---------------------------------------------------------------- шаблоны
# Запасной вариант, если Claude недоступен. Фактов о кандидате здесь нет
# намеренно: единственный их источник — MY_PITCH в config.py и резюме.
# Раньше шаблоны дублировали работодателей и цифры и отставали бы от
# конфига молча.

FULL_MESSAGE_TEMPLATE = """Hi {first_name},

I came across the {job_title} role{company_part} and would like to apply. I'm a {my_role}; my background and key results are in the attached resume.

I'd be glad to discuss how my experience could be useful for this role.

Thank you for your time,
{signature}"""

REFERRAL_MESSAGE_TEMPLATE = """Hi {first_name},

I hope you're doing well. I came across the {job_title} opening{company_part}, and it fits my background as a {my_role} closely.

I'd be very grateful if you could refer me internally or pass my profile to the hiring team.

Job posting: {job_url}
My LinkedIn: {my_linkedin}

Thank you for considering it,
{signature}"""


def _company_part(company: str) -> str:
    return f" at {company}" if company and company != "—" else ""


# ------------------------------------------------------------- утилиты

def clean_full_name(raw: str) -> str:
    """Полное имя из замусоренной строки поиска LinkedIn.

    Источник мусора: карточки в поиске людей склеивают весь текст без
    разделителей ("Emma Clarke Emma Clarke  2ndTalent Acquisition
    @ Kraken..."), а имя внутри почти всегда продублировано дважды подряд.
    Используется везде, где раньше в лог/приветствие/консоль уходила
    вся эта строка целиком.
    """
    if not raw:
        return ""
    # Без границы слова после "2nd": LinkedIn клеит степень к должности
    # ("2ndTalent Acquisition"), и с \b хвост не отрезался.
    text = re.split(r"[•|·]|\d(?:st|nd|rd|th)", raw.strip())[0]
    # Бейджи, приклеенные к имени без разделителя: "Pavel K. is open to
    # workPavel K.", "Ali Nasser hiring". Без границы слова после "work" —
    # дальше сразу идёт повтор имени.
    text = re.sub(r"\s*(?:is open to work|open to work|open_to_work|is hiring)\s*",
                  " ", text, flags=re.I)
    text = re.sub(r"(?:^|\s)hiring(?=\s|$)", " ", text, flags=re.I)
    # Не трогаем точку на границе: это часто инициал ("M."), а не мусор.
    # Срезав её только у второго повтора, сломали бы дедуп ниже.
    text = " ".join(text.split()).strip(" ,;")
    if not text:
        return ""
    # Имя, склеенное само с собой без пробела: "Paul BeckerPaul Becker".
    half = len(text) // 2
    if len(text) % 2 == 0 and half > 1 and text[:half] == text[half:]:
        text = text[:half]
    words = text.split()
    n = len(words)
    if n >= 2 and n % 2 == 0 and words[: n // 2] == words[n // 2 :]:
        words = words[: n // 2]
    return " ".join(words)


# Титулы, которые ставят перед именем в профиле; именем они не являются.
_NAME_TITLES = {"dr", "eng", "engr", "mr", "mrs", "ms", "miss", "prof", "sir",
                "capt", "sheikh", "shaikh", "h.e"}


def first_name_of(full_name: str) -> str:
    """Достаёт имя из строки поиска LinkedIn.

    В выдаче имя приходит замусоренным: "Emma Clarke Emma Clarke
    - 2ndTalent Acquisition @ Kraken...". Берём начало строки до первого
    разделителя и отбрасываем дубль имени.
    """
    if not full_name:
        return "there"
    text = full_name.strip()
    # обрезаем по разделителям, с которых начинается «мусорный хвост»
    text = re.split(r"[•|·]|\d(?:st|nd|rd|th)", text)[0]
    words = [w for w in text.split() if w]
    # Титул перед именем: «Dr. Ahmed Saleh» давал «Hi Dr», «Eng. Omar» — «Hi Eng».
    while len(words) > 1 and words[0].strip(",.:;").lower() in _NAME_TITLES:
        words = words[1:]
    if not words:
        return "there"
    name = words[0].strip(",.:;")
    # имя часто продублировано ("Emma Clarke Emma Clarke")
    return name if len(name) > 1 else "there"


def _clean_output(text: str) -> str:
    """Убирает преамбулы и кавычки, которыми модель иногда обрамляет ответ."""
    text = (text or "").strip()
    if not text:
        return ""
    text = re.sub(r"^(here'?s?|here is)\b[^\n:]*:\s*", "", text, flags=re.I)
    text = re.sub(r"^(subject|тема)\s*:.*\n+", "", text, flags=re.I)
    if len(text) > 1 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1].strip()
    return text


# Ответы, которые письмом не являются: отказ, рассуждение о задаче, черновик
# с пояснениями. Описание вакансии пишет посторонний работодатель, и оно
# попадает в промпт — такой ответ можно спровоцировать и нарочно.
_NOT_A_LETTER = re.compile(
    r"\bI'?m sorry\b|\bI apologi[sz]e\b|\bas an AI\b|\blanguage model\b"
    r"|\bI (?:can(?:'|no)?t|cannot|won'?t|am unable to|'m unable to|'m not able to)"
    r" (?:help|write|assist|create|comply|draft|do that|fulfil|provide)"
    r"|\bhere(?: i|')s (?:a|the|your)\b|\bI hope this helps\b"
    r"|\blet me know if you(?:'d| would) like\b|\bfeel free to (?:adjust|edit|modify)\b",
    re.I)
# Незаполненные места шаблона: [Company], {name}, <Your Name>.
_PLACEHOLDER = re.compile(r"\[[^\]\n]{1,40}\]|\{[^}\n]{1,40}\}|<[A-Za-z][^>\n]{0,30}>")
_URL = re.compile(r"(?:https?://|www\.)[^\s<>\"')\]]+", re.I)
# Письмо после принятия приглашения промпт велит начинать с благодарности.
_GREETING = re.compile(r"^(?:hi|hello|dear|good (?:morning|afternoon|day)|thanks|thank you)\b",
                       re.I)


def _norm_url(url: str) -> str:
    url = (url or "").strip().lower()
    url = re.sub(r"^https?://", "", url)
    url = re.sub(r"^www\.", "", url)
    return url.rstrip("/.,;:!?")


def _vet_letter(text: str, first_name: str, allowed_urls=()) -> str:
    """Причина, по которой текст модели нельзя отправлять, или '' если можно.

    Раньше ответ модели уходил человеку как есть: «I'm sorry, but I can't
    write this message.» получил бы рекрутер, со ссылкой на вакансию поверх.
    Проверяем то, что у настоящего письма есть всегда: приветствие адресату,
    подпись, разумная длина, ссылки только наши — и нет отказа или заглушек.
    """
    body = (text or "").strip()
    if not 300 <= len(body) <= 2000:
        return f"длина {len(body)} знаков вне 300–2000"
    if _NOT_A_LETTER.search(body):
        return "похоже на отказ или пояснение модели, а не на письмо"
    if _PLACEHOLDER.search(body):
        return "в тексте незаполненная заглушка"
    first_line = body.splitlines()[0].strip()
    if not _GREETING.match(first_line):
        return "нет приветствия в начале"
    # Имя — в начале письма («Hi Jane,» или «Thanks for connecting, Jane!»).
    if first_name and first_name != "there" and \
            first_name.lower() not in body[:80].lower():
        return "приветствие не по имени адресата"
    sign = re.sub(r"\s+", "", MY_SIGNATURE or "").lower()
    if sign and sign not in re.sub(r"\s+", "", body[-200:]).lower():
        return "нет подписи в конце"
    allowed = {_norm_url(u) for u in allowed_urls if u}
    foreign = [u for u in _URL.findall(body) if _norm_url(u) not in allowed]
    if foreign:
        return f"посторонняя ссылка в тексте ({len(foreign)})"
    return ""


def _letter_or_empty(text: str, first_name: str, allowed_urls=()) -> str:
    """Текст модели, если его можно отправлять; иначе '' — сработает шаблон."""
    if not text:
        return ""
    why = _vet_letter(text, first_name, allowed_urls)
    if why:
        # Сам текст не печатаем: в нём может быть что угодно из вакансии.
        print(f"   ⚠️ Текст модели отклонён ({why}) — беру шаблон")
        return ""
    return text


def _ask_claude(prompt: str, max_tokens: int) -> str:
    """Возвращает текст от Claude или '' при любой ошибке (сработает шаблон)."""
    try:
        resp = client.messages.create(
            model=MESSAGE_MODEL,
            max_tokens=max_tokens,
            messages=[{"role": "user", "content": prompt}],
        )
        # Обрыв по лимиту токенов = недописанное сообщение. Отдавать такое
        # нельзя: уйдёт человеку с оборванной фразой. Лучше шаблон.
        if getattr(resp, "stop_reason", None) == "max_tokens":
            print("   ⚠️ Текст оборвался по лимиту токенов — беру шаблон")
            return ""
        # content[0] может быть блоком размышления, а не текстом — берём
        # первый блок, у которого действительно есть текст.
        for block in resp.content:
            text = getattr(block, "text", None)
            if text and text.strip():
                return _clean_output(text)
        return ""
    except Exception as e:
        _raise_if_fatal(e)
        print(f"   ⚠️ Claude не сгенерировал текст ({str(e)[:90]}) — беру шаблон")
        return ""


def _candidate_block(pitch: str = None, role: str = None) -> str:
    # Питч многострочный и структурированный — схлопывать его в одну строку
    # нельзя, иначе теряются разделы и списки достижений.
    #
    # pitch/role приходят от направления вакансии (DIRECTIONS): для Business
    # Analyst и Project Manager это разные факты и разное резюме.
    return f"""CANDIDATE (the person writing):
- Name: {MY_NAME}
- Signs messages as: {MY_SIGNATURE}
- Target role: {role or MY_ROLE}
- LinkedIn: {MY_LINKEDIN_URL}

BACKGROUND (the only source of facts about the candidate):
{(pitch or MY_PITCH).strip()}"""


def _job_block(job_title: str, company: str, job_description: str = "") -> str:
    # Название компании берётся из карточки выдачи и не всегда является
    # работодателем: это может быть кадровое агентство или перепостер.
    block = f"""VACANCY:
- Title: {job_title or 'n/a'}
- Company shown on the listing card: {company or 'n/a'}
  (this is what the listing says; it may be an agency or a reposter -
   check the description below before calling them the employer)"""
    desc = " ".join((job_description or "").split())[:1500]
    if desc:
        block += f"\n- Description excerpt: {desc}"
    return block


RULES = """RULES:
- Write in English, first person, as the candidate.
- Reference something concrete from THIS vacancy (its focus, domain or stack)
  so the text could not be reused for a different job.
- Warm and professional. No hype, no buzzword stuffing, no emoji, no markdown.
- Output ONLY the message text, with no preamble or commentary.

STYLE (write like a person, not a language model; based on the humanizer
skill's list of AI-writing tells):
- After the greeting, start with why you are writing. No filler openers such
  as "I hope you're doing well", "I hope this message finds you well" or
  "I wanted to reach out".
- State points directly. No "not just X, but Y", "it's not X, it's Y" or
  "X rather than Y" contrasts, no rhetorical questions, no one-line dramatic
  closers, no staged run-ups ("Here's why", "Honestly", "The thing is").
- No em dashes or en dashes. Use a comma, a period or parentheses instead.
- Avoid these words: resonate, align with, delve, crucial, pivotal, robust,
  vibrant, showcase, testament, underscore, highlight (verb), landscape,
  tapestry, intricate, meticulous, enhance, leverage, additionally, key
  (adjective), valuable, passionate, thrilled, excited to, seamless, dynamic.
- No sales language or inflated significance: no "exciting opportunity",
  "perfect fit", "cutting-edge", "renowned", "game-changer".
- Do not group things in threes for rhythm; list only what is really there.
- Use plain verbs (is, are, has, built, ran) instead of "serves as", "stands
  as", "boasts", and no "-ing" tails that add significance (", ensuring...",
  ", highlighting...").
- Vary sentence length. Straight quotes only.

TRUTHFULNESS (critical - these messages are sent to real people under the
candidate's real name, and will be checked in an interview):
- The BACKGROUND section is the ONLY source of facts about the candidate.
- Never claim experience with a domain, tool, process or metric that is not
  literally in BACKGROUND. In particular do not claim familiarity with the
  vacancy's specialised topics (e.g. reconciliation, payment rails, fraud
  detection, portfolio management) unless BACKGROUND names them.
- Do not attach vacancy-specific qualifiers to the candidate's real work
  (e.g. do not turn "led marketing communications" into "led marketing
  communications for payment flows").
- Connect the candidate to the role through INTEREST and TRANSFERABLE skills,
  not through invented experience. Phrases like "I'm looking to move into X"
  or "this is the kind of problem I want to work on next" are correct;
  "I have experience with X" is only allowed if BACKGROUND says so.
- NEVER volunteer what the candidate lacks - not even as a brief aside, and
  not for narrow or unfamiliar domains. Do not write anything of the form
  "I don't have experience with X", "X would be a new domain for me",
  "my background is not in X", "I lack X". Omitting a gap is not the same as
  claiming it: lead with the relevant strengths and, where a bridge is needed,
  frame it as interest ("this is a direction I'm keen to grow into"). Simply
  not claiming X already keeps the message honest.
- NEVER understate the candidate. Do not describe any industry, domain, tool or
  practice as "new territory", "not my background", "outside my experience" or
  anything similar when BACKGROUND does cover it - including when it is covered
  implicitly through an employer's own description. An employer described as
  "financial services" means banking and finance ARE covered experience; an
  employer described as "e-commerce" means e-commerce and marketplaces ARE
  covered experience.
- Before writing any clause about something the candidate lacks, re-read
  BACKGROUND. If what you are about to disclaim appears there in any form,
  delete that clause. An inaccurate self-deprecation is as bad as an
  inflated claim.

WHO THE EMPLOYER IS:
- If the posting is from a recruiting agency or staffing firm and describes
  the hiring company as "our client", the product belongs to that unnamed
  client, NOT to the agency. Never attribute the client's product, mission or
  technology to the agency. In that case refer to "the role you're hiring for"
  rather than naming the agency as the employer.
- If the vacancy description names a different hiring company than the card
  title, trust the description."""


def generate_message(job_title: str, company: str, recruiter_name: str = None,
                     job_description: str = "", contact_role: str = "",
                     job_url: str = "", pitch: str = None, role: str = None) -> str:
    """Полное письмо рекрутеру под конкретную вакансию.

    Короткого варианта под записку к connect больше нет: записки мы не
    прикладываем, полное письмо уходит отдельно — сразу или после принятия
    запроса в контакты.
    """
    first_name = first_name_of(recruiter_name)

    prompt = f"""Write a LinkedIn direct message to a recruiter about a specific vacancy.

{_candidate_block(pitch, role)}

{_job_block(job_title, company, job_description)}

RECIPIENT: {first_name}{f' ({contact_role})' if contact_role else ''} - recruiter for this vacancy.

{RULES}
- Length: 700-1100 characters. Short paragraphs.
- Explain briefly why this specific role fits the candidate's experience.
- Name the exact vacancy the candidate is applying to and include its link
  verbatim: {job_url or 'n/a'}
- Mention that the resume is attached.
- End with a polite call to discuss.
- Sign off as {MY_SIGNATURE}."""
    text = _letter_or_empty(_ask_claude(prompt, 2000), first_name,
                            (job_url, MY_LINKEDIN_URL))
    if not text:
        text = FULL_MESSAGE_TEMPLATE.format(
            first_name=first_name, job_title=job_title or "this",
            company_part=_company_part(company), my_role=role or MY_ROLE,
            signature=MY_SIGNATURE)
    # Ссылка на вакансию обязательна: получатель должен видеть, о какой
    # именно позиции речь, без догадок.
    if job_url and job_url not in text:
        text += f"\n\nJob posting: {job_url}"
    return text


def generate_referral_message(contact_name: str, company: str, job_url: str,
                              job_title: str = "", job_description: str = "",
                              contact_role: str = "", contact_type: str = "referral",
                              pitch: str = None, role: str = None) -> str:
    """Просьба о реферале — сотруднику компании или её HR."""
    first_name = first_name_of(contact_name)

    who = ("an HR / talent acquisition person at the company"
           if contact_type == "hr" else
           "an employee working in a similar role at the company")

    prompt = f"""Write a short LinkedIn message asking for a referral for a specific vacancy.

{_candidate_block(pitch, role)}

{_job_block(job_title, company, job_description)}

RECIPIENT: {first_name}{f' ({contact_role})' if contact_role else ''} - {who}.

{RULES}
- Length: 600-900 characters. Short paragraphs.
- Politely ask them to refer the candidate internally or pass the profile to
  the hiring team. Make the ask easy to say yes to.
- Include the job link exactly as: {job_url}
- Include the LinkedIn profile exactly as: {MY_LINKEDIN_URL}
- Sign off as {MY_SIGNATURE}."""
    text = _letter_or_empty(_ask_claude(prompt, 2000), first_name,
                            (job_url, MY_LINKEDIN_URL))
    if not text:
        return REFERRAL_MESSAGE_TEMPLATE.format(
            first_name=first_name, company_part=_company_part(company),
            job_url=job_url, my_linkedin=MY_LINKEDIN_URL,
            job_title=job_title or "open", my_role=role or MY_ROLE,
            signature=MY_SIGNATURE)

    # страхуемся: ссылки должны присутствовать
    if job_url and job_url not in text:
        text += f"\n\nJob posting: {job_url}"
    if MY_LINKEDIN_URL not in text:
        text += f"\nMy LinkedIn: {MY_LINKEDIN_URL}"
    return text



def generate_followup_message(contact_name: str, company: str, job_title: str = "",
                              contact_role: str = "", contact_type: str = "referral",
                              job_url: str = "", pitch: str = None,
                              role: str = None) -> str:
    """Письмо ПОСЛЕ принятия запроса в контакты.

    Это уже не холодный заход: человек принял приглашение, поэтому текст
    начинается с благодарности за коннект и переходит к сути.
    """
    first_name = first_name_of(contact_name)
    ask = ("ask whether they could refer the candidate internally or pass the "
           "profile to the hiring team"
           if contact_type in ("hr", "referral")
           else "ask about the role and whether it makes sense to talk")

    prompt = f"""Write a LinkedIn follow-up message. The recipient has just ACCEPTED
the candidate's connection request, so this is no longer a cold outreach.

{_candidate_block(pitch, role)}

VACANCY OF INTEREST:
- Title: {job_title or 'n/a'}
- Company: {company or 'n/a'}
- Link: {job_url or 'n/a'}

RECIPIENT: {first_name}{f' ({contact_role})' if contact_role else ''}.

{RULES}
- Open by briefly thanking them for connecting. Do not repeat a cold
  introduction - they already accepted.
- Length: 500-800 characters. Short paragraphs.
- Then {ask}.
- Name the exact vacancy and include its link verbatim: {job_url or 'n/a'}
- Mention that the resume is attached.
- Keep it easy to reply to.
- Sign off as {MY_SIGNATURE}."""

    text = _letter_or_empty(_ask_claude(prompt, 2000), first_name,
                            (job_url, MY_LINKEDIN_URL))
    if not text:
        request = ("Would you be open to referring me internally or passing my "
                   "profile to the hiring team?"
                   if contact_type in ("hr", "referral") else
                   "Would it make sense to have a short conversation about the role?")
        my_role = role or MY_ROLE
        text = (f"Hi {first_name},\n\n"
                f"Thank you for connecting!\n\n"
                f"I'm a {my_role} and I'm interested in the "
                f"{job_title or f'open {my_role}'} role{_company_part(company)}. "
                f"{request}\n\n"
                f"I'm attaching my resume for reference.\n\n"
                f"Thank you!\n{MY_SIGNATURE}")
    if job_url and job_url not in text:
        text += f"\n\nJob posting: {job_url}"
    return text


def score_job_relevance(jobs: list, pitch: str = None, role: str = None) -> list:
    """Ранжирует вакансии по релевантности через Claude API.

    Вакансии передаются по одному направлению: критерии для Business Analyst
    и Project Manager разные.
    """
    if not jobs:
        return []

    def clean_text(text: str) -> str:
        """Убирает символы которые ломают ASCII кодировку."""
        if not text:
            return '?'
        # Заменяем em-dash, en-dash и другие спецсимволы
        replacements = {
            '\u2014': '-',  # em-dash
            '\u2013': '-',  # en-dash
            '\u2012': '-',  # figure dash
            '\u2010': '-',  # hyphen
            '\u00e2': '',   # latin small letter a with circumflex
            '\u0080': '',   # padding character
            '\u0099': '',   # single graphic character introducer
        }
        for char, replacement in replacements.items():
            text = text.replace(char, replacement)
        # Не-ASCII раньше вырезалось целиком «чтобы не ломать кодировку» —
        # SDK шлёт UTF-8, а из "Zürich" получалось "Zrich". Только пробелы.
        return " ".join(text.split()) or '?'

    jobs_text = "\n".join([
        f"{i+1}. {clean_text(j.get('title','?'))} - {clean_text(j.get('company','?'))} ({clean_text(j.get('location','?'))})"
        for i, j in enumerate(jobs)
    ])

    # Критерии — из профиля кандидата, а не из захардкоженной строки: при
    # смене направления ранжирование иначе отстаёт молча.
    prompt = f"""Rate these job postings by relevance for a candidate targeting the role of {role or MY_ROLE}.

CANDIDATE BACKGROUND (summary):
{(pitch or MY_PITCH).strip()[:1200]}

Adjacent roles are acceptable, but rank postings whose title matches the target role higher.

Jobs:
{jobs_text}

Return ONLY a JSON array of indices (1-based) sorted from most to least relevant, e.g.: [3, 1, 7, 2]
No explanation, just the array."""

    try:
        message = client.messages.create(
            model=RANKING_MODEL,
            # Ответ — массив номеров, и он растёт вместе со списком. Когда
            # он не умещается, ответ обрывается без закрывающей скобки и
            # ранжирование пропадает — поэтому запас считаем от длины.
            max_tokens=max(200, 60 + 4 * len(jobs)),
            messages=[{"role": "user", "content": prompt}]
        )
        import json
        # content[0] может быть блоком размышления — берём первый с текстом.
        text = ""
        for block in message.content:
            t = getattr(block, "text", None)
            if t and t.strip():
                text = t.strip()
                break
        match = re.search(r'\[[\d,\s]+\]', text)
        if match:
            indices = json.loads(match.group())
            sorted_jobs, added = [], set()
            for idx in indices:
                # повтор номера в ответе не должен дать вакансию дважды
                if 1 <= idx <= len(jobs) and idx - 1 not in added:
                    sorted_jobs.append(jobs[idx - 1])
                    added.add(idx - 1)
            for i, j in enumerate(jobs):
                if i not in added:
                    sorted_jobs.append(j)
            return sorted_jobs
        print("   ⚠️ Ранжирование не разобрано — вакансии идут в порядке выдачи")
    except Exception as e:
        _raise_if_fatal(e)
        print(f"   ⚠️ Ошибка ранжирования: {e}")

    return jobs


# Суждение о требованиях вакансии — не место для самой дешёвой модели:
# ошибка в одну сторону тратит обращение впустую, в другую — теряет вакансию.
FIT_MODEL = MESSAGE_MODEL

# Версия правил отбора. Сохранённые вердикты с другой версией считаются
# устаревшими и перепроверяются — иначе после правки правил вакансии,
# проверенные раньше, навсегда остались бы с прежним решением.
# 2 — добавлен отсев ролей НИЖЕ уровня кандидата (junior, стажировки).
FIT_RULES_REV = 2


def assess_fit(job_title: str, company: str, job_description: str,
               pitch: str = None, role: str = None) -> dict:
    """Хватает ли кандидату опыта для вакансии — до любого обращения.

    {"verdict": "fit" | "stretch" | "mismatch" | "unknown", "reason": str}

    Зачем: 22.09 на отклик по Senior CAMS Business Analyst (Luxoft) коллега
    ответил, что там требуют 10+ лет и опыт с выпуском карт и Hogan, которых
    в резюме нет. Такие отклики только портят впечатление. Отсеиваем лишь
    ЯВНОЕ несоответствие; «с натяжкой» — откликаемся.

    Пустое описание или сбой API → "unknown": вакансию не отбрасываем, но и
    людям по ней не пишем — main.py откладывает её до следующего прогона.
    """
    # Описание целиком (до 6000): раздел требований обычно в конце.
    desc = " ".join((job_description or "").split())[:6000]
    if not desc:
        return {"verdict": "unknown", "reason": "описание вакансии не загрузилось"}

    prompt = f"""You screen a job posting for a candidate BEFORE any outreach. The goal is to
avoid applying where the candidate CLEARLY lacks what the role requires: recruiters
notice and reject such applications (one replied that a role needed 10+ years and
card-issuing experience the CV does not show).

The candidate is applying for {role or MY_ROLE} roles.

CANDIDATE BACKGROUND (the only source of facts about the candidate):
{(pitch or MY_PITCH).strip()}

VACANCY:
- Title: {job_title or 'n/a'}
- Company: {company or 'n/a'}
- Description: {desc}

Verdicts:
- "mismatch" - ONLY if at least one HARD requirement is clearly not met:
  * the required years of experience exceed the candidate's by 3 or more
    (count the candidate's years from BACKGROUND);
  * the requirements/qualifications EXPLICITLY demand experience with a specific
    product, platform, tool or narrow domain, and BACKGROUND shows none (e.g.
    "5+ years with Hogan / CAMS", "experience with a core-banking platform X",
    "SAP FICO consultant", "hands-on production Python");
  * a nationality, citizenship or residency condition the candidate does not meet
    (BACKGROUND says the candidate is relocating, so "UAE Nationals only" or
    "Emiratis only" is not met);
  * a language that is not listed in BACKGROUND is required;
  * a professional licence or certification is mandatory and absent from BACKGROUND;
  * the role is clearly BELOW the candidate's level: the title or the requirements
    mark it as junior, intern, graduate, trainee or entry level, or the required
    experience is 3 or more years below the candidate's (e.g. "1-2 years" for a
    candidate with 5+). Such an application looks like a step back and is treated
    the same as a missing requirement.
- "stretch" - noticeable gaps but none of the above: adjacent domain, a year or two
  short, some missing tools.
- "fit" - the core requirements are covered by BACKGROUND.

Rules:
- "preferred", "nice to have", "a plus", "ideally" are NOT hard requirements.
- Do NOT infer required expertise from the responsibilities: a role that works on
  lending products does not require prior credit-risk experience unless the
  requirements say so.
- If the description is vague about a requirement, do not assume it - choose "stretch".
- Judge only against BACKGROUND; do not invent experience the candidate has or lacks.

Return ONLY JSON:
{{"verdict": "fit" | "stretch" | "mismatch", "reason": "<one short sentence in Russian naming the decisive requirement>"}}"""

    try:
        # Модель сначала отвечает блоком размышлений: при 400 токенах она до
        # ответа не доходила, и вердикт терялся (Amazon «UAE National»
        # вышел "unknown" — то есть прошёл бы фильтр).
        resp = client.messages.create(
            model=FIT_MODEL,
            max_tokens=2000,
            messages=[{"role": "user", "content": prompt}],
        )
        text = next((b.text for b in resp.content if getattr(b, "text", None)), "")
    except Exception as e:
        _raise_if_fatal(e)
        print(f"   ⚠️ Проверка соответствия не удалась ({str(e)[:80]}) — не отсеиваю")
        return {"verdict": "unknown", "reason": "проверка не удалась"}
    return _parse_fit(text)


def _parse_fit(text: str) -> dict:
    """Ответ модели → {"verdict", "reason"}; всё непонятное — "unknown"."""
    import json
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        data = json.loads(m.group()) if m else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    verdict = str(data.get("verdict", "")).strip().lower()
    if verdict not in ("fit", "stretch", "mismatch"):
        verdict = "unknown"
    reason = " ".join(str(data.get("reason", "")).split())[:200]
    return {"verdict": verdict, "reason": reason}
