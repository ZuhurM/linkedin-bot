import os
import re
import time, random, json
from pathlib import Path
from playwright.sync_api import (sync_playwright, TimeoutError as PlaywrightTimeout,
                                 Error as PlaywrightError)
from config import (LINKEDIN_EMAIL, COOKIES_FILE, SEARCH_QUERIES,
                    SEARCH_LOCATIONS, is_peer_level, matches_peer_profile)
import config as _cfg
from message_gen import clean_full_name

# Настройки, появившиеся позже config.py у пользователя, — по умолчанию
# щадящие.
SEARCH_PAGES_PER_QUERY = getattr(_cfg, "SEARCH_PAGES_PER_QUERY", 1)

# Сколько поисков людей уходит на одну вакансию в худшем случае: три запроса
# про кадровика и один про коллегу.
PEOPLE_SEARCHES_PER_JOB = 4
_people_searches = 0


def people_searches_done() -> int:
    """Сколько страниц поиска людей открыто за прогон."""
    return _people_searches


def reset_people_searches():
    global _people_searches
    _people_searches = 0


def human_delay(min_s=1.5, max_s=4.0):
    time.sleep(random.uniform(min_s, max_s))


def save_cookies(context):
    # Через временный файл: запись с обнулением, прерванная посреди,
    # оставила бы битый JSON, и следующий запуск падал бы ещё до входа.
    # По cookies можно зайти в аккаунт без пароля — читает только владелец.
    Path(COOKIES_FILE).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = COOKIES_FILE + ".tmp"
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        os.chmod(tmp, 0o600)
        f.write(json.dumps(context.cookies()))
    os.replace(tmp, COOKIES_FILE)
    print("🍪 Cookies сохранены")


def load_cookies(context):
    if not Path(COOKIES_FILE).exists():
        return False
    try:
        context.add_cookies(json.loads(Path(COOKIES_FILE).read_text()))
        return True
    except ValueError:
        # Битый файл — как будто его нет: дальше обычный вход.
        print("   ⚠️ Файл cookies повреждён — вхожу заново")
        return False


def login(page, context):
    print("🔐 Открываю LinkedIn...")
    page.goto("https://www.linkedin.com/login", wait_until="domcontentloaded")
    human_delay(2, 3)

    # Сессия жива — LinkedIn сам уводит со страницы входа, человек не нужен.
    # Иначе входит человек: пароля бот не знает и не хранит. Со страницы
    # входа до ENTER не уходим: is_logged_in открывает ленту, и начатый вход
    # (код двухфакторной защиты, капча) был бы брошен.
    if not _on_session_wall(page) and is_logged_in(page):
        save_cookies(context)
        return

    # Без терминала (запуск в фоне) спросить
    # некого: раньше input() падал с EOFError посреди прогона. Говорим,
    # что делать, и выходим.
    import sys
    if not sys.stdin.isatty():
        print("\n🛑 LinkedIn требует вход, а терминала нет.")
        print("   Запусти один раз вручную: python -u main.py — войди в открывшемся "
              "браузере, cookies сохранятся, дальше фон снова заработает.")
        raise SystemExit(2)

    try:
        page.fill("#username", LINKEDIN_EMAIL)   # почта — не секрет
    except Exception:
        pass

    print("\n" + "="*55)
    print("👆 ДЕЙСТВИЕ ТРЕБУЕТСЯ:")
    print("   1. Посмотри на открытый браузер Chrome")
    print("   2. Введи пароль от LinkedIn, а если попросят — код подтверждения или капчу")
    print("   3. Убедись что видишь LinkedIn Feed (ленту)")
    print("   4. Вернись в Terminal и нажми ENTER")
    print("="*55)
    input("   ➡️  Нажми ENTER когда видишь ленту: ")
    # Верим ленте, а не нажатию: cookies невошедшего браузера затёрли бы
    # файл, а прогон упёрся бы в стену входа на первой же странице.
    if not is_logged_in(page):
        print("\n🛑 Вход не подтверждён: лента не открылась. Cookies не сохраняю —")
        print("   запусти ещё раз и нажми ENTER, когда лента будет на экране.")
        raise SystemExit(2)
    save_cookies(context)
    print("✅ Cookies сохранены!")
    human_delay(2, 3)


def is_logged_in(page):
    try:
        page.goto("https://www.linkedin.com/feed/", wait_until="domcontentloaded", timeout=12000)
        human_delay(2, 3)
        url = page.url
        return "login" not in url and "checkpoint" not in url and "authwall" not in url
    except:
        return False


class SessionLost(BaseException):
    """LinkedIn выкинул на вход или проверку безопасности посреди прогона.

    Дальше идти нельзя: каждая следующая страница — та же стена, а долбить
    её подряд — прямой путь к ограничению аккаунта. И нельзя судить о
    человеке по странице, которая его не показала: раньше это записывалось
    как «у профиля нет ссылки приглашения» — окончательный отказ, человек
    выбывал навсегда. Прогон останавливается целиком (см. main.py).

    От BaseException, а не Exception — намеренно, как SystemExit: по коду
    десятки широких except Exception, и каждый превратил бы потерю сессии
    в обычную неудачу с тем самым ложным выводом о профиле.
    """


# Первый сегмент пути у страниц входа и проверки. Сравниваем сегмент
# целиком: подстрока "/login" сидит и в профиле /in/loginova-test/.
_SESSION_WALL_PATHS = {"login", "authwall", "checkpoint", "uas", "signup"}


