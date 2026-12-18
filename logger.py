import csv
import re
import json
import os
import shutil
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote
from config import LOG_FILE

# Память о вакансиях: какие уже отработаны, к каким вернуться. Без неё бот
# каждый день заново открывал одни и те же 15 свежайших вакансий — одна в
# логе открывалась в 5 разных дней — и упирался в «всем уже писали».
JOBS_STATE_FILE = str(Path(LOG_FILE).with_name("jobs_state.json"))

# Локальный бэкап log.csv и jobs_state.json: вся история обращений живёт
# только на этом компьютере (в git они не попадают — личные данные), а бот
# сам же их и переписывает каждый прогон. BACKUPS_KEEP — копий на файл;
# больше — старые удаляются, чтобы папка не росла бесконечно.
BACKUPS_DIR = str(Path(LOG_FILE).with_name("backups"))
BACKUPS_KEEP = 14


def backup_data_files() -> None:
    """Копирует log.csv и jobs_state.json в backups/ с меткой времени.

    Сбой бэкапа не должен останавливать прогон: это страховка, а не защита
    от отправки не тому (как do_not_contact.txt), поэтому ошибка только
    печатается.
    """
    try:
        os.makedirs(BACKUPS_DIR, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        for src in (LOG_FILE, JOBS_STATE_FILE):
            if not os.path.exists(src):
                continue
            name = os.path.basename(src)
            shutil.copy2(src, os.path.join(BACKUPS_DIR, f"{stamp}_{name}"))
            # подчистка — раздельно по каждому файлу, по времени в имени
            old = sorted(Path(BACKUPS_DIR).glob(f"*_{name}"))
            for p in old[:-BACKUPS_KEEP]:
                p.unlink()
    except Exception as e:
        print(f"   ⚠️ Бэкап log.csv/jobs_state.json не удался: {str(e)[:100]}")

# Причины отказа, после которых повторять обращение бессмысленно: они про
# сам профиль, а не про сбой. Таймауты и «нет поля ввода» сюда не входят —
# им положена ещё одна попытка (писать можно станет после принятия).
# Окончательным считается только то, что бот реально прочитал: страница,
# которая не догрузилась или не прочиталась, пишет свою причину
# («профиль не прочитался», «имя в окне не прочиталось»), и она не здесь.
#
# Старая формулировка «У профиля нет своей ссылки приглашения» больше НЕ
# окончательная: у профилей с кнопками Follow + Message ссылка лежала в меню
# More, которое бот тогда не открывал. 18.09 так записали шестерых, и без
# этой правки они выпали бы навсегда.
#
# Раньше здесь стояло общее «не пишу» — под него попадали и сбои чтения:
# «нет своей ссылки на переписку», «в ссылке нет URN». Окончательный из
# них только стоп-лист.
FINAL_FAILURE_MARKERS = (
    "ни на профиле, ни в меню More",   # ссылки приглашения нет нигде
    "do_not_contact.txt",      # стоп-лист
    "не для адресата",         # окно приглашения открылось на другого
    "заблокировал кнопку",     # LinkedIn просит email адресата
)

# Send нажата, а подтвердить отправку не удалось (поле ввода исчезло, письма
# в треде не видно). Письмо могло уйти, и повтор прислал бы второе с резюме,
# поэтому такой контакт считается «уже написанным» (см. _iter_success_rows),
# в отличие от окончательных отказов — без срока давности. Проверяет владелец.
UNCONFIRMED_SEND_MARKER = "Отправка не подтверждена"

# Окончательный отказ — не навсегда. Причину пишет бот по тому, что увидел
# на странице, и если LinkedIn сменит вёрстку, «ссылки нет нигде» начнёт
# писаться всем подряд. Через 30 дней человек возвращается в работу: для
# настоящего отказа это одна лишняя проверка в месяц, для ложного — предел
# ущерба.
FINAL_FAILURE_TTL_DAYS = 30

# Новые колонки — только в конец: старые строки дополняются пустыми
# значениями при init_log, порядок существующих не меняется.
HEADERS = ["date", "time", "company", "job_title", "job_url", "location", "recruiter",
           "recruiter_url", "action", "message_delivered", "message", "status", "reason",
           "contact_type", "direction"]


def init_log():
    """Создаёт лог-файл, а существующему дописывает недостающие колонки.

    Без этого новая колонка (contact_type) писалась бы в строки, у которых
    в заголовке её нет, и при чтении терялась. Перед перезаписью — копия
    log.csv.bak.
    """
    if not os.path.exists(LOG_FILE):
        with open(LOG_FILE, "w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerow(HEADERS)
        return
    with open(LOG_FILE, "r", newline="", encoding="utf-8") as f:
        reader = csv.reader(f)
        header = next(reader, None)
        rows = list(reader)
    if header is None:
        with open(LOG_FILE, "w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerow(HEADERS)
        return
    missing = [h for h in HEADERS if h not in header]
    if not missing:
        return
    shutil.copy(LOG_FILE, LOG_FILE + ".bak")
    new_header = header + missing
    with open(LOG_FILE, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(new_header)
        for r in rows:
            writer.writerow(r + [""] * (len(new_header) - len(r)))
    print(f"   📒 В лог добавлены колонки: {', '.join(missing)} (копия: {LOG_FILE}.bak)")


def write_log(job: dict, message: str, status: bool, reason: str = "", action: str = ""):
    """Записывает результат в CSV лог.

    action — что РЕАЛЬНО сделали: "message" (текст доставлен) или "connect"
    (ушёл только запрос в контакты, текст НЕ доставлен). Колонка message
    хранит сгенерированный текст, поэтому без явного признака доставки лог
    читается так, будто письмо отправлено, хотя оно могло не уйти.
    """
    now = datetime.now()
    delivered = bool(status) and action == "message"
    if action == "pending":
        # Ничего не отправляли: у человека уже висит наш прошлый запрос.
        human_status = "⏸ Ожидает принятия (запрос отправлен ранее)"
    elif action == "closed":
        # Снят с очереди: писать ему не будем (см. get_closed_urls).
        human_status = "🗄 Закрыт (не пишем)"
    elif action == "reply":
        # Человек ответил на письмо; в колонке message — его ответ, как
        # его показывает список переписок (см. main.record_replies).
        human_status = "💬 Ответил"
    elif action == "talk":
        # После письма бота в переписке есть твоё сообщение: разговор шёл.
        human_status = "💬 Был разговор"
    elif action.startswith("outcome_"):
        # Отметка владельца о результате (см. record_outcome): ничего не
        # отправляли, ни один счётчик эту строку не читает.
        human_status = f"🎯 Результат: {OUTCOME_STAGES.get(action[8:], action[8:])}"
    elif not status:
        human_status = "❌ Ошибка"
    elif delivered:
        human_status = "✅ Сообщение отправлено"
    else:
        human_status = "🤝 Connect (без сообщения)"
    row = [
        now.strftime("%Y-%m-%d"),
        now.strftime("%H:%M:%S"),
        job.get("company", "—"),
        job.get("title", "—"),
        job.get("url", "—"),
        job.get("location", "—"),
        job.get("recruiter_name", "—"),
        job.get("recruiter_url", "—"),
        action or "—",
        "да" if delivered else "нет",
        message,
        human_status,
        reason,
        job.get("contact_type", "") or "",
        # направление вакансии: от него зависит, какое резюме и питч
        # использовать при дожиме после принятия приглашения
        job.get("direction", "") or "",
    ]
    with open(LOG_FILE, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(row)


def get_today_count() -> int:
    """Сколько СООБЩЕНИЙ доставлено сегодня (connect не в счёт)."""
    if not os.path.exists(LOG_FILE):
        return 0
    today = datetime.now().strftime("%Y-%m-%d")
    count = 0
    with open(LOG_FILE, "r", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row.get("date") != today:
                continue
            # Считаем ТОЛЬКО доставленные сообщения: connect-запрос (🤝) —
            # это ещё не разговор, и в дневной лимит он не входит.
            if row.get("status", "").startswith("✅"):
                count += 1
    return count


def _iter_success_rows():
    """Строки лога с успешным исходящим действием: (url, action)."""
    if not os.path.exists(LOG_FILE):
        return
    with open(LOG_FILE, "r", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            url = row.get("recruiter_url", "")
            if not url or url == "—":
                continue
            status = row.get("status", "")
            if UNCONFIRMED_SEND_MARKER in (row.get("reason") or ""):
                # письмо могло уйти — повторять нельзя (см. маркер)
                yield url, "message"
                continue
            if not (status.startswith("✅") or status.startswith("🤝") or status.startswith("⏸")):
                continue
            action = (row.get("action") or "").strip().lower()
            if action == "pending":
                action = "connect"   # запрос висит — писать пока нельзя
            if action not in ("message", "connect"):
                # строки старого формата — определяем по тексту причины
                action = "connect" if "connect" in (row.get("reason") or "").lower() else "message"
            yield url, action


def get_messaged_urls() -> set:
    """URL людей, которым РЕАЛЬНО отправлено сообщение.

    Только они считаются 'уже написанными'. Connect-запрос сюда не входит:
    добавление в контакты — это ещё не переписка, такому человеку предстоит
    написать позже, когда он примет запрос.
    """
    return {url for url, action in _iter_success_rows() if action == "message"}


def get_pending_connect_urls() -> set:
    """URL людей, которым отправлен connect-запрос и он ещё не отработан.

    Писать им пока нельзя (LinkedIn не даст до принятия запроса), но и
    'написанными' они не считаются — когда появится проверка принятия
    приглашения, именно этот список станет очередью на отправку сообщения.
    """
    return {url for url, action in _iter_success_rows() if action == "connect"}




def print_summary():
    """Печатает итоговую статистику."""
    if not os.path.exists(LOG_FILE):
        print("Лог пустой.")
        return
    today_actions = get_today_count()
    messaged = len(get_messaged_urls())
    # Настоящая очередь, а не «кому когда-либо уходило приглашение»: там же
    # сидели и те, кто давно принял и получил письмо, и снятые с очереди —
    # 28.09 печаталось 97 при очереди в 56.
    pending = len(get_pending_connect_records())
    print(f"\n📊 Статистика:")
    print(f"   Сегодня доставлено сообщений: {today_actions}")
    print(f"   Всего доставлено сообщений: {messaged}")
    print(f"   Ждут принятия приглашения: {pending}")
    stats = reply_stats()
    if stats["letters"]:
        share = round(100 * stats["replied"] / stats["letters"])
        parts = ", ".join(f"{label} {got}/{total}" for label, got, total in stats["by_type"])
        print(f"   Ответили на письма: {stats['replied']} из {stats['letters']} ({share}%)"
              + (f" — {parts}" if parts else ""))
        if stats["talked"]:
            print(f"   Был разговор без видимого ответа: {stats['talked']}")
    if get_outcomes():
        print_outcomes()
    print(f"   Лог сохранён в: {LOG_FILE}")


def print_outcomes():
    """Воронка «письмо → ответ → созвон → интервью → оффер» (см. outcome_stats)."""
    st = outcome_stats()
    t = st["total"]
    print(f"   Результаты писем: созвон {t['call']}, интервью {t['interview']}, "
          f"оффер {t['offer']}, отказ {st['rejected']}")
    try:
        import config as _cfg
        roles = {k: v.get("role", k) for k, v in getattr(_cfg, "DIRECTIONS", {}).items()}
    except Exception:
        roles = {}
    for title, rows, name in (("по направлениям", st["by_direction"],
                               lambda d: roles.get(d, d) or "направление не записано"),
                              ("по типу контакта", st["by_type"], lambda label: label)):
        print(f"   Воронка {title} (письма → ответ → созвон → интервью → оффер):")
        for label, *nums in rows:
            print(f"      {name(label)}: " + " → ".join(map(str, nums)))

def get_delivered_letters() -> dict:
    """{url: запись} по людям, которым письмо доставлено, — первое письмо каждому.

    Тип контакта и направление берутся из любой строки человека: у письма
    после принятия приглашения они записаны не всегда, а у приглашения есть.
    """
    if not os.path.exists(LOG_FILE):
        return {}
    letters, extra = {}, {}
    with open(LOG_FILE, "r", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            url = row.get("recruiter_url", "")
            if not url or url == "—":
                continue
            for field in ("contact_type", "direction"):
                if row.get(field):
                    extra.setdefault(url, {})[field] = row[field]
            if (row.get("status") or "").startswith("✅") and url not in letters:
                letters[url] = {
                    "url": url, "name": row.get("recruiter", ""),
                    "company": row.get("company", ""), "job_title": row.get("job_title", ""),
                    "job_url": row.get("job_url", ""), "date": row.get("date", ""),
                    "message": row.get("message", "") or "",
                }
    for url, rec in letters.items():
        rec["contact_type"] = extra.get(url, {}).get("contact_type", "")
        rec["direction"] = extra.get(url, {}).get("direction", "")
    return letters


def get_replies() -> dict:
    """{url: {"kind": "reply" | "talk", "date"}} — кто ответил на письмо.

    Последняя отметка по человеку; дата — день, когда бот её поставил.
    Отметок обычно одна, вторая появляется, когда «был разговор» сменяется
    увиденным ответом (см. main.record_replies).
    """
    if not os.path.exists(LOG_FILE):
        return {}
    replies = {}
    with open(LOG_FILE, "r", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            url = row.get("recruiter_url", "")
            if url and url != "—" and (row.get("status") or "").startswith("💬"):
                replies[url] = {
                    "kind": "talk" if (row.get("action") or "") == "talk" else "reply",
                    "date": row.get("date", "")}
    return replies


# Как называть тип контакта в сводке
CONTACT_LABELS = (("recruiter", "рекрутеры вакансий"), ("hr", "HR"),
                  ("referral", "коллеги"), ("", "тип не записан"))


def reply_stats() -> dict:
    """Сколько писем и ответов.

    {"letters", "replied", "talked", "by_type": [(подпись, ответов, писем)]}.
    Ответом считается только увиденный ответ человека. «Был разговор» —
    последнее слово в диалоге твоё, ответа не видно — идёт отдельно: раньше
    он засчитывался в ответы и завышал долю (24% вместо 9%).
    """
    letters, replies = get_delivered_letters(), get_replies()
    answered = {u for u, r in replies.items() if r["kind"] == "reply"}
    talked = {u for u, r in replies.items() if r["kind"] == "talk"}
    by_type = []
    for key, label in CONTACT_LABELS:
        urls = [u for u, r in letters.items() if (r["contact_type"] or "") == key]
        if urls:
            by_type.append((label, sum(u in answered for u in urls), len(urls)))
    return {"letters": len(letters), "replied": sum(u in answered for u in letters),
            "talked": sum(u in talked for u in letters), "by_type": by_type}


def get_pending_connect_records() -> list:
    """Кому ушёл connect и кто ещё не получил сообщение.

    Возвращает [{url, name, company, job_title, job_url, message}] — текст
    письма берётся из той же строки лога, где записан connect, поэтому после
    принятия запроса его можно отправить, ничего не генерируя заново.
    """
    if not os.path.exists(LOG_FILE):
        return []
    messaged = get_messaged_urls()
    closed = get_closed_urls()
    best, invited = {}, {}
    with open(LOG_FILE, "r", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            url = row.get("recruiter_url", "")
            if not url or url == "—" or url in messaged or url in closed:
                continue
            status = row.get("status", "")
            if not (status.startswith("🤝") or status.startswith("⏸")):
                continue
            # дата самого первого приглашения: лог идёт по времени
            invited.setdefault(url, row.get("date", ""))
            # более поздняя запись перетирает раннюю; текст письма берём
            # из той, где он вообще есть
            prev = best.get(url)
            message = (row.get("message") or "").strip()
            if prev and not message:
                continue
            best[url] = {
                "url": url,
                "name": row.get("recruiter", ""),
                "company": row.get("company", ""),
                "job_title": row.get("job_title", ""),
                "job_url": row.get("job_url", "") or (prev or {}).get("job_url", ""),
                "message": message or (prev or {}).get("message", ""),
                # кто это — рекрутер вакансии, HR или коллега: от этого
                # зависит текст дожима после принятия приглашения
                "contact_type": (row.get("contact_type") or (prev or {}).get("contact_type") or ""),
                "direction": (row.get("direction") or (prev or {}).get("direction") or ""),
            }
    for url, rec in best.items():
        rec["invited"] = invited.get(url, "")
    return list(best.values())

# Причина отказа, когда клик по отправке прошёл, а профиль Pending не
# показал. Приглашение при этом часто всё-таки уходит (см. ниже).
UNCONFIRMED_CONNECT_MARKER = "не показал Pending"


def _is_note(row: dict) -> bool:
    """Строка-пометка, а не попытка связаться: ответ, разговор, результат.

    Читатели «последней строки человека» должны её пропускать: иначе отметка
    результата снимала бы окончательный отказ (бот попробовал бы снова того,
    кого закрыли ради безопасности) и сверку неподтверждённого приглашения.
    """
    action = row.get("action") or ""
    return action in ("reply", "talk") or action.startswith("outcome_")


def get_unconfirmed_connect_records() -> list:
    """Контакты, чью последнюю попытку бот записал как «Pending не показан».

    04.11 и 07.11 так записали двоих, а оба приглашения ушли: у одного
    профиль показал Pending с опозданием, у другого не показывает вовсе —
    статус спрятан в меню. С записью «❌» человек не попадает в очередь
    дожима: примет приглашение — письма не получит. Сверка — по списку
    висящих приглашений (см. main.follow_up_accepted).

    Возвращает строки лога (dict) — последнюю запись по каждому такому URL.
    """
    if not os.path.exists(LOG_FILE):
        return []
    last = {}
    with open(LOG_FILE, "r", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            url = row.get("recruiter_url", "")
            if url and url != "—" and not _is_note(row):
                last[url] = row
    return [row for row in last.values()
            if (row.get("status") or "").startswith("❌")
            and UNCONFIRMED_CONNECT_MARKER in (row.get("reason") or "")]


def get_connects_last_week() -> int:
    """Сколько connect-запросов успешно ушло за последние 7 дней.

    У LinkedIn помимо дневного есть НЕДЕЛЬНЫЙ потолок приглашений (порядка
    100-200 для бесплатного аккаунта). При его достижении запросы начинают
    молча отклоняться: клик проходит, а Pending не появляется — именно так
    выглядела часть наших ошибок "Не удалось найти кнопку отправки Connect".
    """
    if not os.path.exists(LOG_FILE):
        return 0
    from datetime import timedelta
    cutoff = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")
    count = 0
    with open(LOG_FILE, "r", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row.get("date", "") < cutoff:
                continue
            if row.get("status", "").startswith("🤝"):
                count += 1
    return count

def get_final_failure_urls() -> set:
    """Контакты, у которых ПОСЛЕДНЯЯ попытка упёрлась в окончательную причину.

    Их незачем трогать снова: профиль без ссылки приглашения таким и
    останется, а каждая повторная попытка съедала слот прогона (11.09 так
    ушло два слота из 15 на одних и тех же людей).
    """
    if not os.path.exists(LOG_FILE):
        return set()
    from datetime import timedelta
    cutoff = (datetime.now() - timedelta(days=FINAL_FAILURE_TTL_DAYS)).strftime("%Y-%m-%d")
    last = {}
    with open(LOG_FILE, "r", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            url = row.get("recruiter_url", "")
            if url and url != "—" and not _is_note(row):
                last[url] = (row.get("status", ""), row.get("reason", "") or "",
                             row.get("date", ""))
    return {url for url, (status, reason, date) in last.items()
            if status.startswith("❌") and date >= cutoff
            and any(m in reason for m in FINAL_FAILURE_MARKERS)}


def load_jobs_state() -> dict:
    """{job_url: {status, updated, title, company}}."""
    try:
        with open(JOBS_STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}
    except json.JSONDecodeError:
        # Раньше повреждённый файл молча считался пустым, и первая же
        # запись затирала им всю память о вакансиях. Откладываем его в
        # сторону — вдруг пригодится — и говорим об этом вслух.
        broken = f"{JOBS_STATE_FILE}.broken-{datetime.now():%Y%m%d-%H%M%S}"
        os.replace(JOBS_STATE_FILE, broken)
        print(f"   ⚠️ Память вакансий повреждена — отложена в {broken}, "
              f"начинаю с пустой (писать повторно это не заставит: кому уже "
              f"писали, знает log.csv)")
        return {}


def mark_job(url: str, status: str, title: str = "", company: str = ""):
    """Запоминает исход по вакансии.

    done        — все найденные люди обойдены, возвращаться незачем;
    no_contacts — ни hiring team, ни людей в компании; повтор через 7 дней;
    open        — прервались по бюджету, остались новые люди;
    retry       — все обойдены, но часть с неокончательными ошибками;
    closed      — вакансия больше не принимает отклики.
    """
    state = load_jobs_state()
    rec = state.get(url, {})
    # поля проверки соответствия (fit) не трогаем — они от другой функции
    rec.update({"status": status, "updated": datetime.now().strftime("%Y-%m-%d"),
                "title": title or rec.get("title", ""),
                "company": company or rec.get("company", "")})
    state[url] = rec
    _save_jobs_state(state)


def _save_jobs_state(state: dict):
    _atomic_write(JOBS_STATE_FILE, json.dumps(state, ensure_ascii=False, indent=1))


def _atomic_write(path: str, text: str):
    """Пишет файл целиком или не трогает вовсе.

    open(..., "w") сначала обнуляет файл, и остановка посреди записи
    (pkill -9 — штатная остановка из README) оставляла бы половину JSON:
    память о вакансиях переписывается десятки раз за прогон. Пишем рядом
    во временный файл и подменяем одним вызовом — os.replace атомарен.
    """
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def set_job_fit(url: str, verdict: str, reason: str, title: str = "",
                company: str = "", rev=None):
    """Запоминает вердикт assess_fit, чтобы не спрашивать модель повторно.

    Хранится рядом со статусом вакансии, но отдельно от него: вакансия может
    быть «done» по людям и одновременно «mismatch» по опыту. rev — версия
    правил отбора, по которой получен вердикт.
    """
    state = load_jobs_state()
    rec = state.get(url, {"status": "", "title": title, "company": company})
    rec.update({"fit": verdict, "fit_reason": reason, "fit_rev": rev,
                "fit_checked": datetime.now().strftime("%Y-%m-%d")})
    state[url] = rec
    _save_jobs_state(state)


def get_job_fit(url: str, rev=None):
    """{"verdict", "reason"} из памяти вакансий или None, если не проверяли.

    Вердикт, полученный по другой версии правил, считается устаревшим:
    иначе правка правил не действовала бы на уже проверенные вакансии.
    """
    rec = load_jobs_state().get(url) or {}
    if not rec.get("fit"):
        return None
    if rev is not None and rec.get("fit_rev") != rev:
        return None
    return {"verdict": rec["fit"], "reason": rec.get("fit_reason", "")}


def skip_job_reason(url: str, state: dict, fit_rev=None) -> str:
    """Почему вакансию можно не открывать; '' — открывать.

    fit_rev — текущая версия правил отбора: вердикт, полученный по другой
    версии, не учитывается и вакансия проверяется заново.
    """
    rec = state.get(url)
    if not rec:
        return ""
    fit_current = fit_rev is None or rec.get("fit_rev") == fit_rev
    if rec.get("fit") == "mismatch" and fit_current:
        return "опыта явно не хватает"
    if rec.get("status") == "closed":
        return "вакансия закрыта"
    if rec.get("status") == "done":
        return "уже отработаны"
    if rec.get("status") == "no_contacts":
        try:
            age = (datetime.now() - datetime.strptime(rec["updated"], "%Y-%m-%d")).days
        except (KeyError, ValueError):
            age = 999
        if age < 7:
            return "без контактов, повтор через 7 дней"
    return ""


# Повторная выкладка одной и той же вакансии под новым номером: RapidData
# выложила «Business Analyst» четыре раза, и бот четырежды открывал её и
# отклонял (нужен опыт с API). Одного отказа для пропуска мало: у Halian
# первая «Senior Project Manager» требовала китайский, а следующие четыре
# с тем же названием подошли. Поэтому пропускаем, только если отказов было
# не меньше двух за последние 90 дней и ни разу вакансия не подошла.
REPEAT_MISMATCH_MIN = 2
REPEAT_MISMATCH_DAYS = 90
# Скрытый работодатель: под «Confidential» — разные компании
_HIDDEN_COMPANY = ("confiden", "undisclos", "anonym", "stealth", "vertraulich", "riservat")


def _job_key(title: str, company: str) -> tuple:
    norm = lambda s: " ".join((s or "").lower().split())
    return norm(company), norm(title)


def rejected_repeats(state: dict, fit_rev=None) -> set:
    """Пары (компания, название), где опыта не хватало раз за разом."""
    from datetime import timedelta
    cutoff = (datetime.now() - timedelta(days=REPEAT_MISMATCH_DAYS)).strftime("%Y-%m-%d")
    misses, suited = {}, set()
    for rec in state.values():
        if not isinstance(rec, dict) or not rec.get("fit"):
            continue
        key = _job_key(rec.get("title"), rec.get("company"))
        if not all(key) or any(w.startswith(_HIDDEN_COMPANY) for w in key[0].split()):
            continue
        if rec["fit"] in ("fit", "stretch"):
            suited.add(key)              # подходила хоть раз — открываем всегда
        elif (rec["fit"] == "mismatch" and (rec.get("fit_checked") or "") >= cutoff
              and (fit_rev is None or rec.get("fit_rev") == fit_rev)):
            misses[key] = misses.get(key, 0) + 1
    return {k for k, n in misses.items() if n >= REPEAT_MISMATCH_MIN and k not in suited}


def is_rejected_repeat(job: dict, repeats: set) -> bool:
    return _job_key(job.get("title"), job.get("company")) in repeats


# Результат за письмом, который отмечает владелец (outcome.py): бот видит
# ответы, но не созвоны и интервью. Этапы по возрастанию; отказ — отдельно.
OUTCOME_STAGES = {"call": "созвон", "interview": "интервью", "offer": "оффер",
                  "rejected": "отказ"}
_OUTCOME_RANK = {"call": 1, "interview": 2, "offer": 3}
_OUTCOME_ALIASES = {v: k for k, v in OUTCOME_STAGES.items()}


def _slug(url_or_slug: str) -> str:
    """Слаг профиля из адреса или сам слаг: «.../in/jane-roe/?trk=x» → «jane-roe»."""
    text = unquote((url_or_slug or "").strip())
    m = re.search(r"/in/([^/?#]+)", text)
    return (m.group(1) if m else text.strip("/")).lower()


def record_outcome(who: str, stage: str, note: str = "") -> dict:
    """Отмечает в журнале результат по человеку: созвон, интервью, оффер, отказ.

    who — адрес профиля или слаг; человек должен уже быть в журнале.
    Данные о вакансии, компании и направлении берутся из его письма, чтобы
    сводка могла считать, какое направление и тип контакта ведут к работе.
    """
    key = _OUTCOME_ALIASES.get((stage or "").strip().lower(), (stage or "").strip().lower())
    if key not in OUTCOME_STAGES:
        raise ValueError(f"неизвестный этап «{stage}»: "
                         f"{', '.join(f'{k} ({v})' for k, v in OUTCOME_STAGES.items())}")
    slug = _slug(who)
    letter = last = None
    extra = {}
    if slug and os.path.exists(LOG_FILE):
        with open(LOG_FILE, "r", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                if _slug(row.get("recruiter_url", "")) != slug:
                    continue
                for field in ("contact_type", "direction"):
                    if row.get(field):
                        extra.setdefault(field, row[field])
                last = row
                if (row.get("status") or "").startswith("✅"):
                    letter = row
    if last is None:
        raise ValueError(f"в журнале нет человека «{who}»")
    if letter is None:
        # воронка считает только доставленные письма — отметка пропала бы молча
        raise ValueError(f"письмо «{who}» не доставлено, результат в воронку не попадёт")
    best = letter
    job = {"company": best.get("company", "—"), "title": best.get("job_title", "—"),
           "url": best.get("job_url", "—"), "location": best.get("location", "—"),
           "recruiter_name": best.get("recruiter", "—"),
           "recruiter_url": best.get("recruiter_url", "—"),
           "contact_type": extra.get("contact_type", ""),
           "direction": extra.get("direction", "")}
    write_log(job, note, True, f"Результат: {OUTCOME_STAGES[key]}", f"outcome_{key}")
    return dict(job, stage=key)


def get_outcomes() -> dict:
    """{url: {этапы}} — все отмеченные результаты по людям."""
    out = {}
    if not os.path.exists(LOG_FILE):
        return out
    with open(LOG_FILE, "r", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            action = row.get("action") or ""
            url = row.get("recruiter_url", "")
            if action.startswith("outcome_") and url and url != "—":
                out.setdefault(url, set()).add(action[8:])
    return out


def outcome_stats() -> dict:
    """Воронка по письмам: от письма до оффера, по направлениям и типам контакта.

    Строки — (подпись, писем, ответили или дошли дальше, созвон и дальше,
    интервью и дальше, оффер). Человек считается по высшему этапу: интервью
    без отмеченного созвона всё равно прошло созвон. Учитываются только
    люди, которым доставлено письмо.
    """
    letters, replies, outcomes = get_delivered_letters(), get_replies(), get_outcomes()
    answered = {u for u, r in replies.items() if r["kind"] == "reply"}
    # У старых строк журнала направления нет — как в дожиме, по названию вакансии.
    try:
        from config import direction_of
    except ImportError:
        direction_of = lambda title: ""   # noqa: E731
    for r in letters.values():
        if not r["direction"]:
            r["direction"] = direction_of(r.get("job_title", "")) or ""

    def row(label, urls):
        tops = [max((_OUTCOME_RANK.get(s, 0) for s in outcomes.get(u, ())), default=0)
                for u in urls]
        reached = sum(1 for u in urls if u in answered or outcomes.get(u))
        return (label, len(urls), reached, sum(t >= 1 for t in tops),
                sum(t >= 2 for t in tops), sum(t >= 3 for t in tops))

    directions = sorted({r["direction"] or "" for r in letters.values()}, key=lambda d: (d == "", d))
    by_direction = [row(d, [u for u, r in letters.items() if (r["direction"] or "") == d])
                    for d in directions]
    by_type = []
    for key, label in CONTACT_LABELS:
        urls = [u for u, r in letters.items() if (r["contact_type"] or "") == key]
        if urls:
            by_type.append(row(label, urls))
    total = row("", list(letters))
    return {"by_direction": by_direction, "by_type": by_type,
            "rejected": sum(1 for u in letters if "rejected" in outcomes.get(u, ())),
            "total": {"call": total[3], "interview": total[4], "offer": total[5]}}


def get_closed_urls() -> set:
    """Контакты, снятые с очереди вручную.

    Нужно, когда connect отправлен, но писать человеку больше не будем —
    например, после смены направления вакансия перестала подходить. Без
    этого такие контакты висят в очереди вечно: дожим их пропускает по
    фильтру направления, а из очереди они не исчезают.
    """
    if not os.path.exists(LOG_FILE):
        return set()
    urls = set()
    with open(LOG_FILE, "r", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row.get("status", "").startswith("🗄"):
                url = row.get("recruiter_url", "")
                if url and url != "—":
                    urls.add(url)
    return urls
