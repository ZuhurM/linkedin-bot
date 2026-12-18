import re
import time, random, subprocess, json
from pathlib import Path
from urllib.parse import urljoin, unquote
from playwright.sync_api import Page, Frame, TimeoutError as PlaywrightTimeout

from linkedin_search import check_session
from logger import UNCONFIRMED_SEND_MARKER
from snapshots import save_snapshot


def human_delay(min_s=1.0, max_s=3.5):
    time.sleep(random.uniform(min_s, max_s))


def copy_to_clipboard(text: str):
    subprocess.run(['pbcopy'], input=text.encode('utf-8'), check=True)


def _clipboard_read() -> str:
    """Текущий текст буфера — чтобы вернуть его после вставки письма."""
    try:
        return subprocess.run(['pbpaste'], capture_output=True, timeout=3).stdout.decode('utf-8', 'ignore')
    except Exception:
        return ""


def dismiss_popups(page: Page):
    try:
        close = page.wait_for_selector(
            'button[aria-label="Dismiss"], button.artdeco-modal__dismiss, [aria-label="Close"]',
            timeout=2000
        )
        if close and close.is_visible():
            close.click()
            human_delay(0.5, 1.0)
    except Exception:
        pass


def close_all_chats(page: Page):
    """Закрывает все открытые чаты во ВСЕХ фреймах.

    Раньше вызывался только для главного документа (page.evaluate), а оверлей
    чата LinkedIn живёт внутри /preload/ фрейма — поэтому не закрывалось
    вообще ничего. Чат предыдущего человека висел весь прогон, и проверка
    принадлежности чата затем блокировала отправку всем следующим.
    """
    close_js = """
        (function(){
            var closed = 0;
            function click(b){
                if (b && b.offsetParent !== null) { try { b.click(); closed++; } catch(e){} }
            }
            var sels = [
                'button[aria-label="Close your conversation"]',
                'button[aria-label*="Close conversation"]',
                'button[aria-label="Dismiss"]',
                '.msg-overlay-bubble-header__controls button:last-child',
                'button.msg-overlay-bubble-header__control--close',
                '.msg-overlay-list-bubble__close-btn',
            ];
            sels.forEach(function(sel){
                document.querySelectorAll(sel).forEach(click);
            });
            // Классы хэшированные — добираем по смыслу aria-label
            document.querySelectorAll('button').forEach(function(b){
                var l = (b.getAttribute('aria-label') || '').toLowerCase();
                if (!l) return;
                if (l.indexOf('close') >= 0 &&
                    (l.indexOf('conversation') >= 0 || l.indexOf('message') >= 0 ||
                     l.indexOf('chat') >= 0 || l.indexOf('compose') >= 0)) click(b);
            });
            return closed;
        })()
    """
    has_editor_js = ("!!document.querySelector('.msg-form__contenteditable, "
                     "div[contenteditable=\"true\"][role=\"textbox\"]')")

    try:
        for _ in range(4):
            for frame in page.frames:
                try:
                    frame.evaluate(close_js)
                except Exception:
                    continue

            still_open = False
            for frame in page.frames:
                try:
                    if frame.evaluate(has_editor_js):
                        still_open = True
                        break
                except Exception:
                    continue
            if not still_open:
                return

            page.keyboard.press("Escape")
            time.sleep(0.4)
    except Exception:
        pass


# Служебные фреймы LinkedIn: не запрет, а низкий приоритет (см. get_msg_frame).
_LOW_PRIORITY_FRAME_MARKERS = ("/preload/", "_bprMode")


def get_msg_frame(page: Page) -> Frame | None:
    """Фрейм с полем ввода чата.

    /preload/ раньше исключался безусловно — оказалось, LinkedIn рендерит
    через него не только зависшие чужие чаты, но и вообще ЛЮБОЙ чат, включая
    только что открытый легитимный. Из-за жёсткого исключения бот перестал
    находить композер вообще у всех подряд (100% отказов за один прогон,
    включая настоящего 1st-degree контакта). Теперь /preload/ — просто
    низкий приоритет при выборе, а не запрет; правильность чата проверяет
    _chat_belongs_to() уже ПОСЛЕ того, как фрейм найден.
    """
    ordinary, low = [], []
    for frame in page.frames:
        try:
            has_input = frame.evaluate("""
                (function(){
                    var el = document.querySelector(
                        '.msg-form__contenteditable, div[contenteditable="true"][role="textbox"]');
                    return !!el;
                })()
            """)
        except Exception:
            continue
        if not has_input:
            continue
        url = frame.url or ""
        (low if any(m in url for m in _LOW_PRIORITY_FRAME_MARKERS) else ordinary).append(frame)

    for pool in (ordinary, low):
        for f in pool:
            if f is page.main_frame:
                return f
        for f in pool:
            if "/messaging/" in (f.url or ""):
                return f
        if pool:
            return pool[0]
    return None


_COMPOSER_TEXT_JS = """
    () => {
        var area = document.querySelector(
            '.msg-form__contenteditable, div[contenteditable="true"][role="textbox"], '
            + 'div[contenteditable="true"]');
        return area ? (area.textContent || '') : null;
    }
"""


def _squash(s: str) -> str:
    """Текст без пробельных символов — для сверки с полем ввода.

    Поле съедает переводы строк (абзацы в нём — это <p>), так что сравнивать
    с письмом можно только так. По истории 25 из 25 отправленных писем легли
    в поле ровно этим способом: символ в символ, без переводов строк.
    """
    return re.sub(r"\s+", "", s or "")


def _composer_text(frame: Frame) -> str:
    try:
        return frame.evaluate(_COMPOSER_TEXT_JS) or ""
    except Exception:
        return ""


def _clear_composer(frame: Frame, keyboard) -> bool:
    """Очищает поле ввода письма. True — поле пустое.

    Сначала как человек — выделить всё и стереть: так правку видит и сам
    LinkedIn, и черновик сбрасывается. Не вышло — чистим разметку.
    """
    try:
        frame.evaluate("""
            () => {
                var area = document.querySelector(
                    '.msg-form__contenteditable, div[contenteditable="true"]');
                if (area) area.focus();
            }
        """)
        keyboard.press("Meta+a")
        keyboard.press("Backspace")
        time.sleep(0.2)
        if not _squash(_composer_text(frame)):
            return True
        frame.evaluate("""
            () => {
                var area = document.querySelector(
                    '.msg-form__contenteditable, div[contenteditable="true"]');
                if (!area) return;
                area.innerHTML = '';
                area.dispatchEvent(new InputEvent('input', {bubbles: true}));
            }
        """)
    except Exception:
        pass
    return not _squash(_composer_text(frame))


def insert_text_in_frame(frame: Frame, text: str, page: Page = None) -> bool:
    """Вставляет текст через pbcopy + Cmd+V — самый надёжный способ на Mac —
    и ПРОВЕРЯЕТ, что в поле лёг именно он.

    Буфер обмена общий с пользователем. Скопируй он что-то в ту секунду,
    что проходит между pbcopy и Cmd+V (пароль из менеджера паролей, личную
    переписку), — вставилось бы это, а проверялась только длина > 5: чужой
    текст ушёл бы получателю. Теперь поле сверяется с письмом символ в
    символ; не совпало — поле очищается, письмо не уходит.

    Буфер пользователя после вставки возвращаем как был, но только если в
    нём всё ещё наше письмо: успел скопировать своё — не затираем.
    """
    keyboard = (page or frame.page).keyboard
    saved_clipboard = _clipboard_read()
    try:
        # Шаг 1: копируем текст в буфер обмена через pbcopy
        copy_to_clipboard(text)
        time.sleep(0.3)

        # Шаг 2: находим поле ввода и кликаем по нему
        clicked = frame.evaluate("""
            (function(){
                var area = document.querySelector(
                    '.msg-form__contenteditable, ' +
                    'div[contenteditable="true"][role="textbox"], ' +
                    'div[contenteditable="true"]'
                );
                if (!area) return false;
                area.focus();
                area.click();
                // Очищаем поле
                area.innerHTML = '';
                return true;
            })()
        """)

        if not clicked:
            print(f"   ⚠️ Поле ввода не найдено в фрейме")
            return False

        time.sleep(0.3)

        # Шаг 3: вставляем через Cmd+V (Mac)
        keyboard.press("Meta+a")   # выделить всё
        time.sleep(0.1)
        keyboard.press("Meta+v")   # вставить
        time.sleep(0.5)

        if len(_squash(_composer_text(frame))) < 5:
            # Буфер пустой или не текстовый — вставляем напрямую, без него.
            # Сначала чистим: остатки вставки встали бы перед письмом.
            _clear_composer(frame, keyboard)
            frame.evaluate("""
                (text) => {
                    var area = document.querySelector(
                        '.msg-form__contenteditable, div[contenteditable="true"]');
                    if (area) { area.focus(); document.execCommand('insertText', false, text); }
                }
            """, text)
            time.sleep(0.3)

        actual = _composer_text(frame)
        if _squash(actual) != _squash(text):
            # Что именно легло в поле, не печатаем: это может быть пароль.
            print(f"   🛑 В поле не тот текст ({len(_squash(actual))} знаков вместо "
                  f"{len(_squash(text))}) — очищаю поле, письмо не отправляю")
            if not _clear_composer(frame, keyboard):
                print("   ⚠️ Поле очистить не удалось")
            return False

        print(f"   📋 Текст в поле совпал с письмом: {len(actual.strip())} симв.")
        return True

    except Exception as e:
        print(f"   ⚠️ insert_text ошибка: {e}")
        return False
    finally:
        # Пустой или нетекстовый буфер (картинка) не трогаем — pbpaste для
        # него отдаёт пустую строку, и запись стёрла бы содержимое.
        try:
            if saved_clipboard and _squash(_clipboard_read()) == _squash(text):
                copy_to_clipboard(saved_clipboard)
        except Exception:
            pass



