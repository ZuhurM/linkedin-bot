import re

import anthropic
from config import (
    ANTHROPIC_API_KEY, MY_NAME, MY_ROLE, MY_PITCH, MY_LINKEDIN_URL,
)

client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

# Для текстов берём модель посильнее, чем для ранжирования: объём крошечный
# (единицы сообщений в день), а качество формулировок влияет на отклик.
MESSAGE_MODEL = "claude-sonnet-5"
RANKING_MODEL = "claude-haiku-4-5-20251001"

# LinkedIn режет записку к connect-запросу: 200 символов без Premium.
CONNECT_NOTE_LIMIT = 200

# ---------------------------------------------------------------- шаблоны
# Используются как запасной вариант, если Claude недоступен.

FULL_MESSAGE_TEMPLATE = """Hello, {first_name}!

My name is Zukhur Mirzomamadov, and I'm a Business Analyst with over 5 years of experience in IT, e-commerce, and fintech (Sber, Yandex.Market, OZON). I work at the intersection of business processes, data, and product.

My experience in brief:
- Business process analysis (AS-IS / TO-BE), requirements gathering and documentation
- Analytical tooling and dashboards: SQL, Power BI, DataLens, Tableau, Grafana
- Hypothesis testing, A/B tests, cohort, funnel and unit-economics analysis
- Working with cross-functional teams and reporting to senior management

I'd be glad to discuss how my experience could be useful for the {job_title} role.
I'm sending you my resume for review.

Thank you for your time and attention!"""

REFERRAL_MESSAGE_TEMPLATE = """Hello, {first_name}!

I hope you're doing well. I came across the {job_title} opening at {company} and I'm very excited about it - it aligns closely with my background in business analysis.

I have 5+ years of experience in IT, e-commerce, and fintech as a Business Analyst. I'd be incredibly grateful if you could refer me internally or share my profile with the hiring team.

Here is the job posting: {job_url}

My LinkedIn profile: {my_linkedin}

Thank you so much for considering this - I truly appreciate it!

Best regards,
Zukhur"""


# ------------------------------------------------------------- утилиты