# Гостевая страница. Вакансию, профиль и главную LinkedIn показывает и без
# входа — по тому же адресу, что участнику, только урезанными и со ссылками
# «Sign in» / «Join now». По адресу такую потерю сессии не видно. 16.11
# сессия оборвалась посреди прогона, и следующая вакансия (Product Analyst,
# Landmark Group) открылась уже гостю: компанией прочиталось «Careers»,
# описанием — общий текст о LinkedIn, проверка соответствия ответила «с
# натяжкой», и бот пошёл искать HR «в компании Careers». Остановила его
# только стена входа на поиске людей; найдись там кто-нибудь с «Careers» в
# заголовке — письмо ушло бы постороннему.
# Признак гостя — ссылка или форма входа; признак участника — ссылки меню
# (сообщения, сеть, уведомления), у гостя их нет. Требуем первое без
# второго: ссылка на вход в тексте чьей-нибудь вакансии не должна
# останавливать прогон.
_SIGNED_OUT_JS = r"""
() => {
    const walls = ['login', 'signup', 'uas', 'authwall', 'checkpoint'];
    const member = ['messaging', 'mynetwork', 'notifications'];
    let guest = !!document.querySelector(
        'input[name="session_key"], input[name="session_password"]');
    let nav = false;
    for (const a of document.querySelectorAll('a[href]')) {
        let u;
        try { u = new URL(a.getAttribute('href'), location.href); } catch (e) { continue; }
        if (!/(^|\.)linkedin\.com$/.test(u.hostname)) continue;
        const first = (u.pathname.split('/').filter(Boolean)[0] || '').toLowerCase();
        if (walls.includes(first)) guest = true;
        if (member.includes(first)) nav = true;
    }
    return guest && !nav;
}
"""


def _signed_out(page) -> bool:
    """True, если страница открылась гостю (см. _SIGNED_OUT_JS)."""
    try:
        return page.evaluate(_SIGNED_OUT_JS) is True
    except Exception:
        # Страница посреди перехода — судить не по чему. Стену входа ловит
        # проверка адреса, гостевую страницу — следующий же вызов.
        return False


def _on_session_wall(page) -> bool:
    """True, если открыта страница входа или проверки безопасности."""
    from urllib.parse import urlparse
    first = urlparse(page.url or "").path.strip("/").split("/", 1)[0].lower()
    return first in _SESSION_WALL_PATHS


def check_session(page):
    """Бросает SessionLost, если вместо нужной страницы открылся вход/проверка
    или страница показана гостю — без входа в аккаунт."""
    url = page.url or ""
    if _on_session_wall(page):
        raise SessionLost(url[:120])
    if _signed_out(page):
        raise SessionLost(f"страница открылась без входа в аккаунт: {url[:90]}")


# JS: находит карточки вакансий. LinkedIn держит ДВА интерфейса поиска и
# переключает аккаунт между ними, поэтому поддерживаем оба:
#   • новый "AI job search" — карточки это div[role=button] с хэшированными
#     классами, без href; id вакансии достаётся только из React fiber;
#   • классический — обычные <li> со ссылкой /jobs/view/<id>.
_EXTRACT_CARDS_JS = """
(function(loc){
    function jobIdFromFiber(el) {
        var keys = Object.keys(el).filter(function(k){ return k.indexOf('__reactFiber') === 0; });
        for (var ki = 0; ki < keys.length; ki++) {
            var node = el[keys[ki]];
            var depth = 0;
            while (node && depth < 25) {
                var props = node.memoizedProps || node.pendingProps;
                if (props) {
                    try {
                        var s = JSON.stringify(props, function(k, v){
                            if (typeof v === 'function') return undefined;
                            if (v instanceof Node) return undefined;
                            return v;
                        });
                        if (s) {
                            var m = s.match(/currentJobId=(\\d+)/)
                                 || s.match(/urn:li:fsd_jobPosting:(\\d+)/)
                                 || s.match(/jobs\\/view\\/(\\d+)/);
                            if (m) return m[1];
                        }
                    } catch(e) {}
                }
                node = node.return;
                depth++;
            }
        }
        return null;
    }

    // Порядок строк в карточке плавает: у части первая строка — дубль
    // заголовка для скринридера ("Selected, X (Verified job)"), у части её
    // нет. Схлопываем дубль, а при наличии явной локации ("... (Remote)")
    // используем её как якорь.
    function parseLines(lines) {
        if (!lines.length) return null;
        var first = lines[0].replace(/^Selected,\\s*/, '')
                            .replace(/\\s*\\(Verified job\\)\\s*$/, '').trim();
        var rest = lines.slice(1);
        if (rest.length && rest[0].trim() === first) {
            lines = rest;
        } else {
            lines = [first].concat(rest);
        }
        var locIdx = -1;
        for (var i = 1; i < lines.length && i < 5; i++) {
            if (/\\((Remote|On-site|Onsite|Hybrid)\\)\\s*$/i.test(lines[i])) { locIdx = i; break; }
        }
        if (locIdx >= 2) {
            return {title: lines[locIdx-2].trim(), company: lines[locIdx-1].trim(),
                    location: lines[locIdx].trim()};
        }
        return {title: (lines[0]||'').trim(), company: (lines[1]||'').trim(),
                location: (lines[2]||'').trim()};
    }

    // Новый UI (04.11) хранит id вакансии в атрибуте карточки:
    // componentkey="job-card-component-ref-4484631660". Из React fiber он
    // туда больше не попадает — карточки находились, но без id и
    // отбрасывались, и поиск возвращал ноль вакансий.
    function jobIdOf(el) {
        var sel = '[componentkey^="job-card-component-ref-"]';
        var holder = (el.matches && el.matches(sel)) ? el
                   : (el.querySelector(sel) || el.closest(sel));
        if (holder) {
            var m = (holder.getAttribute('componentkey') || '').match(/(\\d{6,})$/);
            if (m) return m[1];
        }
        return jobIdFromFiber(el);
    }

    function linesOf(el) {
        return (el.innerText || '').trim().split('\\n')
                 .filter(function(s){ return s.trim(); });
    }

    var out = [], seen = {};

    function push(id, parsed) {
        if (!id || seen[id] || !parsed || !parsed.title) return;
        seen[id] = true;
        out.push({id: id, title: parsed.title,
                  company: parsed.company, location: parsed.location});
    }

    // --- вариант 1: классический UI (ссылка на вакансию прямо в карточке) ---
    var links = document.querySelectorAll('a[href*="/jobs/view/"]');
    for (var i = 0; i < links.length; i++) {
        var a = links[i];
        var m = (a.getAttribute('href') || '').match(/\\/jobs\\/view\\/(\\d+)/);
        if (!m) continue;
        var card = a.closest('li') || a.parentElement;
        if (!card) continue;
        var lines = linesOf(card);
        if (lines.length < 2) continue;
        push(m[1], parseLines(lines));
    }

    // --- вариант 2: новый AI UI (id только в React fiber) ---
    if (out.length === 0) {
        var els = document.querySelectorAll('div[role="button"]');
        for (var j = 0; j < els.length; j++) {
            var el = els[j];
            var r = el.getBoundingClientRect();
            if (r.width < 250 || r.width > 700) continue;   // левая колонка
            if (r.x > 620 || r.height < 50) continue;
            var lines2 = linesOf(el);
            if (lines2.length < 3) continue;
            push(jobIdOf(el), parseLines(lines2));
        }
    }

    return out;
})
"""