def send_in_frame(frame: Frame) -> bool:
    """Нажимает кнопку Send внутри фрейма."""
    result = frame.evaluate("""
        (function(){
            var btns = document.querySelectorAll('button');
            for (var i = 0; i < btns.length; i++) {
                var l = (btns[i].getAttribute('aria-label') || '').trim();
                var t = (btns[i].innerText || '').trim();
                var c = btns[i].className || '';
                if (l === 'Send' || t === 'Send' ||
                    c.indexOf('send-button') >= 0 || c.indexOf('msg-form__send') >= 0) {
                    btns[i].click();
                    return true;
                }
            }
            return false;
        })()
    """)
    return bool(result)


_ATTACHMENT_COUNT_JS = """
    (key) => {
        var body = ((document.body ? document.body.innerText : '') || '').toLowerCase();
        var n = 0, i = -1;
        if (key) {
            while ((i = body.indexOf(key, i + 1)) >= 0) n++;
        }
        document.querySelectorAll('button').forEach(function(b){
            var l = (b.getAttribute('aria-label') || '').toLowerCase();
            if (/remove|delete/.test(l) && /attach|file|\\.pdf/.test(l)) n++;
        });
        return n;
    }
"""


def _attachment_count(frame: Frame, cv_path: str) -> int:
    """Сколько следов вложения видно в композере: имя файла и кнопки «убрать»."""
    key = Path(cv_path).stem[:14].lower()
    try:
        return int(frame.evaluate(_ATTACHMENT_COUNT_JS, key) or 0)
    except Exception:
        return 0


def _remove_attachments(frame: Frame):
    """Снимает вложения из композера — иначе черновик утащит их в следующий раз."""
    try:
        frame.evaluate("""
            () => {
                document.querySelectorAll('button').forEach(function(b){
                    var l = (b.getAttribute('aria-label') || '').toLowerCase();
                    if (/remove|delete/.test(l) && /attach|file|\\.pdf/.test(l)) {
                        try { b.click(); } catch (e) {}
                    }
                });
            }
        """)
    except Exception:
        pass


def attach_cv_in_frame(page: Page, frame: Frame, cv_path: str) -> bool:
    """Прикрепляет CV и ПОДТВЕРЖДАЕТ, что вложение появилось в композере.

    set_input_files сам по себе ничего не доказывает: файл может не пройти
    (размер, тип, гонка с отрисовкой), а текст письма при этом обещает
    резюме. Раньше результат вообще не проверялся — «I'm attaching my
    resume» могло уйти без вложения. Считаем следы вложения ДО и ПОСЛЕ:
    в треде с историей имя файла может встречаться и в старых сообщениях.
    """
    try:
        abs_path = str(Path(cv_path).resolve())
        if not Path(abs_path).exists():
            print(f"   ⚠️  CV не найден: {abs_path}")
            return False
        file_input = frame.query_selector('input[type="file"]')
        if not file_input:
            file_input = page.query_selector('input[type="file"]')
        if not file_input:
            print("   ⚠️  input[type=file] не найден")
            return False

        before = _attachment_count(frame, cv_path)
        file_input.set_input_files(abs_path)
        for _ in range(8):
            human_delay(1.0, 1.5)
            if _attachment_count(frame, cv_path) > before:
                print("   📎 CV прикреплён")
                return True
        print("   ⚠️  Файл передан, но вложение в композере не появилось")
        return False
    except Exception as e:
        print(f"   ⚠️  Ошибка CV: {e}")
        return False


def get_btn_type(page: Page) -> str:
    """Определяет тип кнопки на профиле (message/connect/pending/unknown)."""
    # Сначала закрываем Premium попап если он есть
    try:
        dismiss = page.evaluate("""
            (function(){
                var selectors = [
                    'button[aria-label="Dismiss"]',
                    'button.artdeco-modal__dismiss',
                    'button[aria-label="Close"]',
                ];
                for (var i = 0; i < selectors.length; i++) {
                    var btn = document.querySelector(selectors[i]);
                    if (btn && btn.offsetParent !== null) { btn.click(); return true; }
                }
                return false;
            })()
        """)
        if dismiss:
            human_delay(0.5, 1.0)
    except Exception:
        pass

    # Кнопки соседей из сайдбара выглядят так же, как кнопки владельца:
    # "Message <Имя>", "Invite <Имя> to connect", "Pending, ... sent to
    # <Имя>". Отличие одно — имя в aria-label. Поэтому статус читаем только
    # с кнопок, где стоит имя владельца профиля, а Message — только с его
    # собственной ссылки (у неё aria-label пустой, у соседей — с именем).
    # Без этого висящее приглашение соседу (Nora Salem в сайдбаре) делало
    # ЧУЖОЙ профиль "уже приглашённым", а сайдбарный "Message John" —
    # "доступным для письма".
    owner = _profile_owner_name(page)
    owner_key = " ".join(_norm_name(owner).split()[:2])
    return page.evaluate("""
        (function(ownerKey) {
            var scope = document.querySelector('main') || document.body;
            var els = scope.querySelectorAll('button, a');
            var items = [];
            for (var i = 0; i < els.length; i++) {
                items.push({
                    label: (els[i].getAttribute('aria-label') || '').trim(),
                    text: (els[i].innerText || '').trim(),
                    href: els[i].getAttribute('href') || ''
                });
            }
            function mine(label) {
                return !!ownerKey && label.toLowerCase().indexOf(ownerKey) >= 0;
            }
            // Порядок = приоритет статуса, не порядок в DOM: иначе Message,
            // стоящая в разметке выше, перебивает Pending, и мы заново шлём
            // connect тому, у кого запрос уже висит.
            for (var i = 0; i < items.length; i++) {
                // "Pending, click to withdraw invitation sent to <Имя>" —
                // точное сравнение с 'Pending' не срабатывало никогда.
                if (items[i].label.indexOf('Pending') === 0 && mine(items[i].label)) return 'pending';
            }
            for (var i = 0; i < items.length; i++) {
                var it = items[i];
                if (!it.label && it.text === 'Message' &&
                    (it.href.indexOf('/messaging/compose/') >= 0 || !it.href)) return 'message';
            }
            for (var i = 0; i < items.length; i++) {
                var it = items[i];
                if ((!it.label && it.text === 'Connect') ||
                    (it.label.indexOf('Invite') === 0 && mine(it.label))) return 'connect';
            }
            return 'unknown';
        })
    """, owner_key)


def _norm_name(name: str) -> str:
    """Имя в сравнимый вид: без пунктуации, регистра и лишних пробелов."""
    return " ".join(re.sub(r"[^\w\s-]", " ", (name or "").lower()).split())


_FIND_CONVERSATION_BOX_JS = """
    (function(){
        // Список переписок — единственный скроллящийся контейнер, набитый
        // строками с датой ("Aug 30", "3:22 PM"). Ссылок на тред в разметке
        // нет ни одной, поэтому опознаём строки именно по дате.
        //
        // У переписок прошлых лет дата с годом ("Jan 20, 2024"). До 15.11
        // такие строки диалогами не считались: 71 человек из 563 не попадал
        // в список «с кем уже есть переписка», и бот мог написать знакомому
        // как незнакомому.
        //
        // Раньше здесь стояло document.querySelector('li') — ПЕРВЫЙ li на
        // странице. На мессенджере это "Home" из глобальной навигации, а не
        // диалог, поэтому наверх шли от него и скроллили чужой контейнер.
        // Список не двигался вообще: бот видел только тех, кто помещался на
        // экран, а всем, кто ниже, писал повторно.
        var known = document.querySelector(
            'ul.msg-conversations-container__conversations-list');
        if (known) return known;

        function isRow(li){
            return (li.innerText || '').split('\\n').some(function(l){
                l = l.trim();
                return /^\\d?\\d:\\d\\d\\s*(AM|PM)?$/i.test(l)
                    || /^(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\\s+\\d+(,\\s*\\d{4})?$/.test(l)
                    || /ago$/.test(l);
            });
        }
        var counts = new Map();
        document.querySelectorAll('li').forEach(function(li){
            if (!isRow(li)) return;
            var el = li.parentElement;
            while (el && el !== document.body) {
                if (el.scrollHeight > el.clientHeight + 40) {
                    counts.set(el, (counts.get(el) || 0) + 1);
                    return;
                }
                el = el.parentElement;
            }
        });
        var box = null, best = 0;
        counts.forEach(function(n, el){ if (n > best) { best = n; box = el; } });
        return box;
    })()
"""

# Читаем строки ТОЛЬКО внутри найденного контейнера. Раньше сканировались все
# li страницы, а туда попадает и открытый справа тред (msg-s-message-list) —
# оттуда в список "с кем есть переписка" лезли куски чужих сообщений.
_READ_ROWS_JS = """
    (box) => {
        var out = [];
        box.querySelectorAll('li').forEach(function(li){
            var lines = (li.innerText || '').trim().split('\\n')
                          .map(function(s){ return s.trim(); })
                          .filter(Boolean);
            if (!lines.length) return;
            var hasTime = lines.some(function(l){
                return /^\\d?\\d:\\d\\d\\s*(AM|PM)?$/i.test(l)
                    || /^(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\\s+\\d+(,\\s*\\d{4})?$/.test(l)
                    || /ago$/.test(l);
            });
            if (!hasTime) return;
            var name = "";
            for (var i = 0; i < lines.length; i++) {
                var l = lines[i];
                if (/^\\d?\\d:\\d\\d/.test(l) || /^Status is/.test(l)) continue;
                if (l.length > 1 && l.length < 60) { name = l; break; }
            }
            if (!name) return;
            var img = li.querySelector('img[alt]');
            out.push({name: name, alt: img ? img.getAttribute('alt') : "",
                      lines: lines.slice(0, 12)});
        });
        return out;
    }
"""


_ROW_TIME_RE = re.compile(
    r"^(\d?\d:\d\d\s*(AM|PM)?"
    r"|(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d+(,\s*\d{4})?"
    r"|.*\bago)$", re.I)


def _row_preview(lines: list) -> str:
    """Последнее сообщение диалога из строки списка переписок.

    Строка списка (15.11, 563 из 563):
        [Status is reachable]            — не у всех
        Имя
        Nov 13                           — дата, дважды
        Nov 13
        You sent an attachment           — последнее сообщение
        [. Active conversation]          — у открытого диалога
        . Press return to go to conversation details
        Open the options list in your conversation with …
    """
    body = []
    for line in lines:
        line = (line or "").strip()
        if line.startswith(". ") or line.startswith("Open the options list"):
            break
        if not line or line.startswith("Status is") or _ROW_TIME_RE.match(line):
            continue
        body.append(line)
    return " ".join(body[1:])            # первая строка — имя


