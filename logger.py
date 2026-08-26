import csv
import os
from datetime import datetime
from config import LOG_FILE

HEADERS = ["date", "time", "company", "job_title", "job_url", "location", "recruiter",
           "recruiter_url", "action", "message_delivered", "message", "status", "reason"]


def init_log():
    """Создаёт лог-файл если не существует."""
    if not os.path.exists(LOG_FILE):
        with open(LOG_FILE, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(HEADERS)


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
    pending = len(get_pending_connect_urls())
    print(f"\n📊 Статистика:")
    print(f"   Сегодня доставлено сообщений: {today_actions}")
    print(f"   Всего доставлено сообщений: {messaged}")
    print(f"   Ожидают принятия connect (сообщение не отправлено): {pending}")
    print(f"   Лог сохранён в: {LOG_FILE}")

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
    best = {}
    with open(LOG_FILE, "r", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            url = row.get("recruiter_url", "")
            if not url or url == "—" or url in messaged or url in closed:
                continue
            status = row.get("status", "")
            if not (status.startswith("🤝") or status.startswith("⏸")):
                continue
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
            }
    return list(best.values())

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