# Прокрутка списка результатов: в классическом UI отрисовано лишь несколько
# карточек, остальные подгружаются по мере скролла контейнера слева.
_SCROLL_LIST_JS = """
(function(){
    var anchor = document.querySelector('li a[href*="/jobs/view/"]')
              || document.querySelector('div[role="button"]');
    if (!anchor) { window.scrollBy(0, 700); return false; }
    var el = anchor, box = null;
    while (el && el !== document.body) {
        if (el.scrollHeight > el.clientHeight + 40) { box = el; break; }
        el = el.parentElement;
    }
    if (box) {
        var before = box.scrollTop;
        box.scrollTop = before + box.clientHeight * 0.85;
        return box.scrollTop > before;
    }
    var y = window.scrollY;
    window.scrollBy(0, 700);
    return window.scrollY > y;
})()
"""


def _collect_cards(page, location, want: int) -> list:
    """Собирает карточки, докручивая список, пока появляются новые."""
    seen, merged, stale = set(), [], 0
    for _ in range(12):
        for c in page.evaluate(_EXTRACT_CARDS_JS, location):
            if c["id"] not in seen:
                seen.add(c["id"])
                merged.append(c)
        if len(merged) >= want:
            break
        moved = page.evaluate(_SCROLL_LIST_JS)
        human_delay(0.8, 1.5)
        before = len(merged)
        for c in page.evaluate(_EXTRACT_CARDS_JS, location):
            if c["id"] not in seen:
                seen.add(c["id"])
                merged.append(c)
        if len(merged) == before:
            stale += 1
            if stale >= 3 or not moved:
                break
        else:
            stale = 0
    return merged


def _collect_cards_settled(page, location, want: int) -> list:
    """_collect_cards, переживающий перезагрузку страницы посреди чтения.

    LinkedIn иногда перенаправляет выдачу уже после загрузки (со старого
    адреса поиска на новый), и чтение обрывается ошибкой «Execution context
    was destroyed». 16.11 так пропал целиком запрос «Senior Business
    Analyst» по Дубаю. Новая страница — та же выдача: ждём её и читаем
    заново, сам запрос не повторяем.
    """
    for attempt in range(3):
        try:
            return _collect_cards(page, location, want)
        except PlaywrightError as e:
            if "Execution context was destroyed" not in str(e) or attempt == 2:
                raise
            print("   ↻ Страница перезагрузилась посреди чтения — читаю заново")
            try:
                page.wait_for_load_state("domcontentloaded", timeout=15000)
            except PlaywrightTimeout:
                pass
            human_delay(2, 4)
            check_session(page)
    return []


# Меньше стольких карточек на странице — выдача кончилась, следующую не
# открываем. Полная страница — 23–26 карточек.
_SHORT_PAGE = 20


def search_jobs(page, query: str, location: str, max_results: int = 15) -> list:
    """Собирает вакансии из нового AI-powered job search.

    LinkedIn отдаёт ровно 25 карточек на страницу и НЕ подгружает их скроллом —
    следующие результаты берутся пагинацией через &start=N.
    """
    from urllib.parse import quote

    # Город — и параметром, и в самом запросе. 04.11 LinkedIn начал
    # перенаправлять /jobs/search/ на новый /jobs/search-results/, который
    # параметр location отбрасывает: запросы по Дубаю и Абу-Даби открывали
    # одну и ту же выдачу. «Business Analyst in Dubai» новый поиск понимает
    # (проверено: «in Abu Dhabi» дал вакансии Абу-Даби), а старый, если
    # попадётся, отфильтрует по location.
    base = (f"https://www.linkedin.com/jobs/search/?keywords={quote(f'{query} in {location}')}"
            f"&location={quote(location)}&f_TPR=r2592000&sortBy=DD")
    print(f"🔍 Ищу: '{query}' в '{location}'...")

    results, seen = [], set()
    page_size = 25

    try:
        for start in range(0, page_size * SEARCH_PAGES_PER_QUERY, page_size):
            if len(results) >= max_results:
                break

            url = base + (f"&start={start}" if start else "")
            # LinkedIn периодически отвечает медленно — одного goto мало,
            # даём несколько попыток с увеличенным таймаутом.
            loaded = False
            for attempt in range(3):
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=45000)
                    loaded = True
                    break
                except PlaywrightTimeout:
                    print(f"   ⏳ Таймаут загрузки (попытка {attempt + 1}/3), повторяю...")
                    human_delay(3, 6)
            if not loaded:
                print("   ⚠️ Страница поиска не загрузилась — пропускаю")
                break
            human_delay(3, 5)
            check_session(page)

            cards = _collect_cards_settled(page, location, max_results - len(results))
            if not cards:
                if start == 0:
                    flags = page.evaluate("""
                        (function(){
                            var t = document.body.innerText || '';
                            return {
                                url: location.href,
                                title: document.title,
                                anyLi: document.querySelectorAll('li').length,
                                captcha: (function(){
                                    var c = document.querySelector('#captcha-internal, iframe[src*="captcha"]');
                                    // фоновый recaptcha 0x0 есть на всех страницах — он не помеха
                                    return !!(c && c.offsetParent !== null && c.getBoundingClientRect().width > 0);
                                })(),
                                unusual: t.indexOf('unusual activity') >= 0 || t.indexOf('security check') >= 0,
                                noResults: t.indexOf('No matching') >= 0 || t.indexOf('no results') >= 0,
                            };
                        })()
                    """)
                    print(f"   ⚠️ Карточки не найдены: {flags}")
                break

            new_on_page = 0
            for c in cards:
                if c["id"] in seen:
                    continue
                seen.add(c["id"])
                new_on_page += 1
                results.append({
                    "url": f"https://www.linkedin.com/jobs/view/{c['id']}/",
                    "title": c["title"],
                    "company": c["company"] or "—",
                    "location": c["location"] or location,
                    "description": "",
                    "recruiters": [],
                })
                if len(results) >= max_results:
                    break

            print(f"   стр. {start // page_size + 1}: +{new_on_page} (всего {len(results)})")

            # Конец выдачи — страница без новых карточек или заметно короче
            # обычной. Ждать ровно 25 нельзя: LinkedIn отдаёт то 25, то 24,
            # то 23 карточки, и по правилу «меньше 25 — конец» поиск каждый
            # третий раз останавливался на первой странице. «Business Analyst»
            # по Абу-Даби так обрывался на 24 вакансиях во всех прогонах
            # ноября, а вторая страница у него была.
            if new_on_page == 0 or len(cards) < _SHORT_PAGE:
                break

        print(f"   Найдено: {len(results)} вакансий")
        return results[:max_results]
    except Exception as e:
        print(f"   ⚠️ Ошибка: {e}")
        return results[:max_results]