def reply_kind(preview: str, letter: str = "") -> str:
    """Что последнее сообщение диалога говорит об ответе на письмо бота.

    "theirs" — последнее слово за собеседником: он ответил и ждёт ответа;
    "talk"   — последнее сообщение твоё, но это не письмо бота: после письма
               ты писал сам, то есть разговор уже шёл. Сам ответ при этом не
               виден — список показывает только последнее сообщение;
    ""       — тишина или неясно.

    Письмо бота уходит вместе с резюме и в списке выглядит как «You sent an
    attachment». Письма без вложения (август) показываются своим текстом —
    поэтому «You: …» сверяем с началом письма из журнала.
    """
    p = " ".join((preview or "").split())
    if not p or "this message has been deleted" in p.lower():
        return ""                       # чьё удалённое сообщение — не видно
    if p.startswith("You sent"):
        return ""
    if p.startswith("You:"):
        mine = _squash(p[4:]).rstrip("….")
        if not mine:
            return ""
        # Короткое («Hi», «Thanks») с началом письма не сверяем: с «Hi»
        # начинается любое письмо, а написано это руками.
        if letter and len(mine) >= 20 and _squash(letter).startswith(mine[:60]):
            return ""
        return "talk"
    return "theirs"


class KnownConversations:
    """С кем уже есть переписка + признак того, что список реально собран.

    Признак `ok` важнее самих имён: раньше при сбое возвращался пустой set,
    а already_in_conversations на пустом списке отвечала "не писали" — то
    есть защита от повторного письма молча выключалась ровно тогда, когда
    была нужнее всего. Теперь при ok=False прогон останавливается.
    """

    def __init__(self, names=None, ok=False, previews=None):
        self.names = names or set()
        self.ok = ok
        # имя → последнее сообщение диалога, как его показывает список:
        # по нему видно, ответил ли человек (см. reply_kind)
        self.previews = previews or {}

    def __len__(self):
        return len(self.names)


def fetch_conversation_names(page: Page, max_scrolls: int = 150) -> KnownConversations:
    """Имена всех, с кем уже есть переписка — со страницы мессенджера.

    Зачем отдельно от лога: лог можно потерять (у нас так и вышло — после
    пересоздания log.csv человек получил второе письмо). А проверять историю
    через кнопку Message на профиле нельзя: она открывает ПУСТОЕ окно
    написания, в котором истории нет вообще (проверено: тред содержит ~200
    символов служебного текста), поэтому любая проверка там врёт.

    Список виртуализирован: без прокрутки в DOM лежит лишь первый экран, и
    старые переписки не видны. Поэтому крутим до конца, а не фиксированное
    число раз — иначе люди из нижней части списка получают второе письмо.
    """
    names, previews = set(), {}
    try:
        page.goto("https://www.linkedin.com/messaging/",
                  wait_until="domcontentloaded", timeout=30000)
        human_delay(4, 6)

        # Ждём отрисовки, а не пробуем один раз: список приходит асинхронно,
        # и одной попытки хватало не всегда — прогон падал на пустом списке
        # с 'контейнер не найден', хотя часом раньше собирал 444 диалога.
        box = None
        for attempt in range(8):
            handle = page.evaluate_handle(_FIND_CONVERSATION_BOX_JS)
            if handle.as_element():
                box = handle
                break
            if attempt == 3:
                # Иногда мессенджер открывается пустым — перезагружаем.
                page.reload(wait_until="domcontentloaded", timeout=30000)
            human_delay(2.5, 3.5)

        if box is None:
            print("   ⚠️ Не нашёл контейнер списка диалогов")
            return KnownConversations(ok=False)

        stale_rounds = 0
        seen_before = -1
        for _ in range(max_scrolls):
            for row in box.evaluate(_READ_ROWS_JS) or []:
                preview = _row_preview(row.get("lines") or [])
                for value in (row.get("name"), row.get("alt")):
                    n = _norm_name(value)
                    if len(n) > 2 and "status is" not in n:
                        names.add(n)
                        previews[n] = preview

            # Прирост считаем МЕЖДУ кругами. Сравнивать длину до и после
            # скролла в одном круге бессмысленно: между этими двумя точками
            # ничего не читается, условие всегда истинно, и цикл обрывался
            # у первого низа — трое самых старых собеседников не попадали
            # в список и рисковали получить второе письмо.
            grew = len(names) > seen_before
            seen_before = len(names)

            # Шаг 1.2 экрана при потолке в 150 кругов. Было 0.85 при 40:
            # запаса хватало ровно впритык на ~290 диалогов, и стоило
            # подгрузке подтормозить — обрывались на 229 из 287. Шаг больше
            # экрана не берём: если LinkedIn выкидывает уехавшие строки из
            # DOM, крупный прыжок пронесёт мимо непрочитанных.
            at_bottom = box.evaluate("""
                (el) => {
                    el.scrollTop = el.scrollTop + el.clientHeight * 1.2;
                    return el.scrollTop + el.clientHeight >= el.scrollHeight - 40;
                }
            """)
            # У низа списка ждём дольше: там подгружается следующая порция.
            human_delay(2.5, 3.5) if at_bottom else human_delay(1.0, 1.8)

            if at_bottom and not grew:
                stale_rounds += 1
                if stale_rounds >= 3:
                    break
            else:
                stale_rounds = 0
    except Exception as e:
        print(f"   ⚠️ Не удалось получить список переписок: {str(e)[:90]}")
        return KnownConversations(ok=False)

    if not names:
        # Пустой мессенджер возможен, но у нас в логе есть отправленные
        # письма — значит скорее сломался разбор, чем правда нет переписок.
        print("   ⚠️ Список диалогов пуст — не доверяю результату")
        return KnownConversations(ok=False)

    return KnownConversations(names=names, ok=True, previews=previews)


SENT_INVITATIONS_URL = "https://www.linkedin.com/mynetwork/invitation-manager/sent/"

# Карточки отправленных приглашений: у каждой своя кнопка Withdraw и
# ссылка на профиль. Ссылки берём только из карточек — в <main> бывает и
# реклама. Плюс счётчик «People (N)» — по нему видно, собран ли список.
_SENT_STATE_JS = r"""
() => {
    const main = document.querySelector('main') || document.body;
    // Счётчик — отдельной строкой: «People (55)», с 05.11 — «People 72».
    // Только целая строка: в заголовках профилей бывает «people-first …».
    const m = (main.innerText || '').match(/(?:^|\n)\s*People\s*\(?(\d+)\)?\s*(?:\n|$)/i);
    const slugs = new Set();
    const spots = [];
    main.querySelectorAll('button, a').forEach(b => {
        if (!/^withdraw$/i.test((b.innerText || '').trim())) return;
        let card = b, depth = 0;
        while (card && depth < 6 && !card.querySelector('a[href*="/in/"]')) {
            card = card.parentElement; depth++;
        }
        const a = card && card.querySelector('a[href*="/in/"]');
        const s = a && ((a.getAttribute('href') || '').match(/\/in\/([^/?#]+)/) || [])[1];
        if (s) slugs.add(decodeURIComponent(s).toLowerCase());
        const r = b.getBoundingClientRect();
        spots.push([Math.max(r.x - 300, 10), r.y + r.height / 2]);
    });
    // Куда навести колесо: на карточку ближе к середине экрана — и только
    // если под этой точкой сам список. Первая после прокрутки уезжает за
    // верх экрана, а верхняя видимая прячется под закреплённой панелью
    // LinkedIn: колесо над ними крутило мимо списка (07.10 сбор вставал на
    // 20 из 55).
    const mid = window.innerHeight / 2;
    spots.sort((p, q) => Math.abs(p[1] - mid) - Math.abs(q[1] - mid));
    const point = spots.find(([x, y]) => {
        if (y < 0 || y > window.innerHeight) return false;
        const el = document.elementFromPoint(x, y);
        return !!el && main.contains(el);
    }) || null;
    return {total: m ? +m[1] : null, slugs: [...slugs], point: point};
}
"""


class PendingInvites:
    """Кому наше приглашение ещё висит — со страницы отправленных приглашений.

    Присутствию в списке можно верить всегда: принятое или отозванное
    приглашение оттуда исчезает. Отсутствию — только при ok: карточек
    собрано столько же, сколько в счётчике «People (N)».
    """

    def __init__(self, slugs=None, total=None, ok=False):
        self.slugs = slugs or set()
        self.total = total
        self.ok = ok

    def __contains__(self, profile_url: str) -> bool:
        return unquote(_profile_slug(profile_url)) in self.slugs

    def __len__(self):
        return len(self.slugs)


def _collect_pending(page: Page, max_rounds: int = 30) -> PendingInvites:
    """Собирает карточки с уже открытой страницы, докручивая список.

    Страница отдаёт по 10 карточек и догружает следующие при прокрутке
    внутри <main> (07.10: 10 → 20 → … → 55 за пять прокруток).
    """
    slugs, total, stale = set(), None, 0
    for _ in range(max_rounds):
        state = page.evaluate(_SENT_STATE_JS)
        if state["total"] is not None:
            total = state["total"]
        before = len(slugs)
        slugs |= set(state["slugs"])
        if total is not None and len(slugs) >= total:
            break
        stale = stale + 1 if len(slugs) == before else 0
        if stale >= 3 or not state["point"]:
            break
        page.mouse.move(*state["point"])
        page.mouse.wheel(0, 2500)
        human_delay(1.8, 2.6)
    return PendingInvites(slugs, total, ok=total is not None and len(slugs) >= total)


