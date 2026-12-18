"""Тесты разбора страниц LinkedIn на поддельной разметке (headless Chromium).

Запуск:  python -m unittest discover -s tests -v

Сети не нужно: страницы собираются через set_content. Проверяется то, что
на живом LinkedIn уже приводило к ошибкам: чья ссылка приглашения, чьё меню
More открывается, есть ли поле ввода письма.
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from playwright.sync_api import sync_playwright   # noqa: E402
import linkedin_sender as ls                      # noqa: E402
import linkedin_search as lsr                     # noqa: E402

OWNER = "https://www.linkedin.com/in/jane-roe/"

# Владелец — Jane Roe, кнопки шапки Follow + Message + More (Connect в меню).
# Ниже — сайдбар «Вы можете быть знакомы» со своей ссылкой приглашения и
# своей кнопкой More. Меню создаётся по клику, как у LinkedIn.
PROFILE = """
<main>
  <section style="height:400px">
    <h2>Jane Roe</h2>
    <div style="margin-top:150px">
      <button>Follow</button>
      <a href="/messaging/compose/?recipient=ACoAAjane">Message</a>
      <button id="owner-more" aria-label="More" onclick="openMenu('jane-roe')">More</button>
    </div>
  </section>
  <div style="height:1500px"></div>
  <section>
    <h3>People you may know</h3>
    <a href="/preload/custom-invite/?vanityName=john-doe" aria-label="Invite John Doe to connect">Connect</a>
    <button aria-label="More" onclick="openMenu('john-doe')">More</button>
  </section>