# Блок людей на странице вакансии. Режим "show_all" — найти блок и нажать в
# нём "Show all", если есть; "extract" — собрать людей из блока.
_HIRING_TEAM_JS = """
(function(mode){
    var pats = /meet the hiring team|hiring team|people you can reach out to|job poster/i;
    var heads = [];
    document.querySelectorAll('h1,h2,h3,h4,h5,h6,span,div,p,strong').forEach(function(el){
        if (el.children.length > 3) return;
        var t = (el.innerText || '').trim();
        if (t && t.length < 60 && pats.test(t)) heads.push(el);
    });
    // От заголовка поднимаемся до ближайшего предка со ссылками на профили —
    // это и есть карточка блока. Выше секции не уходим: узел с текстом на
    // тысячи символов — уже вся страница, а не блок команды.
    var box = null;
    for (var h = 0; h < heads.length && !box; h++) {
        var el = heads[h], depth = 0;
        while (el && el !== document.body && depth < 8) {
            if (el.querySelector && el.querySelector('a[href*="/in/"]')) {
                if ((el.innerText || '').length < 3000) box = el;
                break;
            }
            el = el.parentElement; depth++;
        }
    }
    if (!box) return {found: false, clicked: false, people: []};

    if (mode === 'show_all') {
        var btns = box.querySelectorAll('button');
        for (var b = 0; b < btns.length; b++) {
            if (/^show all/i.test((btns[b].innerText || '').trim())) {
                btns[b].click();
                return {found: true, clicked: true, people: []};
            }
        }
        return {found: true, clicked: false, people: []};
    }

    function linesOf(el) {
        return (el.innerText || '').trim().split('\\n')
                 .map(function(s){ return s.trim(); }).filter(Boolean);
    }
    var people = [], seen = {};
    var links = Array.prototype.slice.call(box.querySelectorAll('a[href*="/in/"]'));
    // Сначала ссылки с текстом (имя), потом ссылки-аватары без текста —
    // иначе аватар займёт URL первым, а имени при нём нет.
    links.sort(function(a, b){ return (linesOf(b).length ? 1 : 0) - (linesOf(a).length ? 1 : 0); });
    links.forEach(function(l){
        var h = l.getAttribute('href') || '';
        var url = h.indexOf('http') === 0 ? h.split('?')[0]
                                          : 'https://www.linkedin.com' + h.split('?')[0];
        if (seen[url]) return;
        var lines = linesOf(l);
        if (!lines.length) {
            var c = l.closest('li, div');
            lines = c ? linesOf(c) : [];
        }
        if (!lines.length) return;
        var name = lines[0].split(' · ')[0].split('·')[0].trim();
        if (name.length < 2 || name === 'LinkedIn Member' || /premium/i.test(name) || pats.test(name)) return;
        // Должность — первая строка после имени, которая не бейдж степени
        // ("• 1st") и не подпись "Job poster".
        var role = '';
        for (var k = 1; k < lines.length; k++) {
            if (/^[·•]?\\s*(1st|2nd|3rd)\\+?$/.test(lines[k]) || /job poster/i.test(lines[k])) continue;
            role = lines[k].slice(0, 120);
            break;
        }
        seen[url] = true;
        people.push({name: name, url: url, role: role});
    });
    return {found: true, clicked: false, people: people.slice(0, 3)};
})
"""


def get_recruiters_from_job(page, job: dict) -> list:
    """Открывает вакансию и возвращает людей из блока hiring team."""
    if not load_job_page(page, job):
        return []
    return hiring_team_from_page(page)


def hiring_team_from_page(page) -> list:
    """Люди из блока hiring team на уже открытой странице вакансии — до 3.

    Если есть кнопка Show all внутри блока — кликает и берёт всех.
    Если блока или людей нет — возвращает [].
    """
    try:
        # Людей берём ТОЛЬКО из блока "Meet the hiring team" / "People you
        # can reach out to". Раньше брались первые три ссылки /in/ со всей
        # страницы — а там и автор поста, и "похожие люди": письмо «вы
        # рекрутер по этой вакансии» могло уйти постороннему.
        res = page.evaluate(_HIRING_TEAM_JS, "show_all")
        if not res.get("found"):
            print("   ℹ️  Блока hiring team на странице нет")
            return []
        if res.get("clicked"):
            print("   🖱️  Кликаю Show all...")
            human_delay(2, 3)
        res = page.evaluate(_HIRING_TEAM_JS, "extract")
        return [dict(p, name=clean_full_name(p["name"]) or p["name"])
                for p in res.get("people", [])]
    except Exception as e:
        print(f"   ⚠️ Ошибка: {e}")
        return []