def fetch_pending_invitations(page: Page) -> PendingInvites:
    """Отправленные приглашения, которые ещё висят, — одной страницей.

    Раньше дожим узнавал, принято ли приглашение, заходом на профиль
    каждого из очереди: 44–51 профиль за прогон, по 6–8 секунд и по
    просмотру профиля на каждого. Теперь профиль открываем только у тех,
    кого среди отправленных нет. Идея пользователя от 07.10.
    """
    try:
        page.goto(SENT_INVITATIONS_URL, wait_until="domcontentloaded", timeout=30000)
        human_delay(4, 6)
        check_session(page)
        return _collect_pending(page)
    except Exception as e:
        print(f"   ⚠️ Список отправленных приглашений не открылся: {str(e)[:90]}")
        return PendingInvites()


def already_in_conversations(name: str, known: KnownConversations) -> bool:
    """Есть ли уже переписка с этим человеком (по имени из списка диалогов)."""
    if not isinstance(known, KnownConversations):   # старый вызов с set
        known = KnownConversations(names=set(known or ()), ok=bool(known))
    if not known.ok:
        # Список не собран — считаем, что переписка есть. Пропустить письмо
        # не страшно, отправить второе — страшно.
        return True
    n = _norm_name(name)
    if not n:
        return True
    if n in known.names:
        return True
    # имя из поиска может быть длиннее/короче (титулы, сертификаты)
    return any(_names_overlap(n, k) for k in known.names)


def _names_overlap(a: str, b: str) -> bool:
    """Одно имя (нормализованное) входит в другое целыми словами подряд.

    Раньше сравнивали подстрокой: «ali khan» находилось внутри «wali khan»,
    а диалог с «james» гасил любого James — такие контакты молча выпадали
    из работы. Теперь:
      • слова сравниваются целиком; инициал совпадает с началом слова
        («ravi r» и «ravi raman» — поиск прячет фамилию до буквы);
      • короче двух слов — только длинное (от 6 букв) имя, стоящее первым:
        у людей с одним именем поиск дописывает «(She/Her)» или «CBAP».
    Лишнее совпадение лишь пропускает письмо, недостающее — шлёт второе,
    поэтому правила не строже, чем нужно против этих двух ошибок.
    """
    wa, wb = a.split(), b.split()
    short, long_ = (wa, wb) if len(wa) <= len(wb) else (wb, wa)
    if not short:
        return False
    if len(short) == 1:
        return len(short[0]) >= 6 and long_[0] == short[0]

    def same(x: str, y: str) -> bool:
        return x == y or (len(x) == 1 and y.startswith(x)) or (len(y) == 1 and x.startswith(y))

    for i in range(len(long_) - len(short) + 1):
        if all(same(s, long_[i + j]) for j, s in enumerate(short)):
            return True
    return False


def conversation_preview(name: str, known: KnownConversations):
    """Последнее сообщение в переписке с человеком; None — переписки не нашли.

    Сверка строже, чем в already_in_conversations. Там лишнее совпадение
    всего лишь пропускает письмо, а здесь чужой ответ приписался бы другому:
    только имя целиком или его начало из двух и более слов («Leela Menon»
    и «Leela Menon PMP»), и только если такое совпадение одно. Поиск
    людей прячет фамилию до инициала («Ravi R.»), а переписка показывает её
    целиком («Ravi Raman») — инициал сверяем с началом слова.
    """
    n = _norm_name(name)
    if not n:
        return None
    if n in known.previews:
        return known.previews[n]
    words = n.split()
    if len(words) < 2:
        return None

    def same(k: str) -> bool:
        other = k.split()
        if len(other) < 2:
            return False
        if k.startswith(n + " ") or n.startswith(k + " "):
            return True
        return (len(words[-1]) == 1 and len(other) >= len(words)
                and other[:len(words) - 1] == words[:-1]
                and other[len(words) - 1].startswith(words[-1]))

    # Один диалог лежит под двумя ключами (имя и подпись к фото), поэтому
    # считаем не ключи, а разные последние сообщения: разошлись — не гадаем.
    found = {known.previews[k] for k in known.previews if same(k)}
    return found.pop() if len(found) == 1 else None


def _profile_name(page: Page) -> str:
    """Имя человека со страницы его профиля.

    В новом UI на странице профиля нет <h1> — имя надёжнее всего берётся
    из <title> вида "Rohan Mehta | LinkedIn".
    """
    try:
        return page.evaluate(r"""
            (function(){
                var main = document.querySelector('main') || document.body;
                var h1 = main.querySelector('h1');
                if (h1 && (h1.innerText || '').trim()) return h1.innerText.trim();
                var t = (document.title || '').trim();
                t = t.split('|')[0].trim();
                t = t.replace(/^\(\d+\)\s*/, '');          // "(3) Имя"
                t = t.replace(/\s*[-–—]\s*LinkedIn$/i, '');
                return t;
            })()
        """) or ""
    except Exception:
        return ""


def _slug_of(url: str) -> str:
    m = re.search(r"/in/([^/?#]+)", url or "")
    return (m.group(1) if m else "").lower()


def _wait_composer(page: Page, wait_s: float = 10.0) -> bool:
    """Появилось ли поле ввода письма (в любом фрейме) за wait_s секунд.

    Нет поля — LinkedIn не даёт писать этому человеку (не контакт, нет
    Premium). Раньше это пытались распознать по тексту "Premium"/"InMail",
    но на странице переписки там только панель фильтров мессенджера
    ("Jobs Unread Connections InMail Starred"): широкая проверка
    срабатывала почти всегда, суженная — никогда, и бот ~35 с ждал фрейм,
    которого не будет. Наличие самого поля ввода надёжнее любого текста.
    """
    deadline = time.time() + wait_s
    while True:
        if get_msg_frame(page):
            return True
        if time.time() > deadline:
            return False
        time.sleep(0.8)


def _own_message_link(page: Page) -> tuple:
    """(ссылка на переписку с владельцем профиля, его URN).

    Кнопка Message — это <a href="/messaging/compose/?...&recipient=URN">.
    Ссылка САМОГО профиля отличается пустым aria-label: у кнопок из блоков
    «похожие люди» стоит aria-label="Message <Имя>". Раньше бот кликал по
    кнопке и надеялся, что LinkedIn откроет нужный чат, но если уже был
    открыт чужой тред, он там и оставался — письма не уходили никому.
    Переход по прямой ссылке снимает эту неопределённость, а URN из неё
    даёт точную проверку адресата.
    """
    try:
        href = page.evaluate("""
            (function(){
                var scope = document.querySelector('main') || document.body;
                var links = scope.querySelectorAll('a[href*="/messaging/compose/"]');
                for (var i = 0; i < links.length; i++) {
                    var aria = (links[i].getAttribute('aria-label') || '').trim();
                    var txt = (links[i].innerText || '').trim();
                    // у ссылки владельца профиля aria-label пустой
                    if (!aria && txt === 'Message') return links[i].getAttribute('href');
                }
                return null;
            })()
        """)
    except Exception:
        href = None
    if not href:
        return None, ""
    if href.startswith("/"):
        href = "https://www.linkedin.com" + href
    m = re.search(r"[?&]recipient=([^&]+)", href)
    return href, (m.group(1) if m else "")


def _chat_recipient(frame: Frame) -> dict:
    """Кому принадлежит открытый чат: ссылки на профиль и текст шапки."""
    try:
        return frame.evaluate("""
            (function(){
                var area = document.querySelector(
                    '.msg-form__contenteditable, div[contenteditable="true"][role="textbox"], '
                    + 'div[contenteditable="true"]');
                if (!area) return null;
                // поднимаемся до контейнера чата, где есть ссылка на профиль
                var el = area, box = null, depth = 0;
                while (el && depth < 15) {
                    if (el.querySelector && el.querySelector('a[href*="/in/"]')) { box = el; break; }
                    el = el.parentElement; depth++;
                }
                if (!box) box = area.parentElement;
                var links = [];
                if (box && box.querySelectorAll) {
                    box.querySelectorAll('a[href*="/in/"]').forEach(function(a){
                        links.push(a.getAttribute('href') || '');
                    });
                }
                return {links: links, text: (box ? (box.innerText || '') : '').slice(0, 400)};
            })()
        """) or {}
    except Exception:
        return {}


_COMPOSER_AUDIT_JS = """
    (function(){ /*composer-audit*/
        var n = document.querySelectorAll(
            '.msg-form__contenteditable, div[contenteditable="true"][role="textbox"]').length;
        // То же поле, в которое потом вставляется текст (insert_text_in_frame).
        var area = document.querySelector(
            '.msg-form__contenteditable, div[contenteditable="true"][role="textbox"], '
            + 'div[contenteditable="true"]');
        if (!area) return {n: n, target: false, overlay: false};
        var overlay = !!(area.closest && area.closest(
            '#msg-overlay, .msg-overlay-container, .msg-overlay-conversation-bubble, '
            + '[class*="msg-overlay"]'));
        return {n: n, target: true, overlay: overlay};
    })()
"""


def _composer_audit(frame: Frame, page: Page = None) -> tuple:
    """(одно ли поле ввода и не из оверлея ли оно, пояснение).

    URN в адресе страницы говорит, какой тред открыт, но не то, в какое поле
    ляжет текст: вставка и Send берут ПЕРВОЕ поле в документе. Если рядом
    висит незакрытый чат из оверлея, первым может оказаться его поле, и
    письмо с резюме уйдёт его владельцу. Поэтому пишем, только когда поле
    ввода на странице одно (во всех фреймах) и оно не в оверлее.
    """
    frames = list(getattr(page, "frames", None) or []) if page else []
    if frame not in frames:
        frames.append(frame)
    total = 0
    target = None
    for fr in frames:
        try:
            info = fr.evaluate(_COMPOSER_AUDIT_JS) or {}
        except Exception:
            if fr is frame:
                return False, "не удалось проверить поле ввода"
            continue
        if not isinstance(info, dict) or "n" not in info:
            if fr is frame:
                return False, "не удалось проверить поле ввода"
            continue
        total += int(info.get("n") or 0)
        if fr is frame:
            target = info
    if not target or not target.get("target"):
        return False, "поле ввода не найдено"
    if target.get("overlay"):
        return False, "поле ввода принадлежит чату из оверлея, а не треду адресата"
    if total != 1:
        return False, f"на странице {total} полей ввода — какое чьё, не ясно"
    return True, ""