</main>
<script>
function openMenu(v) {
  var m = document.createElement('div');
  m.setAttribute('role', 'menu');
  m.innerHTML = '<a role="menuitem" href="/preload/custom-invite/?vanityName=' + v + '">Connect</a>';
  document.body.appendChild(m);
}
</script>
"""


class _Browser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def setUp(self):
        self.page = self.browser.new_page(viewport={"width": 1280, "height": 900})

    def tearDown(self):
        self.page.close()


class InviteLink(_Browser):
    def test_sidebar_link_is_not_owners(self):
        self.page.set_content(PROFILE)
        # на странице есть custom-invite, но чужой — брать нельзя
        self.assertEqual(ls._invite_url(self.page, OWNER), "")

    def test_owner_more_menu_gives_owner_link(self):
        self.page.set_content(PROFILE)
        self.assertTrue(ls._open_owner_more_menu(self.page))
        url = ls._invite_url(self.page, OWNER)
        self.assertIn("vanityName=jane-roe", url)

    def test_far_more_button_is_not_opened(self):
        # у владельца More нет — сайдбарную (в 1500+ px от имени) не трогаем
        self.page.set_content(PROFILE)
        self.page.evaluate("document.getElementById('owner-more').remove()")
        self.assertFalse(ls._open_owner_more_menu(self.page))
        self.assertEqual(ls._invite_url(self.page, OWNER), "")
        self.assertEqual(self.page.evaluate("document.querySelectorAll('[role=menu]').length"), 0)

    def test_foreign_menu_link_is_rejected(self):
        # даже если открылось чужое меню, ссылка с чужим vanityName не проходит
        self.page.set_content(PROFILE)
        self.page.evaluate("openMenu('john-doe')")
        self.assertEqual(ls._invite_url(self.page, OWNER), "")


class SearchCards(_Browser):
    """Карточки выдачи: id вакансии из нового UI (04.11)."""

    def test_new_ui_card_id_from_componentkey(self):
        # как у LinkedIn с 04.11: div[role=button] без ссылки на вакансию,
        # id — только в атрибуте componentkey
        card = ('<div role="button" style="width:447px;height:90px;margin-left:150px">'
                '<div componentkey="job-card-component-ref-4483599041">'
                '<p>Business Analyst (Verified job)</p><p>Business Analyst</p><p>Nortal</p>'
                '<p>Dubai, United Arab Emirates (On-site)</p><p>Posted 1 week ago</p></div></div>')
        self.page.set_content(card)
        cards = self.page.evaluate(lsr._EXTRACT_CARDS_JS, "Dubai")
        self.assertEqual(cards, [{"id": "4483599041", "title": "Business Analyst",
                                  "company": "Nortal",
                                  "location": "Dubai, United Arab Emirates (On-site)"}])

    def test_classic_ui_card_still_works(self):
        self.page.set_content('<ul><li><a href="/jobs/view/4469113803/">Business Analyst</a>'
                              '<div>Acme</div><div>Dubai (Hybrid)</div></li></ul>')
        cards = self.page.evaluate(lsr._EXTRACT_CARDS_JS, "Dubai")
        self.assertEqual([c["id"] for c in cards], ["4469113803"])


JOB_PAGE = """<html><head><title>Project Manager UAE Hybrid | Fimple | LinkedIn</title></head>
<body><main><h1>Project Manager UAE Hybrid</h1><a href="/company/fimple/">Fimple</a>
<section id="job-details">About the job We are hiring a Project Manager.</section></main></body></html>"""


class JobPageCompany(_Browser):
    """Компания — со страницы вакансии, а не из карточки выдачи (04.11)."""

    def test_company_from_page(self):
        self.page.set_content(JOB_PAGE)
        self.assertEqual(self.page.evaluate(lsr._JOB_COMPANY_JS), "Fimple")

    def test_company_name_with_separator(self):
        # 05.11: разделитель в самом названии — по заголовку вышло бы
        # «Connecting top talent…», ссылка даёт имя целиком
        name = "Jex Recruitment | Connecting top talent with leading companies"
        self.page.set_content(f"<title>Senior Business Analyst | {name} | LinkedIn</title><main>"
                              f'<a href="/company/jex/"><img alt=""></a>'
                              f'<a href="/company/jex/"><div>{name}</div><div>5,000 followers</div></a>'
                              "</main>")
        self.assertEqual(self.page.evaluate(lsr._JOB_COMPANY_JS), name)
        self.assertEqual(lsr._company_key(name), "jex recruitment")

    def test_company_from_title_when_no_link(self):
        self.page.set_content("<title>Business Analyst | Nortal | LinkedIn</title><main></main>")
        self.assertEqual(self.page.evaluate(lsr._JOB_COMPANY_JS), "Nortal")

    def test_company_link_when_title_has_none(self):
        # как на странице: имя и подписчики — отдельными блоками внутри ссылки
        self.page.set_content('<title>Jobs | LinkedIn</title><main><a href="/company/nortal/">'
                              '<div>Nortal</div><div>102,616 followers</div></a></main>')
        self.assertEqual(self.page.evaluate(lsr._JOB_COMPANY_JS), "Nortal")

    @mock.patch.object(lsr, "human_delay", lambda *_: None)
    def test_page_company_replaces_garbled_card(self):
        url = "https://www.linkedin.com/jobs/view/4478520366/"
        self.page.route(url, lambda route: route.fulfill(body=JOB_PAGE, content_type="text/html"))
        job = {"url": url, "title": "Project Manager", "company": "UAE"}
        with mock.patch("sys.stdout", new=__import__("io").StringIO()):
            self.assertTrue(lsr.load_job_page(self.page, job))
        self.assertEqual(job["company"], "Fimple")


GUEST_NAV = ('<header><nav><a href="https://www.linkedin.com/jobs/search">Jobs</a>'
             '<a href="https://www.linkedin.com/signup/cold-join?source=jobs">Join now</a>'
             '<a href="https://www.linkedin.com/login?fromSignIn=true">Sign in</a></nav></header>')
MEMBER_NAV = ('<header><nav><a href="https://www.linkedin.com/mynetwork/">My Network</a>'
              '<a href="https://www.linkedin.com/messaging/">Messaging</a>'
              '<a href="https://www.linkedin.com/notifications/">Notifications</a></nav></header>')
# 16.11: так вакансия Landmark Group открылась после обрыва сессии
GUEST_JOB = ("<html><head><title>Product Analyst | Careers | LinkedIn</title></head><body>"
             + GUEST_NAV + "<main><h1>Product Analyst</h1><section>LinkedIn is the world's "
             "largest professional network. Sign in to see who you already know.</section>"
             "</main></body></html>")


class SignedOut(_Browser):
    """Страница, показанная гостю, — та же потеря сессии, что и стена входа."""

    def test_guest_page_stops_the_run(self):
        self.page.set_content(GUEST_JOB)
        self.assertTrue(lsr._signed_out(self.page))
        with self.assertRaises(lsr.SessionLost):
            lsr.check_session(self.page)

    def test_sign_in_form_alone_is_enough(self):
        self.page.set_content('<main><form><input name="session_key">'
                              '<input name="session_password" type="password"></form></main>')
        self.assertTrue(lsr._signed_out(self.page))

    def test_country_subdomain_counts(self):
        self.page.set_content('<nav><a href="https://ae.linkedin.com/login">Sign in</a></nav>')
        self.assertTrue(lsr._signed_out(self.page))

    def test_member_pages_pass(self):
        pages = {
            "обычная страница участника": MEMBER_NAV + "<main><h1>Business Analyst</h1></main>",
            # ссылка на вход в тексте чужой вакансии — не повод останавливаться
            "ссылка на вход в описании": MEMBER_NAV + '<main><a href="https://www.linkedin.com/'
                                         'login">apply here</a></main>',
            "страница без меню и без входа": JOB_PAGE,
            "профиль с login в адресе": '<main><a href="https://www.linkedin.com/in/loginova-test/">'
                                        "Ivan</a></main>",
            "чужой сайт со страницей входа": '<main><a href="https://example.com/login">x</a></main>',
        }
        for name, html in pages.items():
            self.page.set_content(html)
            self.assertFalse(lsr._signed_out(self.page), name)
            lsr.check_session(self.page)

    @mock.patch.object(lsr, "human_delay", lambda *_: None)
    def test_guest_job_page_is_not_read(self):
        url = "https://www.linkedin.com/jobs/view/4484373049/"
        self.page.route("**/*", lambda route: route.abort())
        self.page.route(url, lambda route: route.fulfill(body=GUEST_JOB, content_type="text/html"))
        job = {"url": url, "title": "Product Analyst", "company": "Landmark Group"}
        with mock.patch("sys.stdout", new=__import__("io").StringIO()):
            with self.assertRaises(lsr.SessionLost):
                lsr.load_job_page(self.page, job)
        # ни «Careers» вместо компании, ни чужого текста вместо описания
        self.assertEqual(job, {"url": url, "title": "Product Analyst", "company": "Landmark Group"})

    @mock.patch.object(lsr, "human_delay", lambda *_: None)
    def test_another_page_instead_of_the_job_is_not_read(self):
        # LinkedIn увёл с адреса вакансии на общий раздел вакансий. Адрес
        # меняем на самой странице: серверное перенаправление Playwright не
        # перехватывает, и тест ушёл бы в настоящую сеть.
        url = "https://www.linkedin.com/jobs/view/4484373049/"
        self.page.route("**/*", lambda route: route.abort())
        self.page.route(url, lambda route: route.fulfill(
            body="<title>Jobs | Acme | LinkedIn</title>"
                 "<script>history.replaceState(null, '', '/jobs/')</script>" + MEMBER_NAV
                 + "<main><section>Jobs you may be interested in</section></main>",
            content_type="text/html"))
        job = {"url": url, "title": "Product Analyst", "company": "Landmark Group"}
        out = __import__("io").StringIO()
        with mock.patch("sys.stdout", new=out):
            self.assertFalse(lsr.load_job_page(self.page, job))
        self.assertEqual(self.page.url, "https://www.linkedin.com/jobs/")
        self.assertIn("Вместо вакансии открылась другая страница", out.getvalue())
        self.assertEqual(job, {"url": url, "title": "Product Analyst", "company": "Landmark Group"})


class JobClosed(_Browser):
    def test_closed(self):
        self.page.set_content("<main><h1>Business Analyst - instashop</h1>"
                              "<span>No longer accepting applications</span></main>")
        self.assertTrue(self.page.evaluate(lsr._JOB_CLOSED_JS))

    def test_open(self):
        self.page.set_content("<main><h1>Business Analyst</h1><button>Easy Apply</button></main>")
        self.assertFalse(self.page.evaluate(lsr._JOB_CLOSED_JS))

    def test_phrase_outside_main_is_ignored(self):
        # закрыта похожая вакансия в боковой колонке, а не эта
        self.page.set_content("<main><h1>Business Analyst</h1></main>"
                              "<aside>Other job · No longer accepting applications</aside>")
        self.assertFalse(self.page.evaluate(lsr._JOB_CLOSED_JS))


class Composer(_Browser):
    def test_no_editor(self):
        # страница переписки с не-контактом: только глобальный поиск
        self.page.set_content('<header><input role="combobox" aria-label="Search"></header>'
                              '<main>Jobs Unread Connections InMail Starred</main>')
        self.assertFalse(ls._wait_composer(self.page, wait_s=1))

    def test_editor_present(self):
        self.page.set_content('<main><div class="msg-form__contenteditable" '
                              'contenteditable="true" role="textbox"></div></main>')
        self.assertTrue(ls._wait_composer(self.page, wait_s=1))


class SendOutcome(_Browser):
    """Что стало с письмом после Send. Раньше пропавшее поле давало 0 знаков
    и записывалось как отправленное письмо."""
    LETTER = "Hi Jane,\nI saw the Business Analyst role at Acme and would love to talk."
    EDITOR = ('<div class="msg-form__contenteditable" contenteditable="true" '
              'role="textbox">{}</div>')
    THREAD = ('<ul class="msg-s-message-list"><li class="msg-s-event-listitem__body">'
              '{}</li></ul>')

    def outcome(self, html):
        self.page.set_content(f"<main>{html}</main>")
        return ls._send_outcome(self.page, self.page.main_frame, self.LETTER,
                                tries=2, pause=0.05)[0]

    def test_empty_editor_means_sent(self):
        self.assertEqual(self.outcome(self.EDITOR.format("")), "sent")

    def test_text_left_in_editor_means_not_sent(self):
        self.assertEqual(self.outcome(self.EDITOR.format(self.LETTER)), "left")
        # даже если такое же письмо уже есть в треде (прошлое)
        self.assertEqual(self.outcome(self.THREAD.format(self.LETTER)
                                      + self.EDITOR.format(self.LETTER)), "left")

    def test_vanished_editor_is_not_success(self):
        self.assertEqual(self.outcome("<p>Something went wrong</p>"), "unknown")
        # в треде чужое письмо — тоже не подтверждение
        self.assertEqual(self.outcome(self.THREAD.format("Thanks, talk soon")), "unknown")

    def test_vanished_editor_but_letter_in_thread_means_sent(self):
        # LinkedIn ушёл с compose на тред: поля ещё нет, письмо уже видно
        self.assertEqual(self.outcome(self.THREAD.format(self.LETTER.replace("\n", "<br>"))),
                         "sent")


def _sent_page(total: int, load_up_to: int, counter: str = "People ({total})") -> str:
    """Страница отправленных приглашений: по 10 карточек, догрузка прокруткой
    внутри <main>, как у LinkedIn 07.10. Плюс реклама со ссылкой на профиль.
    counter — вид счётчика: «People (55)» до 05.11, «People 72» после."""
    return f"""