# Вакансия закрыта: LinkedIn пишет это в шапке («No longer accepting
# applications»). Ищем только в <main> — боковая колонка с похожими
# вакансиями к этой вакансии отношения не имеет.
_JOB_CLOSED_JS = """
    () => {
        var scope = document.querySelector('main') || document.body;
        var t = (scope.innerText || '').toLowerCase();
        return /no longer accepting applications|this job is no longer available|applications are closed/.test(t);
    }
"""


# Компания — со страницы самой вакансии: первая ссылка на компанию с
# текстом в <main> (это шапка вакансии; похожие вакансии идут ниже).
# Запасной путь — заголовок страницы «Название | Компания | LinkedIn».
# Ссылка — первой: 05.11 у «Jex Recruitment | Connecting top talent with
# leading companies» разделитель есть в самом названии, и по заголовку
# компанией оказывалось «Connecting top talent…». Старые селекторы
# (.jobs-unified-top-card__company-name и т.п.) в новом UI не находят ничего.
_JOB_COMPANY_JS = r"""
() => {
    for (const a of document.querySelectorAll('main a[href*="/company/"]')) {
        const t = (a.innerText || '').trim().split('\n')[0].trim();
        if (t) return t;
    }
    const parts = (document.title || '').split(' | ').map(s => s.trim());
    if (parts.length >= 3 && parts[parts.length - 1] === 'LinkedIn' && parts[parts.length - 2])
        return parts[parts.length - 2];
    return null;
}
"""


def load_job_page(page, job: dict) -> bool:
    """Открывает вакансию и заполняет job["description"] (и company, если её
    не было). True — страница загрузилась.

    Отдельно от сбора людей: между ними бот решает, стоит ли вообще
    откликаться (см. assess_fit), и незачем искать людей по вакансии, где
    опыта явно не хватает.
    """
    try:
        page.goto(job["url"], wait_until="domcontentloaded", timeout=15000)
        human_delay(2, 3)
        check_session(page)
        # Та ли страница открылась. LinkedIn умеет увести с адреса вакансии
        # на что-то своё, и тогда описанием и компанией стали бы чужие
        # тексты, а вердикт по ним осел бы в памяти (см. _SIGNED_OUT_JS).
        # Номер вакансии в адресе остаётся при любом виде её страницы.
        job_id = re.search(r"/jobs/view/(\d+)", job["url"])
        if job_id and job_id.group(1) not in (page.url or ""):
            print(f"   ⚠️ Вместо вакансии открылась другая страница: {(page.url or '')[:90]}")
            return False

        # Скроллим постепенно чтобы загрузить lazy-блоки
        for pos in [400, 800, 1200, 1800]:
            page.evaluate(f"window.scrollTo(0, {pos})")
            human_delay(0.5, 0.9)
        human_delay(1, 1.5)

        # Описание и компания
        # Старый .jobs-description__content в новом UI не существует —
        # описание берём из самой «толстой» секции внутри <main> и срезаем
        # шапку с мета-данными до заголовка "About the job".
        desc = page.evaluate("""
            (function(){
                var best = '';
                var nodes = document.querySelectorAll('#job-details, main section, [class*="jobs-description"]');
                for (var i = 0; i < nodes.length; i++) {
                    var t = (nodes[i].innerText || '').trim();
                    if (t.length > best.length) best = t;
                }
                if (!best) return '';
                var markers = ['About the job', 'About the role', 'Job description'];
                for (var m = 0; m < markers.length; m++) {
                    var idx = best.indexOf(markers[m]);
                    if (idx >= 0) { best = best.slice(idx + markers[m].length); break; }
                }
                // 6000, а не 3000: у длинных вакансий раздел требований стоит
                // после обязанностей и в 3000 не помещался — проверка
                // соответствия судила по одним обязанностям.
                return best.replace(/\\n{3,}/g, '\\n\\n').trim().slice(0, 6000);
            })()
        """)
        company = page.evaluate(_JOB_COMPANY_JS)
        if desc:
            job["description"] = desc
        # Компания со страницы вакансии важнее карточки выдачи: 04.11 у
        # «Project Manager UAE Hybrid» карточка разобралась как компания
        # «UAE», и людей «из компании» бот искал по слову, которое есть в
        # профиле почти у любого в ОАЭ.
        if company and company != job.get("company"):
            if job.get("company") not in (None, "", "—"):
                print(f"   ℹ️  Компания по странице вакансии: {company} "
                      f"(в карточке было: {job['company']})")
            job["company"] = company
        job["closed"] = bool(page.evaluate(_JOB_CLOSED_JS))
        return True
    except PlaywrightTimeout:
        print(f"   ⚠️ Таймаут: {job.get('title','?')}")
    except Exception as e:
        print(f"   ⚠️ Ошибка: {e}")
    return False


def _extract_people_from_search(page) -> list:
    """
    Извлекает людей со страницы поиска LinkedIn People.
    Использует надёжный подход через все /in/ ссылки.
    """
    return page.evaluate("""
        (function(){
            var results = [], seen = {};

            // Все ссылки на профили
            var links = document.querySelectorAll('a[href*="/in/"]');
            for (var i = 0; i < links.length; i++) {
                var l = links[i];
                var href = l.getAttribute('href') || '';
                var url = href.startsWith('http')
                    ? href.split('?')[0]
                    : 'https://www.linkedin.com' + href.split('?')[0];

                // Фильтруем нерелевантные ссылки
                if (!url || seen[url]) continue;
                if (url.indexOf('/in/') < 0) continue;
                // Исключаем навигационные ссылки (слишком короткий путь)
                var parts = url.replace('https://www.linkedin.com/in/', '').split('/');
                if (!parts[0] || parts[0].length < 3) continue;

                seen[url] = true;

                // Ищем имя: сначала в родительском контейнере карточки
                var name = '';
                var role = '';
                var container = l.closest('li');
                if (container) {
                    // Имя — первый span без иконок
                    var nameSpans = container.querySelectorAll(
                        'span[aria-hidden="true"], .entity-result__title-line span'
                    );
                    for (var j = 0; j < nameSpans.length; j++) {
                        var t = (nameSpans[j].textContent || '').trim();
                        if (t.length > 2 && t.indexOf('•') < 0 && t.indexOf('LinkedIn') < 0) {
                            name = t;
                            break;
                        }
                    }
                    // Роль — subtitle
                    var sub = container.querySelector(
                        '.entity-result__primary-subtitle, ' +
                        '[class*="primary-subtitle"], ' +
                        '[class*="subtitle"]'
                    );
                    if (sub) role = (sub.textContent || '').trim();
                }

                // Fallback: берём текст самой ссылки
                if (!name) {
                    name = (l.textContent || '').trim().split('\\n')[0].trim();
                }

                // Полный текст карточки: старые селекторы должности в новом
                // UI не работают (role приходит пустым), а заголовок профиля
                // всегда есть в общем тексте — по нему и фильтруем уровень.
                var raw = container ? (container.innerText || '').trim()
                                    : (l.innerText || '').trim();

                if (name && name.length > 1 && name !== 'LinkedIn Member') {
                    results.push({name: name, url: url, role: role, raw: raw});
                }

                // Берём с запасом: после сверки компании по карточке
                // остаётся примерно треть.
                if (results.length >= 10) break;
            }
            return results;
        })()
    """)