def _chat_belongs_to(frame: Frame, target_url: str, target_name: str,
                     page: Page = None, target_urns: set = None) -> tuple:
    """(совпадает ли чат с адресатом, пояснение).

    Критично: LinkedIn держит открытые чаты в оверлее внизу справа. Если
    предыдущий чат не закрылся, поле ввода нового «сообщения» может на самом
    деле принадлежать ЧУЖОЙ переписке — и письмо уйдёт не тому человеку.
    Такое уже происходило, поэтому отправляем только при подтверждении:
    чат должен быть адресата (_chat_identity), а поле, куда ляжет текст, —
    единственным и не из оверлея (_composer_audit).
    """
    ok, why = _chat_identity(frame, target_url, target_name, page, target_urns)
    if not ok:
        return ok, why
    fine, problem = _composer_audit(frame, page)
    if not fine:
        return False, problem
    return ok, why


def _chat_identity(frame: Frame, target_url: str, target_name: str,
                   page: Page = None, target_urns: set = None) -> tuple:
    """(чей тред открыт — адресата ли, пояснение); поле ввода не проверяет."""
    # Клик по Message уводит на ОТДЕЛЬНУЮ страницу треда, а не открывает
    # оверлей. Там слева список всех переписок, и поиск ссылки на профиль
    # рядом с полем ввода цепляет чужой диалог из этого списка — из-за чего
    # проверка ошибочно блокировала отправку всем подряд. На странице треда
    # адресат берётся из URN в URL, а не из DOM.
    page_url = ""
    try:
        page_url = (page.url if page else "") or ""
    except Exception:
        page_url = ""

    m = re.search(r"[?&]recipient=([^&]+)", page_url)
    if m:
        recipient = m.group(1)
        if target_urns and recipient in target_urns:
            return True, "адресат подтверждён по URN в ссылке треда"
        if target_urns:
            return False, (f"тред открыт для другого человека ({recipient[:24]}...), "
                           f"ожидался {_slug_of(target_url) or target_name}")

    info = _chat_recipient(frame)
    if not info:
        return False, "не удалось определить, чей чат открыт"

    target_slug = _slug_of(target_url)
    slugs = [_slug_of(h) for h in info.get("links", []) if "/in/" in (h or "")]
    slugs = [s for s in slugs if s]
    if slugs and target_slug and target_slug in slugs:
        return True, "чат подтверждён по ссылке на профиль"

    # Слаг не совпал — это ещё НЕ значит, что чат чужой: LinkedIn нередко
    # рендерит ссылку в URN-форме (/in/ACoAAD...) вместо человекочитаемой
    # (/in/meera-10a2b3c4d). Это один и тот же человек, поэтому прежде чем
    # блокировать отправку, сверяем имя в шапке чата.
    text = (info.get("text") or "").lower()
    parts = [w for w in re.split(r"[^\w\-]+", (target_name or "").lower()) if len(w) > 2]
    if not parts:
        return False, "имя адресата неизвестно — не рискую отправлять"
    # Нужны имя И фамилия, а не любое слово из имени: по одному "ali" или
    # "muhammad" совпадает половина чатов. Одиночное имя — только длинное.
    # Сравниваем целые слова, не подстроки: "rahman" находился внутри
    # "abdulrahman", и Abdulrahman Rahman подтверждался чатом с Abdulrahman Ali.
    words = set(re.findall(r"[\w\-]+", text))
    need = parts[:2]
    if all(w in words for w in need) and (len(need) == 2 or len(need[0]) >= 4):
        return True, "чат подтверждён по имени в шапке"
    if slugs:
        return False, (f"открыт чат другого человека ({', '.join(slugs[:2])}), "
                       f"ожидался {target_slug or target_name}")
    return False, f"в шапке чата нет имени адресата ({target_name})"


_SEND_STATE_JS = """
    (snippet) => {
        var area = document.querySelector(
            '.msg-form__contenteditable, div[contenteditable="true"]');
        var squash = function(s){ return (s || '').replace(/\\s+/g, '').toLowerCase(); };
        var seen = false;
        if (snippet) {
            var items = document.querySelectorAll(
                '.msg-s-event-listitem__body, .msg-s-message-list__event, '
                + '.msg-s-message-list');
            for (var i = 0; i < items.length && !seen; i++) {
                if (area && items[i].contains(area)) continue;
                if (squash(items[i].innerText || items[i].textContent).indexOf(snippet) >= 0)
                    seen = true;
            }
        }
        return {present: !!area,
                len: area ? (area.textContent || '').trim().length : 0,
                seen: seen};
    }
"""


def _send_outcome(page: Page, frame: Frame, message: str,
                  tries: int = 4, pause: float = 1.5) -> tuple:
    """Что стало с письмом после Send: ('sent'|'left'|'unknown', знаков в поле).

    Раньше успехом считалось «в поле 0 знаков», а пропавшее поле тоже давало
    ноль: письмо, которое не ушло, записывалось отправленным. Теперь:
      sent    — поле на месте и пустое, или письмо видно в треде;
      left    — текст остался в поле: не ушло, можно повторить;
      unknown — поля нет и письма в треде не видно: исход неизвестен.
    Поле может пропасть ненадолго (LinkedIn переходит со страницы compose на
    тред), поэтому смотрим несколько раз.
    """
    snippet = _squash(message or "")[:60].lower()
    state = {}
    for attempt in range(tries):
        frames = [frame]
        try:
            frames += [f for f in page.frames if f is not frame]
        except Exception:
            pass
        state, seen = {}, False
        for i, fr in enumerate(frames):
            try:
                info = fr.evaluate(_SEND_STATE_JS, snippet) or {}
            except Exception:
                continue
            seen = seen or bool(info.get("seen"))
            if i == 0:
                state = info
        n = int(state.get("len") or 0)
        # Текст в поле — точно не ушло, даже если похожее письмо есть в треде
        # (например, прошлое).
        if state.get("present") and n > 5:
            return "left", n
        if seen or state.get("present"):
            return "sent", n
        if attempt < tries - 1:
            time.sleep(pause)
    return "unknown", 0


def _snap(page: Page, reason: str):
    """Снимок страницы при отказе проверки (см. snapshots.py) — до закрытия чата."""
    path = save_snapshot(page, reason)
    if path:
        print(f"   📸 Страница сохранена для разбора: {path}")


