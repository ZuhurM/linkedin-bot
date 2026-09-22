"""Тесты разбора страниц LinkedIn на поддельной разметке (headless Chromium).

Запуск:  python -m unittest discover -s tests -v

Сети не нужно: страницы собираются через set_content. Проверяется то, что
на живом LinkedIn уже приводило к ошибкам: чья ссылка приглашения, чьё меню
More открывается, есть ли поле ввода письма.
"""
import sys
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