_COMPANY_STOPWORDS = {
    "the", "a", "an", "and", "group", "inc", "llc", "ltd", "limited", "co",
    "company", "corp", "corporation", "holding", "holdings", "fze", "fzco",
    "dmcc", "middle", "east", "uae", "dubai", "international", "global",
    # места и формат работы — попадают в «компанию», когда карточка
    # разобралась криво (04.11: «UAE», «Hybrid»)
    "abu", "dhabi", "sharjah", "ajman", "hybrid", "remote", "on-site", "onsite",
    # юридические хвосты
    "pjsc", "psc", "plc", "wll", "lle", "fz", "fz-llc", "gmbh", "pte", "pvt", "l.l.c",
}

# Слова, которыми название компании в карточке может продолжаться, не
# становясь другой компанией: «Etihad» → «Etihad Airways», «Mashreq» →
# «Mashreq Bank». «Analog Devices» и «Emirates NBD» — уже другие компании.
# Союз и артикли хвостом не считаются: с ними «Visa and Permits Coordinator»
# сходил за сотрудника Visa (письмо 24.09).
_COMPANY_TAILS = (_COMPANY_STOPWORDS - {"the", "a", "an", "and"}) | {
    "airways", "airline", "airlines", "bank", "technologies", "technology", "tech",
    "solutions", "services", "consulting", "digital", "careers", "recruitment",
}

# Бывшее место работы в заголовке: «Ex-Agoda», «x-Kempinski», «Former Visa»,
# «ex-Kept(KPMG)». Всё, что стоит после такой пометки до следующего «|», —
# прошлое: «Ex-Agoda, Walmart».
_EX_MARK = re.compile(r"(?<![\w])(?:ex|former|formerly|previously)(?![\w])|(?<![\w])x-")

# Части заголовка: «Title | Company | Skills», «Agoda · Booking Holdings»
_HEADLINE_CUT = "|•·‖"

# До разделителя — название, после — пояснение:
# «Halian | Managed Services, …», «First Abu Dhabi Bank (FAB)».
_COMPANY_CUT = re.compile(r"\s[-–—]\s|[|,(]")

# Местоположение есть в каждой карточке («Dubai, United Arab Emirates»).
# Вычищаем его, только когда это конец строки: «…at United Arab Emirates
# University» — уже место работы.
_CARD_GEO = re.compile(
    r"\b(?:united arab emirates|(?:abu dhabi|dubai|sharjah|ajman|ras al khaimah"
    r"|fujairah|umm al quwain) emirate)\b(?!\s*[\w&])")

# Строки карточки, где название компании ничего не значит
_CARD_SKIP = ("past", "summary", "certifications", "skills")

# Заглушки вместо названия: работодатель скрыт. 11.11 вакансия «Confidential»
# дала ключ «confidential» — под него подходит любой, кто скрыл своего
# работодателя, и приглашения ушли людям, не связанным с вакансией.
# Сверяем по началу слова: 08.12 «Confidentiel» (по-французски) прошёл
# мимо списка, и бот нашёл «сотрудников» среди тех, кто тоже скрыл
# работодателя. Ловит и confidencial, confidenziale, anonyme.
_COMPANY_PLACEHOLDERS = ("confiden", "undisclos", "anonym", "stealth",
                         "vertraulich", "riservat")

# Связки, на которых ключ компании не кончается (см. _company_key)
_KEY_LINKS = {"of", "and", "&", "al", "el", "for", "de", "the", "bin"}


def _company_words(company: str) -> list:
    """Слова названия без пояснений, артиклей и хвостов («Group», «LLC», «UAE»)."""
    name = _COMPANY_CUT.split((company or "").lower(), 1)[0]
    words = re.findall(r"[\w&.-]+", name)
    while words and words[0] in ("the", "a", "an"):
        words.pop(0)
    while words and (words[-1] in _COMPANY_STOPWORDS or not re.search(r"\w", words[-1])):
        words.pop()
    return words


def _company_key(company: str) -> str:
    """Опорная фраза названия компании для сверки с карточкой человека.

    Фраза — всё до первого значимого слова и ещё одно слово после него:
    «AD Ports Group» → «ad ports», «Trades App» → «trades app». Одно
    слово ловило чужих: под «trades» подошёл «Skilled Trades Recruiter»,
    под «robert» (Robert Walters) — любой Роберт, под «first» (First Abu
    Dhabi Bank) — рекрутер из «Talent First». «LanceSoft Middle East» —
    «lancesoft»: хвост вроде «Middle East» в карточке часто другой.

    Значимого слова нет или компания скрыта — пустая строка, и людей не
    ищем вовсе: из «UAE» выходил ключ «uae», из «Confidential» —
    «confidential», и под них подходит кто угодно.

    Фраза не кончается связкой: «University of Wollongong in Dubai» давал
    ключ «university of» (07.12), под него подходит сотрудник любого
    университета, а четыре поиска людей ушли впустую. Теперь —
    «university of wollongong», «roads and transport», «majid al futtaim».
    Если после связки слова нет, ключа нет.
    """
    all_words = re.findall(r"[\w&.-]+", (company or "").lower())
    if any(w.startswith(_COMPANY_PLACEHOLDERS) for w in all_words):
        return ""
    words = _company_words(company)
    # Те же слова, но с хвостом: в «University of Dubai» хвост «dubai»
    # срезан как место, а без него фраза кончилась бы на «of».
    full = re.findall(r"[\w&.-]+", _COMPANY_CUT.split((company or "").lower(), 1)[0])
    lead = full.index(words[0]) if words else 0
    for i, w in enumerate(words):
        # «e&» (бывший Etisalat) — короткое, но название
        if (len(w) >= 3 or "&" in w) and w not in _COMPANY_STOPWORDS:
            n = min(i + 2, len(words))
            while full[lead + n - 1] in _KEY_LINKS:
                if lead + n >= len(full):
                    return ""
                n += 1
            return " ".join(full[lead:lead + n])
    return ""