def send_via_message(page: Page, recruiter_url: str, message: str,
                     cv_path: str = None) -> dict:
    """Отправляет сообщение + CV через правильный фрейм.

    cv_path — резюме направления вакансии (см. DIRECTIONS): на вакансию
    Project Manager нужно приложить PM-резюме, а не BA. Без него берётся
    файл по умолчанию из config.
    """
    # Последний рубеж: через эту функцию уходит любое письмо — и дожим, и
    # обращения по вакансиям. Фильтры в main.py отсеивают раньше, но если
    # контакт дошёл сюда в обход них, письмо всё равно не уйдёт.
    if is_blocked(recruiter_url):
        return {"success": False, "reason": "Контакт в do_not_contact.txt — не пишу"}
    try:
        from config import CV_FILE
    except ImportError:
        CV_FILE = None
    cv = cv_path or CV_FILE

    try:
        if recruiter_url not in page.url:
            page.goto(recruiter_url, wait_until="domcontentloaded", timeout=15000)
            human_delay(2, 3)
        dismiss_popups(page)
        close_all_chats(page)
        human_delay(0.5, 1.0)

        target_name = _profile_name(page)

        # Переписку открываем ТОЛЬКО по собственной ссылке владельца профиля
        # (см. _own_message_link), и URN адресата берём из неё же.
        #
        # Запасного клика по кнопке Message больше нет. Он брал первую
        # кнопку с aria-label "Message <Имя>" — а это кнопки соседей из
        # сайдбара, — и сверка адресата тогда шла по ВСЕМ URN, найденным в
        # HTML профиля, включая тех же соседей: чужой чат проходил проверку.
        # Тот же класс ошибки, что 11.09 отправил приглашение Nora Salem
        # вместо Karim Nasser. Нет своей ссылки — не пишем.
        compose_url, own_urn = _own_message_link(page)
        if not compose_url:
            _snap(page, "У профиля нет своей ссылки на переписку")
            return {"success": False,
                    "reason": "У профиля нет своей ссылки на переписку — не пишу"}
        if not own_urn:
            _snap(page, "В ссылке на переписку нет URN адресата")
            return {"success": False,
                    "reason": "В ссылке на переписку нет URN адресата — сверить не с чем, не пишу"}
        target_urns = {own_urn}

        def open_thread():
            """None — переписка открыта; dict — причина отказа."""
            try:
                page.goto(compose_url, wait_until="domcontentloaded", timeout=20000)
            except Exception as e:
                return {"success": False,
                        "reason": f"Переход к переписке не удался: {str(e)[:80]}"}
            human_delay(2.5, 3.5)
            dismiss_popups(page)
            # Нет поля ввода — писать нельзя (не контакт); ждать дальше
            # бессмысленно, уходим на приглашение (см. _wait_composer).
            if not _wait_composer(page, wait_s=10):
                # Снимка нет: для 2nd с кнопкой Message это обычный путь к
                # приглашению, а не поломка — такие снимки вытесняли бы ценные.
                return {"success": False,
                        "reason": "На странице переписки нет поля ввода — "
                                  "LinkedIn не даёт писать не-контакту"}
            return None

        failed = open_thread()
        if failed:
            return failed

        # ЗАЩИТА: открытый чат должен принадлежать адресату. Мы сами перешли
        # по ссылке с recipient=URN; если LinkedIn перекинул на чужой тред
        # (бывало с зависшей прошлой перепиской), адрес страницы это покажет.
        # Тред подгружается не сразу, поэтому перечитываем несколько раз, а
        # при неудаче один раз открываем переписку заново — той же ссылкой,
        # без кликов по кнопкам.
        msg_frame, ok, why = None, False, "чат не проверен"
        for round_no in range(2):
            for _ in range(6):
                msg_frame = get_msg_frame(page) or msg_frame
                if msg_frame:
                    ok, why = _chat_belongs_to(msg_frame, recruiter_url, target_name,
                                               page=page, target_urns=target_urns)
                    if ok:
                        break
                human_delay(1.5, 2.2)
            if ok:
                break
            if round_no == 0:
                print(f"   ⏳ {why} — открываю переписку заново...")
                close_all_chats(page)
                failed = open_thread()
                if failed:
                    return failed

        if not msg_frame:
            _snap(page, "Фрейм чата не найден")
            return {"success": False, "reason": "Фрейм чата не найден"}
        if not ok:
            print(f"   🛑 {why} — НЕ отправляю")
            _snap(page, f"Чат не подтверждён ({why})")
            close_all_chats(page)
            return {"success": False,
                    "reason": f"Чат не подтверждён ({why}) — сообщение НЕ отправлено"}
        print(f"   🔒 {why}")

        # Резюме. Текст письма обещает вложение, поэтому без него письмо не
        # уходит — раньше результат прикрепления не проверялся вовсе.
        if not cv:
            close_all_chats(page)
            return {"success": False,
                    "reason": "резюме не задано, а письмо обещает вложение — не отправляю"}
        if not attach_cv_in_frame(page, msg_frame, cv):
            _snap(page, "Резюме не прикрепилось")
            _remove_attachments(msg_frame)
            close_all_chats(page)
            return {"success": False,
                    "reason": "Резюме не прикрепилось, а письмо обещает вложение — не отправляю"}
        human_delay(1.0, 2.0)
        msg_frame = get_msg_frame(page) or msg_frame

        # Вставляем текст
        ok = insert_text_in_frame(msg_frame, message, page)
        if not ok:
            # Черновик с резюме не оставляем: при следующей попытке вложение
            # удвоилось бы, а чат с недописанным текстом висел бы открытым.
            _snap(page, "Текст не вставился в поле")
            _remove_attachments(msg_frame)
            close_all_chats(page)
            return {"success": False,
                    "reason": "Текст не вставился в поле (или вставился не тот) — "
                              "сообщение НЕ отправлено"}

        text_len = msg_frame.evaluate("""
            (function(){
                var area = document.querySelector('.msg-form__contenteditable, div[contenteditable="true"]');
                return area ? (area.textContent || '').trim().length : 0;
            })()
        """)
        print(f"   ✏️  Текст вставлен ({text_len} симв.)")

        human_delay(1.5, 2.0)  # Ждём чтобы Send стала активной

        # Способ 1: ищем Send кнопку + диагностика
        sent = page.evaluate("""
            (function(){
                var btns = document.querySelectorAll('button');
                var allBtns = [];
                for (var i = 0; i < btns.length; i++) {
                    var label = (btns[i].getAttribute('aria-label') || '').trim().toLowerCase();
                    var text = (btns[i].innerText || '').trim().toLowerCase();
                    var cls = (btns[i].className || '');
                    allBtns.push(label + '|' + text + '|' + cls.slice(0,40));
                    if (label === 'send' || text === 'send' ||
                        cls.indexOf('send-button') >= 0 || cls.indexOf('msg-form__send') >= 0) {
                        if (!btns[i].disabled) {
                            btns[i].click();
                            return 'clicked: ' + (label || text || cls.slice(0,30));
                        }
                    }
                }
                return 'not found. All btns: ' + allBtns.slice(0, 20).join(' || ');
            })()
        """)
        print(f"   🔘 Способ 1 (page): {sent}")

        if not sent or sent.startswith('not found'):
            # Способ 2: кнопка Send внутри фрейма
            sent2 = send_in_frame(msg_frame)
            print(f"   🔘 Способ 2 (frame): {sent2}")
            if sent2:
                sent = 'frame'

        if not sent or sent.startswith('not found'):
            # Способ 3: фокус на поле + Enter
            try:
                area = msg_frame.query_selector('.msg-form__contenteditable, div[contenteditable="true"]')
                if area:
                    area.click()
                    human_delay(0.3, 0.5)
                    page.keyboard.press("Enter")
                    sent = 'enter'
                    print(f"   🔘 Способ 3 (Enter): True")
            except Exception as e:
                print(f"   🔘 Способ 3 (Enter): ошибка {e}")

        if not sent or sent.startswith('not found'):
            # Способ 4: Control+Enter (правильное название для Playwright)
            try:
                page.keyboard.press("Control+Enter")
                sent = 'ctrl+enter'
                print(f"   🔘 Способ 4 (Ctrl+Enter): True")
            except Exception as e:
                print(f"   🔘 Способ 4 (Ctrl+Enter): ошибка {e}")

        human_delay(2, 3)

        outcome, after_len = _send_outcome(page, msg_frame, message)
        print(f"   📏 После отправки: {outcome} ({after_len} симв. в поле)")
        if outcome == "left":
            _snap(page, f"Текст остался в поле после Send ({after_len} симв.)")
        elif outcome == "unknown":
            _snap(page, f"{UNCONFIRMED_SEND_MARKER}: поле ввода исчезло")
        close_all_chats(page)
        if outcome == "left":
            return {"success": False,
                    "reason": f"Текст остался ({after_len} симв.) — не отправлено"}
        if outcome == "unknown":
            # Send нажата, но ни поля, ни письма в треде не видно: письмо
            # могло уйти. Успехом не считаем, а повтор дал бы второе письмо с
            # резюме — поэтому особая причина, которую logger считает «уже
            # написано» и в работу больше не берёт (см. UNCONFIRMED_SEND_MARKER).
            return {"success": False, "action": "message", "uncertain": True,
                    "reason": f"{UNCONFIRMED_SEND_MARKER}: поле ввода исчезло, письма "
                              f"в треде не видно — повторять не буду, проверь переписку"}
        return {"success": True, "action": "message", "reason": "Сообщение + CV отправлено"}

    except Exception as e:
        close_all_chats(page)
        return {"success": False, "reason": f"Ошибка: {str(e)[:100]}"}


def _robust_click(page: Page, handle, timeout: int = 6000) -> bool:
    """Кликает по ElementHandle с укороченным таймаутом; если обычный клик
    виснет (залипший поверх элемент, анимация, sticky-хедер перехватывает
    hit-test), падаем на JS-клик в обход проверки актуальности/видимости —
    он либо срабатывает, либо сразу ясно, что элемент реально нерабочий."""
    try:
        handle.click(timeout=timeout)
        return True
    except PlaywrightTimeout:
        try:
            page.evaluate("(el) => el.click()", handle)
            return True
        except Exception:
            return False


def _verify_connect_sent(page: Page, profile_url: str = None) -> bool:
    """Подтверждает, что запрос ДЕЙСТВИТЕЛЬНО ушёл, по факту, а не по клику.

    Клик сам по себе ничего не доказывает: JS-фоллбэк el.click() на React-
    компоненте может не вызвать обработчик, и мы получим ложный успех. Факт —
    это статус профиля: после отправки кнопка становится 'Pending'.
    """
    human_delay(1.5, 2.5)
    try:
        if get_btn_type(page) == "pending":
            return True

        # Не Pending — прежде чем уходить, снимаем то, что LinkedIn показал
        # в ответ. Обычно это тост с настоящей причиной отказа (например,
        # исчерпан лимит неотвеченных приглашений).
        notice = page.evaluate("""
            (function(){
                var out = [];
                var sels = [
                    '.artdeco-toast-item__message', '.artdeco-toast-item',
                    '[role="alert"]', '.artdeco-inline-feedback__message',
                    '.artdeco-modal__content'
                ];
                sels.forEach(function(sel){
                    document.querySelectorAll(sel).forEach(function(el){
                        var t = (el.innerText || '').trim();
                        if (t && t.length < 400) out.push(t);
                    });
                });
                var body = document.body.innerText || '';
                ['maximum number', 'weekly invitation', 'reached the limit',
                 'try again', 'invitation limit', 'too many'].forEach(function(kw){
                    var i = body.toLowerCase().indexOf(kw);
                    if (i >= 0) out.push('...' + body.slice(Math.max(0,i-90), i+160));
                });
                return out.slice(0, 4);
            })()
        """)
        if notice:
            for n in notice:
                print(f"   📣 LinkedIn ответил: {n[:220]}")

        # Статус мог не обновиться в текущем DOM — перезагружаем профиль
        if profile_url:
            page.goto(profile_url, wait_until="domcontentloaded", timeout=20000)
            human_delay(2, 3)
            dismiss_popups(page)
            return get_btn_type(page) == "pending"
    except Exception as e:
        print(f"   ⚠️ Проверка Pending не удалась: {str(e)[:120]}")
    return False


def _profile_slug(profile_url: str) -> str:
    """Идентификатор человека из ссылки на профиль: /in/<slug>/."""
    m = re.search(r"/in/([^/?#]+)", profile_url or "")
    return (m.group(1) if m else "").lower()


DO_NOT_CONTACT_FILE = Path(__file__).with_name("do_not_contact.txt")


def blocked_slugs() -> set:
    """Профили из do_not_contact.txt — им бот не пишет и не шлёт приглашений.

    Файл читается при каждой проверке, так что правка действует сразу, без
    перезапуска. Строка — ссылка на профиль или слаг; # — комментарий.
    """
    slugs = set()
    try:
        for line in DO_NOT_CONTACT_FILE.read_text(encoding="utf-8").splitlines():
            line = line.split("#", 1)[0].strip()
            if line:
                slugs.add(_profile_slug(line) or line.strip("/").lower())
    except FileNotFoundError:
        pass
    return slugs


def is_blocked(profile_url: str) -> bool:
    """Запрещено ли обращаться к этому человеку."""
    slug = _profile_slug(profile_url)
    return bool(slug) and slug in blocked_slugs()


def _invite_url(page: Page, profile_url: str) -> str:
    """Прямая ссылка приглашения ИМЕННО этого человека.

    Кнопка Connect — это <a href="/preload/custom-invite/?vanityName=...">.
    Берём адрес, а не жмём кнопку: клик по ней не срабатывает вообще (ни
    обычный, ни JS, ни настоящей мышью — проверено на четырёх профилях:
    Playwright рапортует успех, LinkedIn не реагирует, окно не появляется).
    Отсюда и брались все отказы "клик прошёл, но Pending не появился".

    Сверяем vanityName со слагом профиля: на странице таких кнопок до
    девяти — своя, дубль из липкой шапки и по одной на каждого из панели
    "Вы можете быть знакомы". Без сверки приглашение уходило бы соседу.
    """
    slug = _profile_slug(profile_url)
    if not slug:
        return ""
    for a in page.query_selector_all('a[href*="custom-invite"]'):
        href = a.get_attribute("href") or ""
        m = re.search(r"vanityName=([^&]+)", href)
        if m and unquote(m.group(1)).lower() == slug:
            return urljoin("https://www.linkedin.com", href)
    return ""