<main style="height:400px; overflow-y:scroll">
  <h2>Manage invitations</h2><button>{counter.format(total=total)}</button>
  <p>Passionate about people-first hiring</p>
  <div id="list"></div>
  <div class="ad"><a href="/in/promoted-person/">Promoted</a></div>
</main>
<script>
let n = 0;
function add(k) {{
  const list = document.getElementById('list');
  for (let i = 0; i < k && n < {load_up_to}; i++, n++) {{
    const d = document.createElement('div');
    d.style.height = '120px';
    d.innerHTML = '<div><a href="/in/person-' + n + '/">Person ' + n + '</a>'
                + '<p>Recruiter</p><span>Sent 2 days ago</span></div><button>Withdraw</button>';
    list.appendChild(d);
  }}
}}
add(10);
document.querySelector('main').addEventListener('scroll', () => {{
  const m = document.querySelector('main');
  if (m.scrollTop + m.clientHeight >= m.scrollHeight - 50) add(10);
}});
</script>"""


@mock.patch.object(ls, "human_delay", lambda *_: __import__("time").sleep(0.3))
class SentInvitations(_Browser):
    def test_whole_list_is_collected_by_scrolling(self):
        self.page.set_content(_sent_page(total=25, load_up_to=25))
        got = ls._collect_pending(self.page)
        self.assertTrue(got.ok)
        self.assertEqual(got.slugs, {f"person-{n}" for n in range(25)})   # без рекламы
        self.assertIn("https://www.linkedin.com/in/Person-7/?trk=x", got)
        self.assertNotIn("https://www.linkedin.com/in/someone-else/", got)

    def test_counter_without_brackets(self):
        # с 05.11 счётчик выглядит как «People 72» — без скобок
        self.page.set_content(_sent_page(total=25, load_up_to=25, counter="People {total}"))
        got = ls._collect_pending(self.page)
        self.assertEqual(got.total, 25)
        self.assertTrue(got.ok)

    def test_short_list_is_not_trusted(self):
        # счётчик говорит 12, а догружается только 10 — отсутствию не верим
        self.page.set_content(_sent_page(total=12, load_up_to=10))
        got = ls._collect_pending(self.page)
        self.assertFalse(got.ok)
        self.assertEqual(len(got), 10)


def _messaging_page(rows):
    """Список переписок: скроллящийся блок со строками, как у LinkedIn 15.11."""
    def li(lines):
        return "<li>" + "".join(f"<div>{line}</div>" for line in lines) + "</li>"
    tail = [". Press return to go to conversation details",
            "Open the options list in your conversation with them"]
    return ('<nav><ul><li>Home</li><li>Jobs</li></ul></nav>'
            '<div style="height:150px; overflow-y:auto"><ul>'
            + "".join(li(r + tail) for r in rows) + "</ul></div>")


class ConversationList(_Browser):
    ROWS = [
        ["Faisal Ali", "Nov 13", "Nov 13", "You sent an attachment"],
        ["Status is reachable", "Giorgi Beridze", "Jan 20, 2024", "Jan 20, 2024",
         "You: Absolutely!"],
        ["Neel Bose", "Sep 6", "Sep 6", "Neel: Hi"],
        ["Status is online", "Vikram Rao", "3:22 PM", "3:22 PM", "Vikram: Oh ok",
         ". Active conversation"],
    ]

    def read(self, rows):
        self.page.set_content(_messaging_page(rows))
        box = self.page.evaluate_handle(ls._FIND_CONVERSATION_BOX_JS)
        self.assertIsNotNone(box.as_element())
        return {r["name"]: ls._row_preview(r["lines"]) for r in box.evaluate(ls._READ_ROWS_JS)}

    def test_rows_and_last_messages(self):
        self.assertEqual(self.read(self.ROWS), {
            "Faisal Ali": "You sent an attachment",
            # до 15.11 строки с годом в дате диалогами не считались — 71 из 563
            "Giorgi Beridze": "You: Absolutely!",
            "Neel Bose": "Neel: Hi",
            "Vikram Rao": "Vikram: Oh ok",
        })

    def test_list_of_old_conversations_is_found(self):
        # все переписки прошлых лет: контейнер опознаётся и по датам с годом
        old = [[f"Old Friend{n}", "Mar 3, 2025", "Mar 3, 2025", "You: Hello"] for n in range(6)]
        self.assertEqual(len(self.read(old)), 6)


COMPOSER = ('<main><div class="msg-form__contenteditable" '
            'contenteditable="true" role="textbox"></div></main>')

LETTER = ("Hi Jane,\n\nI came across the Business Analyst role and would like to apply.\n\n"
          "Thank you,\nZukhur")


class _PastingKeyboard:
    """Клавиатура, у которой Cmd+V вставляет то, что лежит «в буфере».

    Настоящий системный буфер в тестах не трогаем, а в headless Chromium
    Cmd+V всё равно ничего не вставляет — поэтому вставку делаем сами.
    """

    def __init__(self, page, clipboard: str):
        self.page, self.clipboard = page, clipboard

    def press(self, key):
        if key == "Meta+v":
            if self.clipboard:
                self.page.evaluate("t => document.execCommand('insertText', false, t)",
                                   self.clipboard)
        else:
            self.page.keyboard.press(key)


class _PageWithClipboard:
    def __init__(self, page, clipboard):
        self.keyboard = _PastingKeyboard(page, clipboard)


@mock.patch.object(ls, "copy_to_clipboard", lambda *_: None)
@mock.patch.object(ls, "_clipboard_read", lambda: "")
@mock.patch.object(ls.time, "sleep", lambda *_: None)
class PasteCheck(_Browser):
    @staticmethod
    def _squash(s):
        return "".join((s or "").split())

    def _insert(self, clipboard):
        self.page.set_content(COMPOSER)
        ok = ls.insert_text_in_frame(self.page.main_frame, LETTER,
                                     _PageWithClipboard(self.page, clipboard))
        text = self.page.evaluate(
            "document.querySelector('.msg-form__contenteditable').textContent")
        return ok, self._squash(text)

    def test_letter_pasted(self):
        ok, text = self._insert(LETTER)
        self.assertTrue(ok)
        self.assertEqual(text, self._squash(LETTER))

    def test_foreign_clipboard_is_not_sent_and_is_wiped(self):
        # пользователь успел скопировать пароль между pbcopy и Cmd+V
        ok, text = self._insert("correct-horse-battery-staple")
        self.assertFalse(ok)
        self.assertEqual(text, "")      # в поле ничего не осталось

    def test_empty_clipboard_falls_back_to_direct_insert(self):
        ok, text = self._insert("")
        self.assertTrue(ok)
        self.assertEqual(text, self._squash(LETTER))


class Snapshots(_Browser):
    """HTML страницы в момент отказа проверки — чтобы разбирать настоящую
    разметку LinkedIn офлайн, без лишних заходов на сайт."""

    def setUp(self):
        super().setUp()
        import tempfile
        import snapshots
        self.snap = snapshots
        self.dir = Path(tempfile.mkdtemp())
        patcher = mock.patch.object(snapshots, "SNAPSHOTS_DIR", self.dir)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_page_and_frames_are_saved_with_reason(self):
        self.page.set_content('<main><div class="msg-form__contenteditable">поле</div>'
                              '<iframe srcdoc="<p>внутри фрейма</p>"></iframe></main>')
        self.page.wait_for_timeout(200)
        path = self.snap.save_snapshot(self.page, "Отправка не подтверждена: поле исчезло")
        text = Path(path).read_text(encoding="utf-8")
        self.assertIn("msg-form__contenteditable", text)
        self.assertIn("внутри фрейма", text)
        self.assertIn("Отправка не подтверждена", text)        # причина в шапке файла
        self.assertTrue(Path(path).name.endswith(".html"))
        self.assertEqual(Path(path).parent, self.dir)

    def test_only_the_newest_are_kept(self):
        self.page.set_content("<main>x</main>")
        with mock.patch.object(self.snap, "SNAPSHOTS_KEEP", 3):
            paths = [self.snap.save_snapshot(self.page, f"отказ {n}") for n in range(5)]
        left = sorted(p.name for p in self.dir.glob("*.html"))
        self.assertEqual(len(left), 3)
        self.assertEqual(left, sorted(Path(p).name for p in paths[-3:]))

    def test_prune_touches_only_its_own_files(self):
        # ревью 19.12: в общей папке чистка стёрла бы чужие .html
        (self.dir / "harness.html").write_text("чужой файл", encoding="utf-8")
        self.page.set_content("<main>x</main>")
        with mock.patch.object(self.snap, "SNAPSHOTS_KEEP", 1):
            for n in range(3):
                self.snap.save_snapshot(self.page, f"отказ {n}")
        self.assertTrue((self.dir / "harness.html").exists())
        self.assertEqual(len(list(self.dir.glob("*.html"))), 2)

    def test_broken_page_never_breaks_the_run(self):
        broken = mock.Mock()
        broken.content.side_effect = RuntimeError("Target closed")
        self.assertIsNone(self.snap.save_snapshot(broken, "сбой"))


if __name__ == "__main__":
    unittest.main()