def _mentions_company(line: str, company: str) -> bool:
    """Есть ли в строке карточки название компании целыми словами.

    Если фраза — всё название («Analog», «Emirates»), следом не должно
    идти слово, делающее из неё другую компанию: «Analog Devices»,
    «Emirates NBD». «Etihad Airways», «LanceSoft Inc» — та же компания.

    Упоминание — ещё не место работы. 15.11 сверили адресатов старых
    писем с их профилями: из 97 тридцать в компании вакансии не работали.
    Отсюда два правила. Бывшее место («Ex-Agoda», «x-Kempinski») не
    считается. Название из одного слова считается, только когда перед ним
    «at» / «@» или оно стоит в заголовке отдельно: «Agoda | ex-Uber» — да,
    «Media buyer TikTok» и «Google Ads, Meta, TikTok» — нет.
    """
    key = _company_key(company)
    if not key:
        return False
    whole = key == " ".join(_company_words(company))
    pattern = r"(?<![\w&])" + r"\s+".join(map(re.escape, key.split())) + r"(?![\w&])"
    for m in re.finditer(pattern, line):
        # часть заголовка, в которой стоит название
        start = max(line.rfind(c, 0, m.start()) for c in _HEADLINE_CUT) + 1
        ends = [i for i in (line.find(c, m.end()) for c in _HEADLINE_CUT) if i >= 0]
        part = line[start:min(ends) if ends else len(line)]
        before = line[start:m.start()].rstrip()
        if _EX_MARK.search(before):
            continue                      # бывшее место работы
        if not whole:
            return True
        nxt = re.match(r"\s+([\w&][\w&.-]*)", line[m.end():])
        if nxt and nxt.group(1) not in _COMPANY_TAILS:
            continue                      # «Analog Devices» — другая компания
        if " " in key or _introduces_employer(before):
            return True
        # Название из одного слова («Visa», «TikTok») встречается и как
        # навык: «Media buyer TikTok», «Google Ads, Meta, TikTok, LinkedIn
        # Ads». Без «at»/«@» перед ним считаем только отдельно стоящее.
        if before and re.search(r"\w$", before):
            continue
        if part.count(",") >= 2:
            continue                      # перечень, а не «Title, Company»
        return True
    return False


def _introduces_employer(before: str) -> bool:
    """Кончается ли текст перед названием на «at» / «@» (и арабское «في»)."""
    return before.endswith("@") or bool(re.search(r"(?<![\w])(?:at|في)$", before))


# Город в конце названия («Cleveland Clinic Abu Dhabi», «Department of Energy
# Abu Dhabi») срезается как место и из ключа пропадает. Тогда ключ общий —
# «cleveland clinic», «department of energy», «new york» — и под него подходит
# сотрудник одноимённой организации в другой стране (12.12 для Department of
# Energy Abu Dhabi нашёлся «коллега» неизвестно откуда). Поэтому для таких
# компаний карточка человека должна быть из ОАЭ.
_GEO_TAIL_WORDS = {"abu", "dhabi", "dubai", "sharjah", "ajman", "uae"}


def _geo_tail(company: str) -> str:
    """Город или «uae» в конце названия компании; пусто, если его нет."""
    name = _COMPANY_CUT.split((company or "").lower(), 1)[0]
    full = re.findall(r"[\w&.-]+", name)
    i = len(full)
    while i > 0 and (full[i - 1] in _COMPANY_STOPWORDS or not re.search(r"\w", full[i - 1])):
        i -= 1
    return " ".join(w for w in full[i:] if w in _GEO_TAIL_WORDS)


def _card_in_uae(person: dict, geo: str) -> bool:
    raw = (person.get("raw") or "").lower()
    return (geo in raw or "united arab emirates" in raw
            or bool(re.search(r"(?<![\w])uae(?![\w])", raw)))


def _works_at(person: dict, company: str) -> bool:
    """Упоминает ли карточка человека компанию как ТЕКУЩЕЕ место.

    Параметр company= в поиске людей LinkedIn не фильтрует (проверено на
    трёх компаниях: компания упоминалась у 5 найденных из 15, остальные —
    рекрутеры откуда угодно, в том числе из своей сети). Поэтому сверяем
    сами по тексту карточки.

    Не считаем строки, где название ничего не говорит о работе человека:
    имя, «Past: …» (бывший сотрудник реферал не сделает), общих знакомых,
    выдержки из About/навыков. Местоположение вычищаем: иначе «emirates»
    и «united» совпадали с «United Arab Emirates» у любого жителя ОАЭ.
    """
    if not _company_key(company):
        return False
    geo = _geo_tail(company)
    if geo and not _card_in_uae(person, geo):
        return False
    name = (person.get("name") or "").strip().lower()
    lines = [l.strip().lower() for l in (person.get("raw") or "").split("\n")]
    lines = [l for l in lines if l]
    for i, line in enumerate(lines):
        if (name and (line == name or line.startswith(name + " "))) or (not name and i == 0):
            continue
        if line.startswith(_CARD_SKIP) or "mutual connection" in line:
            continue
        if _mentions_company(_CARD_GEO.sub(" ", line), company):
            return True
    return False