def _profile_owner_name(page: Page) -> str:
    """Имя владельца профиля — первый заголовок в main (<h1> на странице нет)."""
    try:
        return page.evaluate("""
            (function(){
                var main = document.querySelector('main');
                var head = main ? main.querySelector('h1, h2') : null;
                return head ? (head.innerText || '').trim() : '';
            })()
        """) or ""
    except Exception:
        return ""


# Кнопка More в шапке владельца: видимая кнопка "More" в main, ближайшая по
# вертикали к имени. Кнопки шапки стоят в 150–200 px от имени; дальше идут
# посты и сайдбар — их меню нам не нужны.
_OWNER_MORE_JS = """
    () => {
        var main = document.querySelector('main');
        var head = main && main.querySelector('h1, h2');
        if (!head) return null;
        var hy = head.getBoundingClientRect().y;
        var best = null, bestD = 1e9;
        main.querySelectorAll('button, [role="button"]').forEach(function(b){
            var l = (b.getAttribute('aria-label') || '').trim();
            var t = (b.innerText || '').trim();
            if (!(/^more\\b/i.test(l) || /^more$/i.test(t))) return;
            var r = b.getBoundingClientRect();
            if (!r.width || !r.height) return;
            var d = Math.abs(r.y - hy);
            if (d < bestD) { bestD = d; best = b; }
        });
        return bestD <= 450 ? best : null;
    }
"""


def _open_owner_more_menu(page: Page) -> bool:
    """Открывает меню More в шапке владельца профиля. True — меню открыто.

    Само по себе ничего не отправляет: дальше ссылку приглашения всё равно
    ищет и сверяет _invite_url. Даже если откроется чужое меню, ссылка с
    чужим vanityName будет отброшена.
    """
    try:
        btn = page.evaluate_handle(_OWNER_MORE_JS).as_element()
        if not btn:
            return False
        btn.scroll_into_view_if_needed()
        human_delay(0.4, 0.7)
        btn.click(timeout=5000)
        human_delay(1.5, 2.2)
        return True
    except Exception:
        return False


def send_via_connect(page: Page, message: str = None, profile_url: str = None) -> dict:
    """Отправляет запрос в контакты БЕЗ записки.

    Единственный путь — прямая ссылка приглашения владельца профиля (клик
    по кнопке Connect не срабатывает, см. _invite_url): с профиля, а если её
    там нет — из меню More владельца. Если своей ссылки нет и там, не
    приглашаем никого: все остальные кнопки Connect на странице принадлежат
    посторонним из сайдбара.

    Записку не прикладываем осознанно: сообщение отправляется отдельно,
    после того как человек примет запрос (см. follow_up_accepted).
    """
    if is_blocked(profile_url):
        return {"success": False,
                "reason": "Контакт в do_not_contact.txt — приглашение не отправляю"}
    try:
        # На всякий случай закрываем возможные модалки/плашки (Premium и т.п.)
        dismiss_popups(page)
        human_delay(0.5, 1.0)

        # Имя владельца снимаем здесь, на профиле: на странице приглашения
        # его уже нет, а сверять адресата окна перед отправкой не с чем.
        owner = _profile_owner_name(page)
        if not owner:
            # Имени нет — страница не прочиталась (не догрузилась, сменилась
            # вёрстка). Судить по ней о ссылке приглашения нельзя: ответ
            # «ссылки нет нигде» — окончательный отказ, и человек выбыл бы
            # навсегда из-за сбоя загрузки.
            return {"success": False,
                    "reason": "Профиль не прочитался (имя владельца не найдено) — "
                              "connect не отправляю, повторю позже"}

        invite = _invite_url(page, profile_url)
        if not invite and _open_owner_more_menu(page):
            # У профилей с кнопками Follow + Message пункт Connect живёт в
            # меню More: пока меню закрыто, ссылки нет в разметке. 18.09 так
            # остались без приглашения шестеро, пятеро из них 2nd-degree.
            # По пункту Connect НЕ кликаем — берём ссылку и сверяем её
            # vanityName с владельцем, как и без меню.
            #
            # Старый путь через '...' искал кнопки по всей странице
            # (button[aria-label*="More"], span:has-text("Connect")) и
            # хватал Connect соседа из сайдбара — 11.09 так ушло приглашение
            # Nora Salem вместо Karim Nasser. Здесь чужое меню ничего не
            # даст: ссылка с чужим vanityName отбрасывается.
            invite = _invite_url(page, profile_url)
            if not invite:
                page.keyboard.press("Escape")
        if not invite:
            return {"success": False,
                    "reason": "Нет ссылки приглашения ни на профиле, ни в меню More "
                              "— connect не отправляю"}

        print(f"   🔗 Открываю окно приглашения по прямой ссылке")
        page.goto(invite, wait_until="domcontentloaded", timeout=20000)
        human_delay(2, 3)
        check_session(page)
        return _finish_connect(page, profile_url, owner)

    except Exception as e:
        return {"success": False, "reason": f"Connect ошибка: {str(e)[:200]}"}


_READ_DIALOG_JS = """
    (function(){
        var dlg = document.querySelector('[role="dialog"], .artdeco-modal');
        if (!dlg) return null;
        var buttons = [];
        dlg.querySelectorAll('button').forEach(function(b){
            var t = (b.getAttribute('aria-label') || b.innerText || '').trim();
            if (!t) return;
            buttons.push({
                text: t.slice(0, 60),
                disabled: !!b.disabled || b.getAttribute('aria-disabled') === 'true'
            });
        });
        return {
            text: (dlg.innerText || '').trim().slice(0, 500),
            buttons: buttons.slice(0, 8),
            inputs: dlg.querySelectorAll('input, textarea').length
        };
    })()
"""


# Окружение конкретной кнопки, а не «модалки вообще». Поиск по
# [role=dialog]/.artdeco-modal возвращал null даже там, где кнопка отправки
# была найдена и нажата: LinkedIn держит её вне таких контейнеров. От самой
# кнопки промахнуться нельзя.
_READ_AROUND_BTN_JS = """
    (btn) => {
        if (!btn || !btn.isConnected) return {gone: true};
        var box = btn;
        for (var i = 0; i < 6 && box.parentElement; i++) box = box.parentElement;
        var buttons = [];
        box.querySelectorAll('button, a[role="button"]').forEach(function(b){
            var t = (b.getAttribute('aria-label') || b.innerText || '').trim();
            if (!t) return;
            buttons.push({
                text: t.slice(0, 60),
                disabled: !!b.disabled || b.getAttribute('aria-disabled') === 'true'
            });
        });
        var r = btn.getBoundingClientRect();
        return {
            gone: false,
            btnDisabled: !!btn.disabled || btn.getAttribute('aria-disabled') === 'true',
            btnRect: [Math.round(r.x), Math.round(r.y),
                      Math.round(r.width), Math.round(r.height)],
            onTop: document.elementFromPoint(r.x + r.width / 2,
                                             r.y + r.height / 2) === btn
                   || btn.contains(document.elementFromPoint(r.x + r.width / 2,
                                                            r.y + r.height / 2)),
            text: (box.innerText || '').trim().slice(0, 400),
            buttons: buttons.slice(0, 10),
            inputs: box.querySelectorAll('input, textarea').length
        };
    }
"""


def _dialog_state(page: Page, btn=None):
    """Что происходит вокруг кнопки отправки приглашения.

    Снимать ДО get_btn_type: тот первым делом жмёт Dismiss/Close, и к
    моменту разбора причины на странице уже ничего нет — из-за этого
    диагностика сначала печатала пустоту.
    """
    try:
        if btn is not None:
            return btn.evaluate(_READ_AROUND_BTN_JS)
        return page.evaluate(_READ_DIALOG_JS)
    except Exception:
        return None


_INVITE_RECIPIENT_RE = re.compile(r"invitation to\s+(.+?)\s+by adding a note",
                                  re.IGNORECASE)


def _invite_recipient(page: Page, btn=None) -> str:
    """Кому адресовано открытое окно приглашения — по его собственному тексту.

    Окно пишет "Personalize your invitation to <Имя> by adding a note".
    Сначала текст вокруг кнопки отправки, затем вся страница: эта фраза
    встречается только в окне приглашения.
    """
    texts = []
    state = _dialog_state(page, btn) if btn is not None else None
    if state and not state.get("gone"):
        texts.append(state.get("text") or "")
    try:
        texts.append(page.evaluate("document.body ? document.body.innerText : ''") or "")
    except Exception:
        pass
    for t in texts:
        m = _INVITE_RECIPIENT_RE.search(t)
        if m:
            return " ".join(m.group(1).split())
    return ""


def _same_person(a: str, b: str) -> bool:
    """Одно ли это имя — с поправкой на титулы, сертификаты и приписки.

    Это вторая линия защиты: адресата уже гарантирует ссылка приглашения,
    чей vanityName сверен с профилем (см. _invite_url). Здесь ловим грубое
    несовпадение вроде Nora Salem вместо Karim Nasser.

    Два правила:
    - одно имя целиком входит в другое — по словам, а не подстрокой:
      "Karim Nasser, CBAP" — это Karim Nasser, а "Sara Alina" — не Sara Ali;
    - совпала фамилия, а одно из имён входит в другое. 21.09 так вычеркнули
      навсегда Natalia Petrenko: в окне приглашения стояло "Talia (Business
      I IT Recruiter/HR /Talanted Sourser) Petrenko" — люди сокращают имя
      и вписывают в него должность. Imran Khan и Mohammed Khan так не
      совпадут.
    """
    xs, ys = _norm_name(a).split(), _norm_name(b).split()
    if not xs or not ys:
        return False
    short, long_ = sorted((xs, ys), key=len)
    n = len(short)
    if any(long_[i:i + n] == short for i in range(len(long_) - n + 1)):
        return True
    if len(xs) >= 2 and len(ys) >= 2 and xs[-1] == ys[-1]:
        f1, f2 = xs[0], ys[0]
        return min(len(f1), len(f2)) >= 3 and (f1 in f2 or f2 in f1)
    return False