def clean_full_name(raw: str) -> str:
    """Полное имя из замусоренной строки поиска LinkedIn.

    Источник мусора: карточки в поиске людей склеивают весь текст без
    разделителей ("Charlotte Brown Charlotte Brown  2ndTalent Acquisition
    @ Kraken..."), а имя внутри почти всегда продублировано дважды подряд.
    Используется везде, где раньше в лог/приветствие/консоль уходила
    вся эта строка целиком.
    """
    if not raw:
        return ""
    text = re.split(r"[•|·]|\d(?:st|nd|rd|th)\b", raw.strip())[0]
    # Не трогаем точку на границе: это часто инициал ("M."), а не мусор.
    # Срезав её только у второго повтора, сломали бы дедуп ниже.
    text = text.strip(" ,;")
    if not text:
        return ""
    words = text.split()
    n = len(words)
    if n >= 2 and n % 2 == 0 and words[: n // 2] == words[n // 2 :]:
        words = words[: n // 2]
    return " ".join(words)


def first_name_of(full_name: str) -> str:
    """Достаёт имя из строки поиска LinkedIn.

    В выдаче имя приходит замусоренным: "Charlotte Brown Charlotte Brown
    - 2ndTalent Acquisition @ Kraken...". Берём начало строки до первого
    разделителя и отбрасываем дубль имени.
    """
    if not full_name:
        return "there"
    text = full_name.strip()
    # обрезаем по разделителям, с которых начинается «мусорный хвост»
    text = re.split(r"[•|·]|\d(?:st|nd|rd|th)\b", text)[0]
    words = [w for w in text.split() if w]
    if not words:
        return "there"
    name = words[0].strip(",.:;")
    # имя часто продублировано ("Charlotte Brown Charlotte Brown")
    return name if len(name) > 1 else "there"


def _shorten(text: str, limit: int) -> str:
    """Обрезает по границе предложения/слова, не посреди слова."""
    text = text.strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    for sep in (". ", "! ", "? "):
        pos = cut.rfind(sep)
        if pos > limit * 0.5:
            return cut[:pos + 1].strip()
    pos = cut.rfind(" ")
    return (cut[:pos] if pos > 0 else cut).strip()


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
        print(f"   ⚠️ Claude не сгенерировал текст ({str(e)[:90]}) — беру шаблон")
        return ""


def _candidate_block() -> str:
    # Питч многострочный и структурированный — схлопывать его в одну строку
    # нельзя, иначе теряются разделы и списки достижений.
    return f"""CANDIDATE (the person writing):
- Name: {MY_NAME} (Zukhur Mirzomamadov)
- Target role: {MY_ROLE}
- LinkedIn: {MY_LINKEDIN_URL}

BACKGROUND (the only source of facts about the candidate):
{MY_PITCH.strip()}"""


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
                     job_url: str = "") -> str:
    """Полное письмо рекрутеру под конкретную вакансию.

    Короткого варианта под записку к connect больше нет: записки мы не
    прикладываем, полное письмо уходит отдельно — сразу или после принятия
    запроса в контакты.
    """
    first_name = first_name_of(recruiter_name)

    prompt = f"""Write a LinkedIn direct message to a recruiter about a specific vacancy.

{_candidate_block()}

{_job_block(job_title, company, job_description)}

RECIPIENT: {first_name}{f' ({contact_role})' if contact_role else ''} - recruiter for this vacancy.

{RULES}
- Length: 700-1100 characters. Short paragraphs.
- Explain briefly why this specific role fits the candidate's experience.
- Name the exact vacancy the candidate is applying to and include its link
  verbatim: {job_url or 'n/a'}
- Mention that the resume is attached.
- End with a polite call to discuss."""
    text = _ask_claude(prompt, 2000)
    if not text:
        text = FULL_MESSAGE_TEMPLATE.format(
            first_name=first_name, job_title=job_title or "this")
    # Ссылка на вакансию обязательна: получатель должен видеть, о какой
    # именно позиции речь, без догадок.
    if job_url and job_url not in text:
        text += f"\n\nJob posting: {job_url}"
    return text


def generate_referral_message(contact_name: str, company: str, job_url: str,
                              job_title: str = "", job_description: str = "",
                              contact_role: str = "", contact_type: str = "referral") -> str:
    """Просьба о реферале — сотруднику компании или её HR."""
    first_name = first_name_of(contact_name)

    who = ("an HR / talent acquisition person at the company"
           if contact_type == "hr" else
           "an employee working in a similar role at the company")

    prompt = f"""Write a short LinkedIn message asking for a referral for a specific vacancy.

{_candidate_block()}

{_job_block(job_title, company, job_description)}

RECIPIENT: {first_name}{f' ({contact_role})' if contact_role else ''} - {who}.

{RULES}
- Length: 600-900 characters. Short paragraphs.
- Politely ask them to refer the candidate internally or pass the profile to
  the hiring team. Make the ask easy to say yes to.
- Include the job link exactly as: {job_url}
- Include the LinkedIn profile exactly as: {MY_LINKEDIN_URL}
- Sign off as Zukhur."""
    text = _ask_claude(prompt, 2000)
    if not text:
        return REFERRAL_MESSAGE_TEMPLATE.format(
            first_name=first_name, company=company, job_url=job_url,
            my_linkedin=MY_LINKEDIN_URL, job_title=job_title or "an open")

    # страхуемся: ссылки должны присутствовать
    if job_url and job_url not in text:
        text += f"\n\nJob posting: {job_url}"
    if MY_LINKEDIN_URL not in text:
        text += f"\nMy LinkedIn: {MY_LINKEDIN_URL}"
    return text



def generate_followup_message(contact_name: str, company: str, job_title: str = "",
                              contact_role: str = "", contact_type: str = "referral",
                              job_url: str = "") -> str:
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

{_candidate_block()}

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
- Keep it easy to reply to."""

    text = _ask_claude(prompt, 2000)
    if not text:
        text = (f"Hi {first_name},\n\n"
                f"Thank you for connecting!\n\n"
                f"I'm a Business Analyst with 5+ years in IT, e-commerce and fintech "
                f"(Sber, Yandex.Market, OZON), focused on process analysis, requirements "
                f"and BI tooling (SQL, Power BI, DataLens, Grafana).\n\n"
                f"I'm interested in the {job_title or 'open Business Analyst'} role"
                f"{f' at {company}' if company and company != '—' else ''}. "
                f"Would you be open to referring me internally or passing my profile "
                f"to the hiring team?\n\n"
                f"I'm attaching my resume for reference.\n\n"
                f"Thank you!\nZukhur")
    if job_url and job_url not in text:
        text += f"\n\nJob posting: {job_url}"
    return text


def score_job_relevance(jobs: list) -> list:
    """Ранжирует вакансии по релевантности через Claude API."""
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
        # Убираем все не-ASCII символы кроме базовой латиницы
        return text.encode('ascii', errors='ignore').decode('ascii').strip() or '?'

    jobs_text = "\n".join([
        f"{i+1}. {clean_text(j.get('title','?'))} - {clean_text(j.get('company','?'))} ({clean_text(j.get('location','?'))})"
        for i, j in enumerate(jobs)
    ])

    prompt = f"""Rate these job postings by relevance for a Business Analyst candidate with 5+ years in IT, fintech and e-commerce (process analysis, requirements, SQL/BI dashboards, A/B testing). Adjacent product/analytics roles are acceptable but rank pure Business/Systems/Data Analyst roles higher.

Jobs:
{jobs_text}

Return ONLY a JSON array of indices (1-based) sorted from most to least relevant, e.g.: [3, 1, 7, 2]
No explanation, just the array."""

    try:
        # Гарантируем что весь prompt ASCII-safe
        safe_prompt = prompt.encode('ascii', errors='replace').decode('ascii')
        message = client.messages.create(
            model="claude-haiku-4-5-20251001",
            max_tokens=100,
            messages=[{"role": "user", "content": safe_prompt}]
        )
        import json, re
        text = message.content[0].text.strip()
        match = re.search(r'\[[\d,\s]+\]', text)
        if match:
            indices = json.loads(match.group())
            sorted_jobs, added = [], set()
            for idx in indices:
                if 1 <= idx <= len(jobs):
                    sorted_jobs.append(jobs[idx - 1])
                    added.add(idx - 1)
            for i, j in enumerate(jobs):
                if i not in added:
                    sorted_jobs.append(j)
            return sorted_jobs
    except Exception as e:
        print(f"   ⚠️ Ошибка ранжирования: {e}")

    return jobs