def find_company_contacts(page, job: dict, hr: bool = True) -> list:
    """
    Ищет через поиск людей:
    1. HR / Recruiter / Talent Acquisition в компании (1 человек)
    2. Коллегу того же профиля для реферала (1 человек)

    hr=False — только коллегу: рекрутеры вакансии уже есть на её странице,
    и второй кадровик не нужен.

    Компания проверяется по карточке (см. _works_at): раньше «HR компании»
    мог оказаться рекрутером откуда угодно, и просьба о реферале уходила
    человеку, который в этой компании не работает.

    Возвращает список [{name, url, role, contact_type}] до 2 человек.
    """
    company = job.get("company", "")
    job_title = job.get("title", "")
    if not company or company == "—":
        return []

    contacts, seen_urls = [], set()
    from urllib.parse import quote
    key = _company_key(company)
    if not key:
        print(f"   ⏭️  Компания «{company}» не определена — людей в ней не ищу")
        return []

    def search(keywords: str) -> list:
        """Люди по запросу, у которых компания подтверждена карточкой."""
        global _people_searches
        _people_searches += 1
        # Компанию кладём прямо в запрос: так среди выдачи её сотрудников
        # больше (7 из 15 против 5 из 15 с company=), а отсев — по карточке.
        url = (f"https://www.linkedin.com/search/results/people/"
               f"?keywords={quote(keywords)}")
        page.goto(url, wait_until="domcontentloaded", timeout=15000)
        human_delay(2.5, 3.5)
        # Раньше здесь возвращался пустой список — и вакансия записывалась
        # как «без контактов», хотя людей просто не показали.
        check_session(page)
        page.evaluate("window.scrollBy(0, 600)")
        human_delay(1.5, 2.0)
        people = _extract_people_from_search(page) or []
        confirmed = [p for p in people if _works_at(p, company)]
        print(f"   🔍 [{keywords}] найдено: {len(people)}, в компании: {len(confirmed)}")
        return confirmed

    def add(p: dict, role_default: str, contact_type: str) -> bool:
        if p["url"] in seen_urls:
            return False
        seen_urls.add(p["url"])
        name = clean_full_name(p["name"]) or p["name"]
        contacts.append({"name": name, "url": p["url"],
                         "role": p.get("role") or role_default,
                         "contact_type": contact_type})
        who = "HR найден" if contact_type == "hr" else "Реферал найден"
        print(f"   👤 {who}: {name} ({p.get('role', '')})")
        return True

    # --- Шаг 1: HR в компании ---
    for keyword in (["Recruiter", "Talent Acquisition", "HR Manager"] if hr else []):
        if len(contacts) >= 1:
            break
        try:
            for p in search(f"{keyword} {key}"):
                if add(p, keyword, "hr"):
                    break
        except Exception as e:
            print(f"   ⚠️ Поиск HR ошибка: {e}")

    # --- Шаг 2: коллега того же профиля (реферал) ---
    if len(contacts) < 2 and job_title:
        try:
            # Только слова: "Business Analyst - instashop" давал запрос с
            # дефисом, и поиск возвращал ноль.
            title_words = " ".join(re.findall(r"[A-Za-z]+", job_title)[:3])
            people = search(f"{title_words} {key}")

            # Реферал просим у КОЛЛЕГИ-РОВНИ той же специальности: письмо
            # "передайте мой профиль" от незнакомца руководителю почти всегда
            # уходит в никуда, а равный по уровню коллега реально может
            # передать. Сначала ищем точное совпадение по профилю, и только
            # если таких нет — берём любого не-руководителя.
            def _headline(person):
                return f"{person.get('raw', '')} {person.get('role', '')}"

            direction = job.get("direction", "ba")
            peers = [p for p in people
                     if is_peer_level(_headline(p))
                     and matches_peer_profile(_headline(p), direction)]
            fallback = [p for p in people if is_peer_level(_headline(p))]
            skipped = len(people) - len(fallback)
            if skipped:
                print(f"   ⏭️  Отсеяно руководителей: {skipped}")
            if not peers and fallback:
                print(f"   ℹ️  Коллег того же профиля нет — беру ближайшего не-руководителя")
            for p in (peers or fallback):
                if add(p, job_title, "referral"):
                    break
        except Exception as e:
            print(f"   ⚠️ Поиск реферала ошибка: {e}")

    return contacts


def collect_all_jobs(page, max_per_query: int = 15) -> list:
    all_jobs = []
    seen = set()
    for query in SEARCH_QUERIES:
        for location in SEARCH_LOCATIONS:
            jobs = search_jobs(page, query, location, max_results=max_per_query)
            before = len(all_jobs)
            for j in jobs:
                if j["url"] not in seen:
                    seen.add(j["url"])
                    all_jobs.append(j)
            # Польза запроса видна только так: сколько он принёс того, чего
            # не дали предыдущие. По этим строкам решают, какой запрос лишний.
            if jobs:
                print(f"   из них не встречались в запросах выше: {len(all_jobs) - before}")
            human_delay(2, 4)
    print(f"\n📦 Всего уникальных вакансий: {len(all_jobs)}")
    return all_jobs


def get_browser_context(playwright):
    browser = playwright.chromium.launch(
        headless=False,
        args=["--start-maximized", "--disable-blink-features=AutomationControlled"],
        slow_mo=50,
    )
    # User-agent с версией РЕАЛЬНОГО Chromium: зашитый "Chrome/122" при
    # движке другой версии — заметный признак автоматизации.
    major = (browser.version or "").split(".")[0] or "131"
    context = browser.new_context(
        viewport={"width": 1440, "height": 900},
        user_agent=("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                    f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"),
        locale="en-US",
    )
    # Без обработчика нативный JS-диалог (confirm/beforeunload — LinkedIn
    # показывает "покинуть страницу с несохранёнными изменениями?", если мы
    # оставили открытой недописанную форму) вешает Playwright НАВСЕГДА: ни
    # один page.goto/timeout это не прерывает. Уже приводило к зависанию
    # бота на 10+ минут без единой строки в логе. accept() пускает переход
    # дальше вместо того чтобы виснуть в ожидании ответа на диалог.
    context.on("page", lambda p: p.on("dialog", lambda d: d.accept()))
    return browser, context