def _finish_connect(page: Page, profile_url: str = None, owner_name: str = "") -> dict:
    """Дожимает диалог приглашения: отправляет БЕЗ записки и проверяет факт.

    Записку не прикладываем намеренно — полное сообщение уходит отдельно,
    после принятия запроса. Успех подтверждается статусом Pending на
    профиле, а не фактом клика: клик может «пройти», а запрос не уйти.

    Перед кликом сверяем, кому адресовано окно: без этой проверки 11.09
    ушло приглашение Nora Salem, когда бот добавлял Karim Nasser.
    """
    for sel in ('button[aria-label="Send without a note"]',
                'button:has-text("Send without a note")',
                'button[aria-label="Send now"]',
                'button[aria-label="Send invitation"]'):
        try:
            btn = page.wait_for_selector(sel, timeout=3000)
        except PlaywrightTimeout:
            continue
        if btn and btn.is_visible():
            # Часть профилей (обычно 3rd+) требует ввести email адресата:
            # диалог выглядит обычным, но кнопка отправки заблокирована.
            # Клик по ней «проходит», запрос не уходит, тоста с причиной нет.
            if btn.get_attribute("disabled") is not None or \
                    btn.get_attribute("aria-disabled") == "true":
                before = _dialog_state(page, btn)
                page.keyboard.press("Escape")
                extra = f": {before['text'][:120]}" if before else ""
                return {"success": False,
                        "reason": f"LinkedIn заблокировал кнопку отправки приглашения{extra}"}

            # Кому адресовано окно — сверяем ДО клика. Чужое имя или имя не
            # прочиталось — не отправляем: пропустить контакт не страшно,
            # пригласить постороннего — страшно.
            recipient = _invite_recipient(page, btn)
            if not recipient:
                # Но «не прочиталось» — это сбой чтения, а не другой человек:
                # окончательным отказом его не считаем. Иначе после смены
                # текста окна LinkedIn бот вычёркивал бы всех подряд.
                page.keyboard.press("Escape")
                return {"success": False,
                        "reason": "Имя в окне приглашения не прочиталось — "
                                  "не отправляю, повторю позже"}
            if not _same_person(recipient, owner_name):
                page.keyboard.press("Escape")
                return {"success": False,
                        "reason": f"Окно приглашения не для адресата (в окне: "
                                  f"{recipient}, ждали: {owner_name}) — не отправляю"}
            print(f"   🔒 окно приглашения для: {recipient}")

            print(f"   🔍 кнопка отправки найдена по: {sel}")
            before = _dialog_state(page, btn)
            if not _robust_click(page, btn):
                continue
            human_delay(1.0, 1.8)
            after = _dialog_state(page, btn)

            if _verify_connect_sent(page, profile_url):
                return {"success": True, "action": "connect",
                        "reason": "Connect-запрос отправлен и подтверждён (Pending)"}

            # Не ушло — печатаем окружение кнопки, снятое ДО очистки модалок.
            for tag, state in (("до клика", before), ("после клика", after)):
                if not state:
                    print(f"   🔍 {tag}: снять не удалось")
                    continue
                if state.get("gone"):
                    print(f"   🔍 {tag}: кнопка исчезла из DOM")
                    continue
                btns = ", ".join(
                    f"{b['text']}{' [ЗАБЛОКИРОВАНА]' if b['disabled'] else ''}"
                    for b in state["buttons"])
                print(f"   🔍 {tag}: поля={state['inputs']} | "
                      f"кнопка мертва={state['btnDisabled']} | "
                      f"поверх неё ничего={state['onTop']} | "
                      f"позиция={state['btnRect']}")
                print(f"      соседи: {btns}")
                print(f"      текст: {state['text'][:200]}")
            return {"success": False,
                    "reason": "Клик прошёл, но LinkedIn не показал Pending — запрос НЕ отправлен"}

    # Диалога подтверждения может не быть: часть профилей отправляет запрос
    # сразу по клику Connect. Проверяем факт напрямую.
    state = _dialog_state(page)
    if _verify_connect_sent(page, profile_url):
        return {"success": True, "action": "connect",
                "reason": "Connect-запрос отправлен и подтверждён (Pending)"}
    if state:
        btns = ", ".join(
            f"{b['text']}{' [ЗАБЛОКИРОВАНА]' if b['disabled'] else ''}"
            for b in state["buttons"])
        print(f"   🔍 модалка без кнопки отправки: поля={state['inputs']} | кнопки: {btns}")
        print(f"      текст: {state['text'][:200]}")
    return {"success": False, "reason": "Не удалось найти кнопку отправки Connect"}


def get_connection_degree(page: Page) -> str:
    """Определяет реальную степень связи (1st/2nd/3rd) по бейджу рядом с именем.

    Не полагаемся на видимость кнопки Message — у части 3rd-degree профилей
    (Premium/InMail, open profile) кнопка Message видна, хотя человек не в
    контактах. Бейдж степени связи — надёжный источник истины.
    """
    try:
        degree = page.evaluate("""
            (function(){
                // Бейдж ищем ТОЛЬКО рядом с именем владельца профиля.
                // Раньше брался первый бейдж из всех span документа — а это
                // почти всегда сосед из панели "Люди, которых тоже смотрели":
                // у профиля Mei Ho ("· 2nd") возвращалось "3rd+" от соседа
                // из панели. Из-за этого follow_up_accepted не видел принятых
                // приглашений: он пишет только при степени 1st.
                var main = document.querySelector('main');
                if (!main) return '';

                // Имя владельца — первый заголовок в main. <h1> на странице
                // профиля нет вообще (проверено), имя лежит в <h2>.
                var head = main.querySelector('h1, h2');
                if (!head) return '';
                var owner = (head.innerText || '').trim();
                if (!owner) return '';

                // Бейдж — листовой узел "· 2nd" в тесном блоке с именем
                // владельца. У соседей по сайдбару в этом блоке своё имя,
                // поэтому чужие бейджи отсеиваются.
                //
                // Читаем ТОЛЬКО innerText, без textContent: в шапке лежит
                // СКРЫТЫЙ узел "· 1st", он не виден и в текст родителя не
                // входит, но textContent отдавал его как настоящий — и
                // Mei Ho ("· 2nd") определялась как 1st, то есть как уже
                // принятый контакт.
                var nodes = main.querySelectorAll('p, span, div');
                for (var i = 0; i < nodes.length; i++) {
                    var el = nodes[i];
                    if (el.children.length) continue;
                    var t = (el.innerText || '').trim();
                    var m = t.match(/^[·•]?\\s*(1st|2nd|3rd)(\\+?)$/);
                    if (!m) continue;
                    var p = el.parentElement;
                    for (var k = 0; k < 3 && p; k++) {
                        var pt = (p.innerText || '').trim();
                        if (pt.indexOf(owner) === 0 && pt.length <= owner.length + 40) {
                            // Степень берём из текста САМОГО блока с именем,
                            // а не из найденного узла: скрытый "· 1st" лежит
                            // внутри того же блока, и по узлу мы читали его,
                            // хотя в тексте блока стоит "· 2nd".
                            var mm = pt.match(/[·•]\\s*(1st|2nd|3rd)(\\+?)/);
                            if (!mm) break;
                            return mm[1] === '3rd' ? '3rd+' : mm[1];
                        }
                        p = p.parentElement;
                    }
                }
                return '';
            })()
        """)
        return degree or ""
    except Exception:
        return ""


def send_connection_request(page: Page, recruiter_url: str, message: str,
                            allow_connect: bool = True, cv_path: str = None) -> dict:
    """Пробует написать сообщение; если нельзя — отправляет запрос в контакты
    БЕЗ записки. Полное сообщение уйдёт позже, после принятия запроса."""
    try:
        page.goto(recruiter_url, wait_until="domcontentloaded", timeout=15000)
        human_delay(2, 4)
        check_session(page)
        dismiss_popups(page)

        degree = get_connection_degree(page)
        btn_type = get_btn_type(page)
        print(f"   🔘 Степень связи: {degree or '?'}, тип кнопки: {btn_type}")

        if btn_type == "pending":
            return {"success": False, "action": "pending",
                    "reason": "Connect-запрос уже висит (Pending) — ждём принятия"}

        # Сначала пробуем написать сообщение напрямую — если кнопка Message
        # видна на профиле (или мы точно в контактах по бейджу 1st) — и только
        # если это не получилось, добавляем в контакты через Connect.
        if degree == "1st" or btn_type == "message":
            msg_result = send_via_message(page, recruiter_url, message, cv_path)
            if msg_result["success"]:
                return msg_result
            if msg_result.get("uncertain"):
                # Письмо могло уйти — приглашение вдогонку было бы лишним.
                print(f"   ⚠️ {msg_result['reason']}")
                return msg_result
            if degree == "1st":
                # Уже в контактах — приглашать некого. Раньше бот всё равно шёл
                # в connect, не находил ссылки приглашения (у контакта её нет)
                # и записывал «ссылки нет нигде» — окончательный отказ: человек
                # выбывал навсегда из-за сбоя письма, которому положен повтор.
                print(f"   ⏭️  Message не удалось ({msg_result['reason']}) — "
                      f"человек уже в контактах, приглашать некого; повторю позже")
                return msg_result
            print(f"   ⏭️  Message не удалось ({msg_result['reason']}) — пробуем Connect...")
            # send_via_message уже кликал/переходил — возвращаемся на профиль
            page.goto(recruiter_url, wait_until="domcontentloaded", timeout=15000)
            human_delay(1.5, 2.5)
            check_session(page)
            dismiss_popups(page)

        if not allow_connect:
            return {"success": False,
                    "reason": "Недельный лимит приглашений исчерпан — connect не отправляю"}
        return send_via_connect(page, profile_url=recruiter_url)
    except Exception as e:
        return {"success": False, "reason": f"Ошибка: {str(e)[:100]}"}
