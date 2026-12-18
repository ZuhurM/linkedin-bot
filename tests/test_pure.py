"""Тесты чистой логики — без браузера и без сети.

Запуск:  python -m unittest discover -s tests -v

Покрыто то, на чём бот уже ошибался: сверка имён и адресатов, компания по
карточке, стоп-лист, чистка имён, фильтр направления, миграция лога,
очередь на дожим, память вакансий.
"""
import contextlib
import csv
import io
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import logger                                   # noqa: E402
import linkedin_sender as ls                    # noqa: E402
import linkedin_search as lsr                   # noqa: E402
from message_gen import clean_full_name, first_name_of   # noqa: E402
from config import (matches_direction, is_peer_level, matches_peer_profile,   # noqa: E402
                    is_below_level, is_title_mismatch)


class _FrameStub:
    """Подменяет фрейм чата: отдаёт заранее заданный текст шапки."""

    def __init__(self, text, links=(), composers=1, overlay=False, target=True):
        self._d = {"links": list(links), "text": text}
        self._audit = {"n": composers, "target": target, "overlay": overlay}

    def evaluate(self, script="", *_):
        if "composer-audit" in script:
            return self._audit
        return self._d


class NameMatching(unittest.TestCase):
    def test_norm_name(self):
        self.assertEqual(ls._norm_name("  Ahmad Bilal Tariq - PMP, CSM "),
                         "ahmad bilal tariq - pmp csm")
        self.assertEqual(ls._norm_name(""), "")

    def test_same_person(self):
        self.assertTrue(ls._same_person("Mei Ho", "Mei Ho"))
        self.assertTrue(ls._same_person("Karim Nasser", "Karim Nasser, CBAP"))
        self.assertFalse(ls._same_person("Nora Salem", "Karim Nasser"))
        self.assertFalse(ls._same_person("", "Karim Nasser"))
        self.assertFalse(ls._same_person("Nora Salem", ""))
        # 21.09: сокращённое имя с должностью внутри — тот же человек
        self.assertTrue(ls._same_person(
            "Talia (Business I IT Recruiter/HR /Talanted Sourser) Petrenko",
            "Natalia Petrenko"))
        # одна фамилия, разные имена — разные люди
        self.assertFalse(ls._same_person("Imran Khan", "Mohammed Khan"))
        # вхождение по словам, а не подстрокой
        self.assertFalse(ls._same_person("Sara Ali", "Sara Alina"))

    def test_invite_recipient_regex(self):
        text = ("Add a note to your invitation?\n\nPersonalize your invitation to "
                "Nora Salem by adding a note. LinkedIn members are more likely...")
        self.assertEqual(ls._INVITE_RECIPIENT_RE.search(text).group(1), "Nora Salem")

    def test_chat_header_needs_first_and_last_name(self):
        def belongs(target, header):
            return ls._chat_belongs_to(_FrameStub(header),
                                       "https://www.linkedin.com/in/x-y/", target)[0]
        self.assertFalse(belongs("Ali Nasser", "chat with Ali Mohammed · 2nd"))
        self.assertTrue(belongs("Ali Nasser", "Ali Nasser · Talent Partner"))
        self.assertFalse(belongs("Ana", "Svetlana Orlova · HR"))
        self.assertTrue(belongs("Sharmila", "Sharmila · Recruiter"))
        # подстрока внутри слова не считается: 'rahman' в 'abdulrahman'
        self.assertFalse(belongs("Abdulrahman Rahman", "Abdulrahman Ali · Analyst"))
        self.assertTrue(belongs("Abdulrahman Rahman", "Abdulrahman Rahman · Analyst"))

    def test_chat_confirmed_by_urn_in_url(self):
        class PageStub:
            url = "https://www.linkedin.com/messaging/compose/?recipient=ACoAAabc"
        ok, why = ls._chat_belongs_to(_FrameStub("x"), "https://www.linkedin.com/in/x/",
                                      "X", page=PageStub(), target_urns={"ACoAAabc"})
        self.assertTrue(ok)
        ok, why = ls._chat_belongs_to(_FrameStub("x"), "https://www.linkedin.com/in/x/",
                                      "X", page=PageStub(), target_urns={"ACoAAother"})
        self.assertFalse(ok)

    def test_urn_match_is_not_enough_without_own_composer(self):
        """URN треда совпал, но текст лёг бы в чужое поле — не отправляем."""
        url = "https://www.linkedin.com/messaging/compose/?recipient=ACoAAabc"

        class PageStub:
            def __init__(self, frames=()):
                self.url = url
                self.frames = list(frames)

        def check(frame, page):
            return ls._chat_belongs_to(frame, "https://www.linkedin.com/in/x/", "X",
                                       page=page, target_urns={"ACoAAabc"})

        # поле, куда ляжет текст, — из оверлея незакрытого чужого чата
        ok, why = check(_FrameStub("x", overlay=True), PageStub())
        self.assertFalse(ok)
        self.assertIn("оверлея", why)
        # два поля ввода в одном фрейме: свой тред и чужой чат
        ok, _ = check(_FrameStub("x", composers=2), PageStub())
        self.assertFalse(ok)
        # чужой чат с полем ввода в соседнем фрейме
        main, other = _FrameStub("x"), _FrameStub("y")
        ok, why = check(main, PageStub([main, other]))
        self.assertFalse(ok)
        self.assertIn("2 полей", why)
        # поля нет вовсе
        ok, _ = check(_FrameStub("x", composers=0, target=False), PageStub())
        self.assertFalse(ok)
        # фрейм не ответил на проверку — не рискуем
        class Broken(_FrameStub):
            def evaluate(self, script="", *_):
                if "composer-audit" in script:
                    raise RuntimeError("detached")
                return self._d
        ok, _ = check(Broken("x"), PageStub())
        self.assertFalse(ok)
        # единственное поле в треде адресата — отправка разрешена
        main = _FrameStub("x")
        ok, _ = check(main, PageStub([main]))
        self.assertTrue(ok)


class KnownConversationsTest(unittest.TestCase):
    def test_unknown_list_means_already_contacted(self):
        bad = ls.KnownConversations(ok=False)
        self.assertTrue(ls.already_in_conversations("Anyone", bad))

    def test_lookup(self):
        good = ls.KnownConversations(names={"anika rao", "farah qureshi"}, ok=True)
        self.assertTrue(ls.already_in_conversations("Anika Rao", good))
        self.assertTrue(ls.already_in_conversations("Anika Rao, CBAP", good))
        self.assertFalse(ls.already_in_conversations("John Doe", good))
        self.assertTrue(ls.already_in_conversations("", good))

    def test_lookup_by_whole_words(self):
        known = ls.KnownConversations(
            names={"wali khan", "james", "ravi raman", "ahmed saleh",
                   "sharmila", "maria lopez cbap"}, ok=True)
        seen = lambda name: ls.already_in_conversations(name, known)
        # подстрока внутри слова и одно короткое имя — не та переписка
        self.assertFalse(seen("Ali Khan"))
        self.assertFalse(seen("James Carter"))
        self.assertFalse(seen("Maria Lopez-Garcia"))
        # титул, сертификат, инициал вместо фамилии — та же переписка
        self.assertTrue(seen("Dr. Ahmed Saleh"))
        self.assertTrue(seen("Maria Lopez"))
        self.assertTrue(seen("Ravi R."))
        # человек с одним именем: поиск дописал местоимения
        self.assertTrue(seen("Sharmila (She/Her)"))
        # чужая фамилия при том же имени и инициале — не та
        self.assertFalse(seen("Ravi K."))


class Replies(unittest.TestCase):
    """Ответы на письма — по последнему сообщению диалога в списке переписок."""

    TAIL = [". Press return to go to conversation details",
            "Open the options list in your conversation with Jane Roe"]

    def test_row_preview(self):
        # формы строк списка на 15.11 (563 из 563)
        rows = {
            "You sent an attachment": ["Jane Roe", "Nov 13", "Nov 13", "You sent an attachment"],
            "You: Thanks Jane": ["Status is reachable", "Jane Roe", "Jul 31, 2024",
                                 "Jul 31, 2024", "You: Thanks Jane"],
            "Jane: Hi": ["Status is online", "Jane Roe", "3:22 PM", "3:22 PM", "Jane: Hi"],
        }
        for want, lines in rows.items():
            self.assertEqual(ls._row_preview(lines + self.TAIL), want)
        # у открытого диалога — лишняя служебная строка перед подсказкой
        self.assertEqual(ls._row_preview(["Jane Roe", "Nov 13", "Nov 13", "Jane: Oh ok",
                                          ". Active conversation"] + self.TAIL), "Jane: Oh ok")
        self.assertEqual(ls._row_preview(["Jane Roe", "Nov 13"] + self.TAIL), "")

    def test_reply_kind(self):
        letter = "Hi Jane,\n\nI came across the Business Analyst role at Acme and would like..."
        kind = lambda preview: ls.reply_kind(preview, letter)
        self.assertEqual(kind("You sent an attachment"), "")        # письмо бота с резюме
        self.assertEqual(kind("Jane: Sure, send me your CV"), "theirs")
        self.assertEqual(kind("Jane sent an attachment"), "theirs")
        self.assertEqual(kind("You: Thanks Jane"), "talk")          # писал сам
        # письмо без вложения показано своим текстом — это не разговор
        self.assertEqual(kind("You: Hi Jane, I came across the Business Analyst role at Acme"), "")
        # «Hi» начинает любое письмо, но три буквы написаны руками
        self.assertEqual(kind("You: Hi"), "talk")
        self.assertEqual(kind("This message has been deleted."), "")  # чьё — не видно
        self.assertEqual(kind(""), "")

    def test_conversation_preview_is_strict(self):
        known = ls.KnownConversations(ok=True, previews={
            "leela menon pmp": "a", "ravi raman": "b", "pavel kostin": "c",
            "pavel tarasov": "d", "hamza yusuf": "e", "jane": "f"})
        self.assertEqual(ls.conversation_preview("Pavel Kostin", known), "c")
        self.assertEqual(ls.conversation_preview("Leela Menon", known), "a")     # титул
        self.assertEqual(ls.conversation_preview("Ravi R.", known), "b")            # инициал
        self.assertEqual(ls.conversation_preview("Pavel K.", known), "c")
        # общего слова мало: чужой ответ приписался бы другому человеку
        self.assertIsNone(ls.conversation_preview("Ahmed Al Rashed", known))
        self.assertIsNone(ls.conversation_preview("Jane Roe", known))
        self.assertIsNone(ls.conversation_preview("", known))
        # два подходящих диалога — не гадаем
        known.previews["pavel kozlov"] = "g"
        self.assertIsNone(ls.conversation_preview("Pavel K.", known))


class Blocklist(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8")
        self.tmp.write("# комментарий\nhttps://www.linkedin.com/in/nora-salem-10000001/\n"
                       "kavya-shah-20000002   # слаг без ссылки\n")
        self.tmp.close()
        self._orig = ls.DO_NOT_CONTACT_FILE
        ls.DO_NOT_CONTACT_FILE = Path(self.tmp.name)

    def tearDown(self):
        ls.DO_NOT_CONTACT_FILE = self._orig
        os.unlink(self.tmp.name)

    def test_slug(self):
        self.assertEqual(ls._profile_slug("https://www.linkedin.com/in/Mei-Ho-1a2b3c4d5/?trk=x"),
                         "mei-ho-1a2b3c4d5")
        self.assertEqual(ls._profile_slug("мусор"), "")

    def test_blocked(self):
        self.assertTrue(ls.is_blocked("https://www.linkedin.com/in/nora-salem-10000001"))
        self.assertTrue(ls.is_blocked("https://www.linkedin.com/in/Nora-Salem-10000001/?trk=abc"))
        self.assertTrue(ls.is_blocked("https://www.linkedin.com/in/kavya-shah-20000002/"))
        self.assertFalse(ls.is_blocked("https://www.linkedin.com/in/mei-ho-1a2b3c4d5/"))
        self.assertFalse(ls.is_blocked(""))

    def test_send_functions_refuse_before_touching_page(self):
        url = "https://www.linkedin.com/in/nora-salem-10000001/"
        self.assertFalse(ls.send_via_message(None, url, "text")["success"])
        self.assertFalse(ls.send_via_connect(None, profile_url=url)["success"])


class _Url:
    def __init__(self, url):
        self.url = url


class SessionWall(unittest.TestCase):
    def test_wall_pages_stop_the_run(self):
        for url in ("https://www.linkedin.com/checkpoint/challenge/AgFxyz",
                    "https://www.linkedin.com/authwall?trk=bf&original_referer=",
                    "https://www.linkedin.com/login?session_redirect=%2Fin%2Fx",
                    "https://www.linkedin.com/uas/login?session_redirect=x"):
            with self.assertRaises(lsr.SessionLost, msg=url):
                lsr.check_session(_Url(url))

    def test_normal_pages_pass(self):
        # "/login" внутри слага — это профиль, а не страница входа
        for url in ("https://www.linkedin.com/in/loginova-test/",
                    "https://www.linkedin.com/in/jane-roe/",
                    "https://www.linkedin.com/jobs/view/4469113803/",
                    "https://www.linkedin.com/messaging/compose/?recipient=ACoAA"):
            lsr.check_session(_Url(url))

    def test_not_swallowed_by_broad_except(self):
        # по коду десятки except Exception — ни один не должен её съесть
        def swallow():
            try:
                raise lsr.SessionLost("x")
            except Exception:
                return "проглочено"
        with self.assertRaises(lsr.SessionLost):
            swallow()


def _final(result: dict) -> bool:
    """Запишется ли этот отказ в окончательные (см. logger)."""
    return any(m in result.get("reason", "") for m in logger.FINAL_FAILURE_MARKERS)


class _Keyboard:
    def press(self, *_):
        pass


class _PageStub:
    """Страница, по которой ничего не видно: переходы и ожидания — пустые."""

    def __init__(self, btn=None):
        self.url = "https://www.linkedin.com/in/jane-roe/"
        self.keyboard = _Keyboard()
        self._btn = btn

    def goto(self, *_, **__):
        pass

    def wait_for_selector(self, *_, **__):
        if self._btn is None:
            raise ls.PlaywrightTimeout("нет")
        return self._btn

    def query_selector_all(self, *_):
        return []                   # ссылок приглашения не видно

    def evaluate_handle(self, *_):
        return _NoElement()         # и меню More не находится


class _NoElement:
    def as_element(self):
        return None


class _Btn:
    def is_visible(self):
        return True

    def get_attribute(self, *_):
        return None


@mock.patch.object(ls, "human_delay", lambda *a, **k: None)
@mock.patch.object(ls, "dismiss_popups", lambda *a, **k: None)
class NoFalseFinalFailure(unittest.TestCase):
    """Несчитанная страница — не повод вычёркивать человека навсегда."""

    URL = "https://www.linkedin.com/in/jane-roe/"

    def test_unread_profile_is_retried(self):
        with mock.patch.object(ls, "_profile_owner_name", return_value=""):
            res = ls.send_via_connect(_PageStub(), profile_url=self.URL)
        self.assertFalse(res["success"])
        self.assertFalse(_final(res), res["reason"])

    def test_unread_invite_window_is_retried(self):
        with mock.patch.object(ls, "_invite_recipient", return_value=""):
            res = ls._finish_connect(_PageStub(_Btn()), self.URL, "Jane Roe")
        self.assertFalse(res["success"])
        self.assertFalse(_final(res), res["reason"])

    def test_other_person_in_invite_window_is_final(self):
        with mock.patch.object(ls, "_invite_recipient", return_value="Nora Salem"):
            res = ls._finish_connect(_PageStub(_Btn()), self.URL, "Karim Nasser")
        self.assertFalse(res["success"])
        self.assertTrue(_final(res), res["reason"])

    def test_first_degree_is_not_sent_to_connect(self):
        # уже в контактах, письмо сорвалось: приглашать некого — и незачем
        # получать «ссылки нет нигде», окончательный отказ
        failed = {"success": False, "reason": "Резюме не прикрепилось"}
        with mock.patch.object(ls, "get_connection_degree", return_value="1st"), \
             mock.patch.object(ls, "get_btn_type", return_value="unknown"), \
             mock.patch.object(ls, "send_via_message", return_value=failed), \
             mock.patch.object(ls, "send_via_connect") as connect:
            res = ls.send_connection_request(_PageStub(), self.URL, "text")
        connect.assert_not_called()
        self.assertEqual(res, failed)

    def test_open_profile_still_falls_back_to_connect(self):
        # 2nd-degree с кнопкой Message (Open Profile): письмо не ушло — приглашаем
        with mock.patch.object(ls, "get_connection_degree", return_value="2nd"), \
             mock.patch.object(ls, "get_btn_type", return_value="message"), \
             mock.patch.object(ls, "send_via_message",
                               return_value={"success": False, "reason": "нет поля"}), \
             mock.patch.object(ls, "send_via_connect",
                               return_value={"success": True, "action": "connect",
                                             "reason": "ok"}) as connect:
            res = ls.send_connection_request(_PageStub(), self.URL, "text")
        connect.assert_called_once()
        self.assertTrue(res["success"])

    def test_unconfirmed_letter_is_not_followed_by_invite(self):
        # Send нажата, исход неизвестен — письмо могло уйти, приглашать не надо
        unsure = {"success": False, "action": "message", "uncertain": True,
                  "reason": f"{ls.UNCONFIRMED_SEND_MARKER}: поле ввода исчезло"}
        with mock.patch.object(ls, "get_connection_degree", return_value="2nd"), \
             mock.patch.object(ls, "get_btn_type", return_value="message"), \
             mock.patch.object(ls, "send_via_message", return_value=unsure), \
             mock.patch.object(ls, "send_via_connect") as connect:
            res = ls.send_connection_request(_PageStub(), self.URL, "text")
        connect.assert_not_called()
        self.assertEqual(res, unsure)

    def test_session_wall_stops_instead_of_failing(self):
        page = _PageStub()
        page.url = "https://www.linkedin.com/checkpoint/challenge/AgF"
        with self.assertRaises(lsr.SessionLost):
            ls.send_connection_request(page, self.URL, "text")


class SnapshotOnFailure(unittest.TestCase):
    """Где проверка отказала, страница сохраняется до закрытия чата."""
    URL = "https://www.linkedin.com/in/jane-roe/"

    def run_send(self, belongs=(True, "ok"), outcome=("sent", 0)):
        calls = mock.Mock()
        page = mock.Mock()
        page.url = self.URL
        page.evaluate.return_value = "clicked: send"
        frame = mock.Mock()
        frame.evaluate.return_value = 300
        patches = {
            "is_blocked": lambda *_: False, "dismiss_popups": lambda *_: None,
            "human_delay": lambda *_: None, "_profile_name": lambda *_: "Jane Roe",
            "_own_message_link": lambda *_: (
                "https://www.linkedin.com/messaging/compose/?recipient=URN1", "URN1"),
            "_wait_composer": lambda *_, **__: True,
            "get_msg_frame": lambda *_: frame,
            "_chat_belongs_to": lambda *_, **__: belongs,
            "attach_cv_in_frame": lambda *_: True,
            "insert_text_in_frame": lambda *_: True,
            "_send_outcome": lambda *_: outcome,
            "close_all_chats": calls.close_all_chats,
            "save_snapshot": calls.save_snapshot,
        }
        with contextlib.ExitStack() as stack:
            for name, value in patches.items():
                stack.enter_context(mock.patch.object(ls, name, value))
            stack.enter_context(mock.patch("sys.stdout", new=io.StringIO()))
            res = ls.send_via_message(page, self.URL, "Hi Jane", cv_path="cv.pdf")
        names = [c[0] for c in calls.mock_calls]
        return res, names, calls

    def test_unconfirmed_chat_is_saved_before_closing(self):
        res, names, calls = self.run_send(belongs=(False, "тред открыт для другого"))
        self.assertFalse(res["success"])
        self.assertIn("save_snapshot", names)
        # последнее закрытие чата — после снимка (первое — уборка старых чатов)
        self.assertLess(names.index("save_snapshot"),
                        len(names) - 1 - names[::-1].index("close_all_chats"))
        self.assertIn("Чат не подтверждён", calls.save_snapshot.call_args.args[1])

    def test_unknown_send_outcome_is_saved_before_closing(self):
        res, names, calls = self.run_send(outcome=("unknown", 0))
        self.assertTrue(res["uncertain"])
        # последнее закрытие чата — после снимка (первое — уборка старых чатов)
        self.assertLess(names.index("save_snapshot"),
                        len(names) - 1 - names[::-1].index("close_all_chats"))
        self.assertIn(ls.UNCONFIRMED_SEND_MARKER, calls.save_snapshot.call_args.args[1])

    def test_successful_send_saves_nothing(self):
        res, names, _ = self.run_send()
        self.assertTrue(res["success"])
        self.assertNotIn("save_snapshot", names)


class CompanyCheck(unittest.TestCase):
    def test_key(self):
        self.assertEqual(lsr._company_key("LanceSoft Middle East"), "lancesoft")
        self.assertEqual(lsr._company_key("The Emirates Group"), "emirates")
        self.assertEqual(lsr._company_key("IHG Hotels & Resorts"), "ihg hotels")
        self.assertEqual(lsr._company_key(""), "")
        # 13.11: одно слово ловило чужих — теперь фраза
        for company, key in (("Trades App", "trades app"), ("AD Ports Group", "ad ports"),
                             ("Robert Walters", "robert walters"),
                             ("First Abu Dhabi Bank (FAB)", "first abu"),
                             ("Halian | Managed Services, Recruitment Agency", "halian"),
                             ("General Pension and Social Security Authority", "general pension"),
                             ("Dicetek LLC", "dicetek"), ("e& (etisalat and)", "e&")):
            self.assertEqual(lsr._company_key(company), key, company)
        # 07.12: ключ кончался связкой — «university of» есть у любого вуза
        for company, key in (("University of Wollongong in Dubai", "university of wollongong"),
                             ("Roads and Transport Authority", "roads and transport"),
                             ("Majid Al Futtaim", "majid al futtaim"),
                             ("University of Dubai", "university of dubai"),
                             ("The Bank of the West", "bank of the west"),
                             ("Johnson & Johnson", "johnson & johnson")):
            self.assertEqual(lsr._company_key(company), key, company)
        self.assertEqual(lsr._company_key("Friends of"), "")
        # 04.11: криво разобранная карточка дала компанию «UAE» — ключа нет,
        # раньше выходило «uae», под которое подходит почти любой профиль
        for junk in ("UAE", "Abu Dhabi", "Hybrid", "Dubai, UAE"):
            self.assertEqual(lsr._company_key(junk), "", junk)
        # 11.11: скрытый работодатель — «confidential» есть у кого угодно
        # 08.12: «Confidentiel» по-французски прошёл мимо списка
        for hidden in ("Confidential", "Confidential Company", "Stealth Startup",
                       "Undisclosed", "Anonymous Client", "Confidentiel",
                       "Confidencial", "Société Anonyme Confidentielle", "Client Confidentiel"):
            self.assertEqual(lsr._company_key(hidden), "", hidden)

    def test_no_people_search_without_a_company(self):
        page = mock.Mock()
        with mock.patch("sys.stdout", new=__import__("io").StringIO()):
            for company in ("UAE", "Confidentiel"):
                self.assertEqual(lsr.find_company_contacts(page, {"company": company,
                                                                  "title": "Project Manager"}), [])
        page.goto.assert_not_called()
        # 08.12: карточка со скрытым работодателем — не сотрудник «Confidentiel»
        self.assertFalse(lsr._works_at({"raw": "M\nBusiness Analyst at Confidentiel"}, "Confidentiel"))

    def test_works_at(self):
        self.assertTrue(lsr._works_at({"raw": "K\nTalent Partner at talabat\nDubai"}, "talabat"))
        self.assertFalse(lsr._works_at({"raw": "A\nRecruiter at Yandex"}, "talabat"))
        self.assertFalse(lsr._works_at({"raw": "A\nHR\nPast: Recruiter at talabat"}, "talabat"))
        self.assertTrue(lsr._works_at({"raw": "N\nSenior Recruiter, LanceSoft Inc"}, "LanceSoft Middle East"))
        self.assertFalse(lsr._works_at({"raw": ""}, "talabat"))
        # 07.12: другой университет — не сотрудник University of Wollongong
        uow = "University of Wollongong in Dubai"
        self.assertFalse(lsr._works_at({"raw": "S\nHR Officer at University of Sharjah"}, uow))
        self.assertTrue(lsr._works_at({"raw": "S\nRecruiter at University of Wollongong in Dubai"}, uow))
        self.assertTrue(lsr._works_at({"raw": "M\nAnalyst at Majid Al Futtaim"}, "Majid Al Futtaim"))

    def test_works_at_same_name_other_country(self):
        # 12.12: город в конце названия не должен пропадать из проверки
        cases = [
            ("Cleveland Clinic Abu Dhabi", "Nurse at Cleveland Clinic\nCleveland, Ohio, United States", False),
            ("Cleveland Clinic Abu Dhabi", "Physician at Cleveland Clinic Abu Dhabi\nAbu Dhabi, United Arab Emirates", True),
            ("Department of Energy Abu Dhabi", "Project Manager at Department of Energy\nWashington, District of Columbia, United States", False),
            ("Department of Energy Abu Dhabi", "Project Manager at Department of Energy\nAbu Dhabi Emirate, United Arab Emirates", True),
            ("American University of Sharjah", "Lecturer at American University of Sharjah\nSharjah Emirate, United Arab Emirates", True),
            ("American University of Sharjah", "Professor at American University\nWashington, United States", False),
            ("New York University Abu Dhabi", "Analyst at New York University Abu Dhabi\nDubai, United Arab Emirates", True),
            ("New York University Abu Dhabi", "Analyst at New York Life\nNew York, United States", False),
            ("Staff Connect UAE", "Recruiter at Staff Connect\nDubai, United Arab Emirates", True),
            ("Staff Connect UAE", "Recruiter at Staff Connect\nLondon, United Kingdom", False),
        ]
        for company, raw, expected in cases:
            self.assertEqual(lsr._works_at({"name": "X Y", "raw": "X Y\n" + raw}, company),
                             expected, (company, raw))
        # компании без города в конце не затронуты
        self.assertEqual(lsr._geo_tail("Cleveland Clinic Abu Dhabi"), "abu dhabi")
        self.assertEqual(lsr._geo_tail("First Abu Dhabi Bank (FAB)"), "")
        self.assertEqual(lsr._geo_tail("talabat"), "")
        self.assertEqual(lsr._geo_tail("LanceSoft Middle East"), "")

    def card(self, name, *lines):
        return {"name": name, "raw": "\n\n".join((name,) + lines)}

    def test_works_at_real_cards(self):
        # 13.11: карточки из живого поиска — эти люди в компании вакансии
        same = [
            ("AD Ports Group", self.card("Layla Haddad", "• 2nd",
             "HR Specialist @ AD Ports Group | Psychology Background",
             "Abu Dhabi Emirate, United Arab Emirates", "Pending",
             "Current: Employee Engagement Specialist at AD Ports Group")),
            ("TOPPAN Security", self.card("Arjun Pillai", "HR Coordinator at Toppan Security",
                                          "Sharjah Emirate, United Arab Emirates")),
            ("Huda Beauty", self.card("Rita Fernandes",
                                      "Talent Acquisition Specialist at Huda Beauty 💄",
                                      "Dubai, United Arab Emirates")),
            ("Analog", self.card("Daniel Wright", "Talent Partner @ Analog | Ex-Stripe, Ex-Google",
                                 "United Arab Emirates")),
            ("United Arab Emirates University, Department of IT", self.card(
                "Mariam Al Saadi", "Strategic Business Analyst at United Arab Emirates University",
                "Al Ain, Abu Dhabi Emirate, United Arab Emirates")),
            ("Etihad", self.card("R", "Recruiter at Etihad Airways", "Abu Dhabi")),
            ("The Emirates Group", self.card("C", "Talent Acquisition at Emirates Group", "Dubai")),
        ]
        for company, person in same:
            self.assertTrue(lsr._works_at(person, company), (company, person["name"]))

    def test_works_at_rejects_word_matches(self):
        # 13.11: этих бот принял за сотрудников, а они работают в другом месте
        other = [
            ("Trades App", self.card("Victoria I", "• 2nd", "Construction Recruiter",
             "Greater Tampa Bay Area", "Current: National Skilled Trades Recruiter at LEAD")),
            ("Trades App", self.card("Tessa Jane M.", "Global Recruiter | Skilled Trades Hiring",
                                     "Current: Recruiter at SiteWorker")),
            # имя человека — не компания
            ("Robert Walters", self.card("Robert Hayes", "GCC Recruitment Specialist at Xpertise",
                                         "Suresh Patil & Liam Byrne are mutual connections")),
            ("First Abu Dhabi Bank (FAB)", self.card("Elena Weber", "Recruiter-Talent First",
                                                     "Current: Professional Recruiter at Talent First")),
            ("Analog", self.card("Sourav Das", "Principal Project Manager at Analog Devices")),
            ("Emirates Flight Catering", self.card("Pooja Verma", "Project Manager || PMO",
                                                   "Current: PMO at Emirates NBD")),
            ("Emirates Flight Catering", self.card("Ann Mathew", "HR Business Partner",
                                                   "Current: HR at Emirates American School")),
            # местоположение — у любого жителя ОАЭ
            ("The Emirates Group", self.card("A", "Recruiter", "Dubai, United Arab Emirates")),
            ("United Arab Emirates University", self.card("Anna Sargsyan", "Recruiter",
             "Yerevan, Armenia", "Current: United Methodist Committee on Relief")),
            ("General Pension and Social Security Authority", self.card(
                "Andrei Volkov", "General Manager at TiSO Middle East")),
            # общие знакомые и «Past:» — не место работы
            ("Halian", self.card("B", "Recruiter", "Halian Recruiter and 3 other mutual connections")),
            ("Halian", self.card("B", "Recruiter", "Past: Recruiter at Halian")),
        ]
        for company, person in other:
            self.assertFalse(lsr._works_at(person, company), (company, person["name"]))

    # 15.11: проверка адресатов старых писем по их профилям. Заголовки —
    # настоящие; этим людям ушло письмо о вакансии в компании, где они не
    # работают, и сверка от 13.11 пропустила бы их снова.
    def test_headline_mentions_that_are_not_an_employer(self):
        strangers = [
            # название компании как навык или предмет работы
            ("Visa", "HR Manager | HR Generalist | Global Mobility Coordinator | "
                     "Visa and Permits Coordinator | PRO Coordinator"),
            ("Visa", "SAP Solution Architect | Business Analyst | UAE Golden Visa Holder"),
            ("TikTok", "IT Recruiter (Middle+) | Tech & iGaming | Full-cycle recruitment | "
                       "Hiring: Media buyer TikTok, FB iGaming | Remote"),
            ("TikTok", "PPC & Performance Marketing Specialist | Google Ads, Meta, TikTok, "
                       "LinkedIn Ads | Web Analytics"),
            # бывшее место работы
            ("KPMG Middle East", "Recruiter at Peers Recruitment, ex-Kept(KPMG)"),
            ("Agoda", "Product Manager 🛠 | E-commerce Analyst for SME brand 📈 | Ex-Agoda ✈️"),
            ("Agoda", "Senior Program Manager | TPM | 11+ Yrs Scaling Programs | Ex-Agoda, Walmart"),
            ("Agoda", "Formerly at Agoda"),
            ("Kempinski Hotels", "Manager – Talent Acquisition | Group HR, x-Telenor, x-Kempinski"),
            # другая компания с тем же словом
            ("Etihad", "Digital Analyst at Etihad Water & Electricity | iOS • Android"),
            ("Amazon", "Senior Technical Recruiter at Amazon Web Services"),
            ("Al Rostamani Trading Company", "Senior Data Analyst | Internal Audit @ AW Rostamani Group"),
            ("Nexus Solutions", "HR & Talent Acquisition Manager at Lloyds Group and Nexus Core Systems"),
            ("United Diesel", "Business Analyst - Cash Management at United Arab Bank"),
        ]
        for company, headline in strangers:
            self.assertFalse(lsr._works_at(self.card("Some One", headline), company),
                             (company, headline))

    def test_headline_mentions_of_the_employer_still_count(self):
        # из той же проверки: эти работают в компании вакансии
        staff = [
            ("Agoda", "Senior Vice President, Supply | Agoda · Booking Holdings | Asia Travel"),
            ("Agoda", "Agoda | ex-Uber"),
            ("Agoda", "Sr. Manager, IT Service Delivery at Agoda"),
            ("Adecco", "Account Manager في Adecco"),
            ("KPMG Middle East", "PMO Manager - Managed Services | KPMG | Ex-EY"),
            ("Amazon", "Data & BI Analyst | Amazon UAE | Supply Chain | Redshift | SQL"),
            ("Amazon", "Senior Business Analyst @ Amazon | HSBC| E&Y | Data & BI"),
            ("Halian | Managed Services, Recruitment Agency", "Talent Acquisition @Halian"),
            ("Vertiv", "Programme Manager (NPDI) @Vertiv | New Product Development"),
            ("talabat", "Business Performance Analyst | Instashop (Talabat) - Delivery Hero | Ex - Diageo"),
            ("dubizzle", "Leading Analytics @ Bayut & dubizzle | Data & AI Leader"),
            ("First.tech Group", "Regional Manager, People Partnering (Tech) at First.tech Group"),
        ]
        for company, headline in staff:
            self.assertTrue(lsr._works_at(self.card("Some One", headline), company),
                            (company, headline))
        # «Current:» из карточки поиска подтверждает и при постороннем заголовке
        self.assertTrue(lsr._works_at(self.card(
            "Some One", "Google Ads, Meta, TikTok, LinkedIn Ads",
            "Current: Performance Marketing Manager at TikTok"), "TikTok"))


class Names(unittest.TestCase):
    def test_clean_full_name(self):
        self.assertEqual(clean_full_name("Emma Clarke Emma Clarke  2ndTalent Acquisition"), "Emma Clarke")
        self.assertEqual(clean_full_name("Pavel K. is open to workPavel K."), "Pavel K.")
        self.assertEqual(clean_full_name("Paul Becker is open to workPaul Becker"), "Paul Becker")
        self.assertEqual(clean_full_name("Paul BeckerPaul Becker"), "Paul Becker")
        self.assertEqual(clean_full_name("Ali Nasser hiring"), "Ali Nasser")
        self.assertEqual(clean_full_name("Meera ."), "Meera .")
        self.assertEqual(clean_full_name(""), "")

    def test_first_name(self):
        self.assertEqual(first_name_of("Emma Clarke Emma Clarke - 2nd"), "Emma")
        self.assertEqual(first_name_of(""), "there")
        # титул перед именем — не имя
        self.assertEqual(first_name_of("Dr. Ahmed Saleh"), "Ahmed")
        self.assertEqual(first_name_of("Eng. Omar Said"), "Omar")
        self.assertEqual(first_name_of("ENGR Sara Malik • 2nd"), "Sara")
        self.assertEqual(first_name_of("Prof Dr Lina Haddad"), "Lina")
        # одно слово-титул без имени — не выбрасываем всё
        self.assertEqual(first_name_of("Doctor"), "Doctor")
        self.assertEqual(first_name_of("Drew Parker"), "Drew")


class Direction(unittest.TestCase):
    def test_matches_direction(self):
        self.assertTrue(matches_direction("Senior Business Analyst"))
        self.assertTrue(matches_direction("Senior BA Orchestrade"))
        self.assertFalse(matches_direction("Product Manager (analytics)"))
        self.assertFalse(matches_direction("Data Engineer"))

    def test_direction_routing(self):
        from config import direction_of, DIRECTIONS
        self.assertEqual(direction_of("Senior Business Analyst"), "ba")
        self.assertEqual(direction_of("Data Analyst"), "ba")
        self.assertEqual(direction_of("Senior BA Orchestrade"), "ba")
        self.assertEqual(direction_of("IT Project Manager"), "pm")
        self.assertEqual(direction_of("Delivery Manager"), "pm")
        self.assertEqual(direction_of("PMO Lead"), "pm")
        # приставки и хвосты подходят сами, без перечисления
        for title in ("Senior Project Manager", "Project Manager II",
                      "Assistant Project Manager", "Technical Program Manager",
                      "Lead Project Manager (Digital)", "PROJECT MANAGER"):
            self.assertEqual(direction_of(title), "pm", title)
        # аббревиатура — по границам слов
        self.assertEqual(direction_of("Senior PM"), "pm")
        self.assertEqual(direction_of("PM - Digital Products"), "pm")
        # "pm" внутри других слов не считается
        for title in ("PMP Certified Trainer", "Shift Lead 9am-5pm"):
            self.assertEqual(direction_of(title), "", title)
        # секретарские роли — мимо обоих направлений (28.09 такая прошла в PM)
        for title in ("Executive Assistant & Project Manager to Chief Executive Officer",
                      "Personal Assistant / Business Analyst", "Secretary - Projects"):
            self.assertEqual(direction_of(title), "", title)
        # ...но фраза целиком: "Executive Project Manager" — нормальная вакансия
        self.assertEqual(direction_of("Executive Project Manager"), "pm")
        # стройка, которую не выдаёт работодатель
        for title in ("Senior Project Manager- High Rise Projects",
                      "Project Manager Fabrication",
                      "Project Manager (Campus Development)"):
            self.assertEqual(direction_of(title), "", title)
        # чёрный список — целыми словами: "sales" внутри "salesforce",
        # "architect" внутри "architecture", "mep" внутри "timepieces"
        self.assertEqual(direction_of("Salesforce Business Analyst"), "ba")
        self.assertEqual(direction_of("Salesforce Project Manager"), "pm")
        self.assertEqual(direction_of("Enterprise Architecture Project Manager"), "pm")
        self.assertEqual(direction_of("Project Manager - Timepieces"), "pm")
        # ...а сами слова и их формы по-прежнему отсекаются
        for title in ("Sales Manager", "Solution Architect", "Engineering Project Manager",
                      "Constructions Project Manager", "Senior Developers Lead"):
            self.assertEqual(direction_of(title), "", title)
        # только для граждан ОАЭ — мимо обоих направлений (05.10)
        for title in ("Business Analyst - Dubai (UAE Nationals only)",
                      "IT Project Manager (UAE National)",
                      "Emirati Hire - Strategy Senior Analyst",
                      "Product Analyst (UAEN) | Corporate Services"):
            self.assertEqual(direction_of(title), "", title)
        # арабский в названии — требование, которого нет в резюме (11.10)
        for title in ("Business Analyst (Arabic Speaker)", "Project Manager-Arabic Speaking",
                      "Business Analyst-Arabic Speakers"):
            self.assertEqual(direction_of(title), "", title)
        self.assertEqual(direction_of("Business Analyst - Saudi Arabia Projects"), "ba")
        self.assertEqual(direction_of("Arabian Business Analyst"), "ba")
        # стройка, дошедшая до проверки 28.09 и 05.10
        for title in ("Project Manager-Joinery",
                      "Senior Project Manager (Villa and Residential Units)",
                      "Project Manager (Facilities & Real Estate)",
                      "Project Manager - Substation Cabling",
                      "Commercial Furniture Project Lead"):
            self.assertEqual(direction_of(title), "", title)
        # "infrastructure" намеренно не отсекаем — бывает и IT
        self.assertEqual(direction_of("IT Infrastructure Project Manager"), "pm")
        # стройка и инженерия в ОАЭ — самые частые «Project Manager»
        for title in ("Project Manager - Construction", "Civil Project Manager",
                      "Project Manager (MEP)", "Product Manager", "Sales Manager"):
            self.assertEqual(direction_of(title), "", title)
        # у каждого направления своё резюме и свой питч
        self.assertNotEqual(DIRECTIONS["ba"]["cv"], DIRECTIONS["pm"]["cv"])
        self.assertNotEqual(DIRECTIONS["ba"]["pitch"], DIRECTIONS["pm"]["pitch"])

    def test_peer_profile_follows_direction(self):
        self.assertTrue(matches_peer_profile("Senior Business Analyst at X", "ba"))
        self.assertFalse(matches_peer_profile("Senior Business Analyst at X", "pm"))
        self.assertTrue(matches_peer_profile("Project Manager, delivery", "pm"))
        self.assertFalse(matches_peer_profile("Project Manager, delivery", "ba"))
        # аббревиатура направления — и для заголовков коллег
        self.assertTrue(matches_peer_profile("Senior PM | Fintech", "pm"))
        self.assertFalse(matches_peer_profile("Senior PM | Fintech", "ba"))
        self.assertFalse(matches_peer_profile("PMP certified trainer", "pm"))

    def test_remote(self):
        from main import is_remote
        self.assertTrue(is_remote({"location": "Dubai, Dubai, United Arab Emirates (Remote)"}))
        self.assertTrue(is_remote({"location": "EMEA (Remote)"}))
        self.assertFalse(is_remote({"location": "Abu Dhabi, United Arab Emirates (Hybrid)"}))
        self.assertFalse(is_remote({"location": "Dubai (On-site)"}))
        self.assertFalse(is_remote({"location": ""}))
        self.assertFalse(is_remote({}))

    def test_below_level(self):
        for title in ("Junior Business Analyst", "Business Analyst Intern (GBS)",
                      "Graduate Analyst Programme", "BA Trainee", "Entry-level Analyst",
                      "Jr. Business Analyst"):
            self.assertTrue(is_below_level(title), title)
        # "intern" внутри других слов не считается
        for title in ("Business Analyst - International Markets", "Internal Audit Analyst",
                      "Senior Business Analyst", "Business Analyst"):
            self.assertFalse(is_below_level(title), title)

    def test_title_mismatch(self):
        # 11.12: эти названия бот открывал и отклонял — теперь отсев до открытия
        for title in ("Senior SAP Business Analyst", "D365 Project Manager",
                      "Services Program Analyst, Dubai, 2027", "Business Analyst Oracle ERP",
                      "Murex Front Office & Commodity BA", "Salesforce Project Manager",
                      "Business Analyst (Endur)- Senior Associate", "SAP S/4HANA Project Manager",
                      "Project Manager - Dynamics 365 F&O", "Power Platform Business Analyst",
                      "2027, Business Analyst, Strategy & Transformation"):
            self.assertTrue(is_title_mismatch(title), title)
        # инструменты кандидата, обычные названия и похожие слова не отсеиваем
        for title in ("Business Analyst", "Senior Project Manager", "CRM Business Analyst",
                      "Business Analyst - Power BI", "Tableau Analyst", "Product Manager - Jira",
                      "Market Dynamics Analyst", "Vision 2030 Project Manager",
                      "Business Analyst, Publicis Sapient", "Project Manager 2026",
                      "Strategy Analyst - Sapphire Program", ""):
            self.assertFalse(is_title_mismatch(title), title)

    def test_blocked_company(self):
        from config import is_blocked_company
        # реальные вакансии 25.09: название чистое, стройку выдаёт компания
        for company, title in (("GHD", "Senior Project Manager- Site"),
                               ("Parsons Corporation", "Senior Project Manager - Abu Dhabi Package"),
                               ("ADNOC Group", "PROJECT MANAGER"),
                               ("AECOM", "Assistant Project Manager (Urbanism + Planning)"),
                               ("Wasael Property Management", "Senior Project Manager"),
                               ("Danube Group", "Project Manager"),
                               ("Larsen & Toubro", "Project Manager"),
                               ("KBR, Inc.", "PMC Project Manager"),
                               ("AtkinsRéalis", "Project Manager"),
                               ("ABC Constructions LLC", "Project Manager"),
                               ("Mace Group", "Project Manager"),
                               # 28.09 и 05.10
                               ("Azizi Developments", "Project Manager"),
                               ("Arada", "Senior Project Manager - Development"),
                               ("STRUCTURAL", "Senior Project Manager"),
                               ("Westinghouse Electric Company", "Senior Project Manager"),
                               ("TechnipFMC", "Service Project Manager"),
                               ("Dorsch Holding GmbH - Abu Dhabi", "Senior Project Manager"),
                               # 08.10
                               ("Penspen", "Project Manager"),
                               ("ENGIE", "Senior Technical Project Manager"),
                               ("Al Marwan Group", "Project Manager - Infrastructure")):
            self.assertTrue(is_blocked_company(company, title, "pm"), company)
        # "developments" у застройщиков — но не "development" у софтверных фирм
        self.assertFalse(is_blocked_company("Acme Software Development LLC",
                                            "Project Manager", "pm"))
        # целыми словами: "mace" внутри "pharmaceuticals" — не Mace
        for company in ("Julphar Pharmaceuticals", "Hikma Pharmaceuticals"):
            self.assertFalse(is_blocked_company(company, "Project Manager", "pm"), company)
        # у тех же компаний есть свои IT-подразделения — такие вакансии берём
        for company, title in (("ADNOC Group", "Digital Project Manager"),
                               ("AECOM", "IT Project Manager"),
                               ("Jacobs", "SAP Project Manager")):
            self.assertFalse(is_blocked_company(company, title, "pm"), company)
        # обычные работодатели фильтр не трогает
        self.assertFalse(is_blocked_company("IBM", "SAP Project Manager", "pm"))
        self.assertFalse(is_blocked_company("Salt", "Technical Project Manager", "pm"))
        # компания не определилась — отсева нет, решает проверка опыта
        self.assertFalse(is_blocked_company("—", "Project Manager", "pm"))
        self.assertFalse(is_blocked_company("", "", "pm"))
        # BA у строителей — нормальная вакансия, отсева нет
        self.assertFalse(is_blocked_company("AECOM", "Business Analyst", "ba"))
        self.assertFalse(is_blocked_company("Danube Properties", "Business Analyst", "ba"))
        self.assertFalse(is_blocked_company("AECOM", "Project Manager", ""))

    def test_peers(self):
        self.assertFalse(is_peer_level("Head of Engineering at X"))
        self.assertTrue(is_peer_level("Business Analyst at X"))
        self.assertTrue(matches_peer_profile("Senior BA | fintech"))


class LogAndState(unittest.TestCase):
    OLD_HEADER = ["date", "time", "company", "job_title", "job_url", "location", "recruiter",
                  "recruiter_url", "action", "message_delivered", "message", "status", "reason"]

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self._log, self._state = logger.LOG_FILE, logger.JOBS_STATE_FILE
        logger.LOG_FILE = os.path.join(self.dir, "log.csv")
        logger.JOBS_STATE_FILE = os.path.join(self.dir, "jobs_state.json")

    def tearDown(self):
        logger.LOG_FILE, logger.JOBS_STATE_FILE = self._log, self._state
        shutil.rmtree(self.dir)

    def _write_old_log(self, rows):
        with open(logger.LOG_FILE, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(self.OLD_HEADER)
            w.writerows(rows)

    def test_reply_marks_do_not_touch_counters(self):
        logger.init_log()
        def person(slug, kind):
            return {"company": "Acme", "title": "Business Analyst", "url": "https://x/jobs/view/1/",
                    "recruiter_name": slug.title(), "contact_type": kind,
                    "recruiter_url": f"https://www.linkedin.com/in/{slug}/"}
        for slug, kind in (("rec", "recruiter"), ("peer", "referral"), ("peer2", "referral")):
            logger.write_log(person(slug, kind), "letter", True, "ok", "message")
        logger.write_log(person("waiting", "hr"), "letter", True, "ok", "connect")
        before = (logger.get_today_count(), logger.get_messaged_urls(),
                  logger.get_pending_connect_urls(), logger.get_connects_last_week(),
                  len(logger.get_pending_connect_records()))
        logger.write_log(person("peer", ""), "", True, "разговор", "talk")
        logger.write_log(person("peer", ""), "Peer: sure", True, "ответ", "reply")
        logger.write_log(person("peer2", ""), "", True, "разговор", "talk")
        self.assertEqual(before, (logger.get_today_count(), logger.get_messaged_urls(),
                                  logger.get_pending_connect_urls(),
                                  logger.get_connects_last_week(),
                                  len(logger.get_pending_connect_records())))
        replies = logger.get_replies()
        self.assertEqual({u.rstrip("/").rsplit("/", 1)[1]: r["kind"] for u, r in replies.items()},
                         {"peer": "reply", "peer2": "talk"})      # последняя отметка
        # тип контакта — из строки письма, у отметки он пустой
        # «был разговор» — не ответ: идёт отдельно и в долю не входит
        self.assertEqual(logger.reply_stats(),
                         {"letters": 3, "replied": 1, "talked": 1,
                          "by_type": [("рекрутеры вакансий", 0, 1), ("коллеги", 1, 2)]})

    def test_migration_adds_column_and_keeps_rows(self):
        row = ["2026-09-01", "10:00:00", "Acme", "BA", "https://x/jobs/view/1/", "Dubai",
               "A B", "https://www.linkedin.com/in/a-b/", "message", "да",
               "Hi A,\nmulti-line", "✅ Сообщение отправлено", "ok"]
        self._write_old_log([row])
        logger.init_log()
        with open(logger.LOG_FILE, newline="", encoding="utf-8") as f:
            rows = list(csv.reader(f))
        added = [h for h in logger.HEADERS if h not in self.OLD_HEADER]
        self.assertEqual(rows[0], self.OLD_HEADER + added)
        self.assertEqual(rows[1], row + [""] * len(added))
        self.assertTrue(os.path.exists(logger.LOG_FILE + ".bak"))
        logger.init_log()                       # повторно — без изменений
        with open(logger.LOG_FILE, newline="", encoding="utf-8") as f:
            self.assertEqual(list(csv.reader(f)), rows)

    def test_queue_and_counters(self):
        logger.init_log()
        job = {"company": "Acme", "title": "BA", "url": "https://x/jobs/view/1/"}
        logger.write_log(dict(job, recruiter_name="P One", recruiter_url="https://www.linkedin.com/in/p1/",
                              contact_type="recruiter"), "m", True, "Pending", "connect")
        logger.write_log(dict(job, recruiter_name="P Two", recruiter_url="https://www.linkedin.com/in/p2/"),
                         "m", True, "sent", "message")
        logger.write_log(dict(job, recruiter_name="P Three", recruiter_url="https://www.linkedin.com/in/p3/"),
                         "m", False, "Нет ссылки приглашения ни на профиле, ни в меню More — connect не отправляю", "")
        logger.write_log(dict(job, recruiter_name="P Four", recruiter_url="https://www.linkedin.com/in/p4/"),
                         "m", False, "Page.goto: Timeout 20000ms exceeded", "")
        # старая формулировка до правки с меню More — НЕ окончательная
        logger.write_log(dict(job, recruiter_name="P Five", recruiter_url="https://www.linkedin.com/in/p5/"),
                         "m", False, "У профиля нет своей ссылки приглашения — connect не отправляю", "")
        self.assertEqual(logger.get_today_count(), 1)
        self.assertEqual(logger.get_messaged_urls(), {"https://www.linkedin.com/in/p2/"})
        self.assertEqual(logger.get_pending_connect_urls(), {"https://www.linkedin.com/in/p1/"})
        self.assertEqual(logger.get_connects_last_week(), 1)
        recs = {r["url"]: r for r in logger.get_pending_connect_records()}
        self.assertEqual(recs["https://www.linkedin.com/in/p1/"]["contact_type"], "recruiter")
        # дата приглашения — от неё зависит, как часто проверять принятие
        self.assertEqual(recs["https://www.linkedin.com/in/p1/"]["invited"],
                         datetime.now().strftime("%Y-%m-%d"))
        # окончательный отказ — не повторять; таймаут — повторить
        self.assertEqual(logger.get_final_failure_urls(), {"https://www.linkedin.com/in/p3/"})

    def test_summary_counts_real_queue(self):
        # «ждут принятия» — без тех, кто уже получил письмо или снят с очереди
        import contextlib, io
        logger.init_log()
        job = {"company": "Acme", "title": "BA", "url": "https://x/jobs/view/1/"}
        def log(n, status, reason, action):
            logger.write_log(dict(job, recruiter_name=f"P {n}",
                                  recruiter_url=f"https://www.linkedin.com/in/p{n}/"),
                             "m", status, reason, action)
        log(1, True, "Pending", "connect")                  # ждёт
        log(2, True, "Pending", "connect")
        log(2, True, "sent", "message")                     # принял, письмо ушло
        log(3, True, "Pending", "connect")
        log(3, True, "Вакансия закрыта", "closed")          # снят с очереди
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            logger.print_summary()
        self.assertIn("Ждут принятия приглашения: 1\n", out.getvalue())

    def test_final_failures_are_precise_and_expire(self):
        logger.init_log()
        today = datetime.now().strftime("%Y-%m-%d")
        old = (datetime.now() - timedelta(days=logger.FINAL_FAILURE_TTL_DAYS + 5)).strftime("%Y-%m-%d")
        rows = [
            (today, "no-link", "Нет ссылки приглашения ни на профиле, ни в меню More — connect не отправляю"),
            (today, "stop-list", "Контакт в do_not_contact.txt — не пишу"),
            (today, "other-window", "Окно приглашения не для адресата (в окне: A B, ждали: C D) — не отправляю"),
            (old, "old-no-link", "Нет ссылки приглашения ни на профиле, ни в меню More — connect не отправляю"),
            # сбои чтения — не окончательные
            (today, "unread-profile", "Профиль не прочитался (имя владельца не найдено) — connect не отправляю, повторю позже"),
            (today, "unread-window", "Имя в окне приглашения не прочиталось — не отправляю, повторю позже"),
            (today, "no-msg-link", "У профиля нет своей ссылки на переписку — не пишу"),
            (today, "no-urn", "В ссылке на переписку нет URN адресата — сверить не с чем, не пишу"),
        ]
        with open(logger.LOG_FILE, "a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=logger.HEADERS)
            for date, slug, reason in rows:
                w.writerow({"date": date, "recruiter_url": f"https://www.linkedin.com/in/{slug}/",
                            "status": "❌ Ошибка", "reason": reason})
        final = {u.split("/in/")[1].strip("/") for u in logger.get_final_failure_urls()}
        self.assertEqual(final, {"no-link", "stop-list", "other-window"})

    def test_unconfirmed_send_is_never_retried(self):
        """Отправка не подтверждена — письмо могло уйти: не успех, но и не повтор."""
        logger.init_log()
        person = {"company": "Acme", "title": "Business Analyst",
                  "url": "https://x/jobs/view/1/", "recruiter_name": "Pat Doe",
                  "contact_type": "recruiter",
                  "recruiter_url": "https://www.linkedin.com/in/pat-doe/"}
        logger.write_log(person, "letter", True, "ok", "connect")
        self.assertEqual(len(logger.get_pending_connect_records()), 1)
        logger.write_log(person, "letter", False,
                         f"{logger.UNCONFIRMED_SEND_MARKER}: поле ввода исчезло", "message")
        self.assertIn(person["recruiter_url"], logger.get_messaged_urls())
        self.assertEqual(logger.get_pending_connect_records(), [])   # дожима не будет
        self.assertEqual(logger.get_today_count(), 0)                # доставленным не считается
        self.assertNotIn(person["recruiter_url"], logger.get_final_failure_urls())

    def _person(self, slug, kind="referral", direction="ba"):
        return {"company": "Acme", "title": "Business Analyst",
                "url": "https://x/jobs/view/1/", "recruiter_name": slug.title(),
                "contact_type": kind, "direction": direction,
                "recruiter_url": f"https://www.linkedin.com/in/{slug}/"}

    def test_outcome_is_recorded_without_touching_counters(self):
        logger.init_log()
        logger.write_log(self._person("rec", "recruiter"), "letter", True, "ok", "message")
        logger.write_log(self._person("waiting", "hr"), "letter", True, "ok", "connect")
        before = (logger.get_today_count(), logger.get_messaged_urls(),
                  logger.get_pending_connect_urls(), len(logger.get_pending_connect_records()),
                  logger.get_replies(), logger.get_final_failure_urls(),
                  logger.get_closed_urls(), list(logger.get_delivered_letters()))
        # по адресу профиля, по слагу, русским названием этапа
        rec = logger.record_outcome("https://www.linkedin.com/in/rec/?trk=x", "interview", "HR-скрининг")
        self.assertEqual(rec["company"], "Acme")
        logger.record_outcome("rec", "оффер")
        after = (logger.get_today_count(), logger.get_messaged_urls(),
                 logger.get_pending_connect_urls(), len(logger.get_pending_connect_records()),
                 logger.get_replies(), logger.get_final_failure_urls(),
                 logger.get_closed_urls(), list(logger.get_delivered_letters()))
        self.assertEqual(before, after)
        self.assertEqual(logger.get_outcomes(),
                         {"https://www.linkedin.com/in/rec/": {"interview", "offer"}})

    def test_outcome_keeps_final_failures_and_unconfirmed_connects(self):
        # ревью 19.12: отметка становилась «последней строкой» человека и
        # снимала окончательный отказ и сверку неподтверждённого приглашения
        logger.init_log()
        for slug in ("safe", "wait"):
            logger.write_log(self._person(slug), "letter", True, "ok", "message")
        logger.write_log(self._person("safe"), "", False,
                         "Окно приглашения не для адресата (в окне: A B, ждали: C D) — не отправляю")
        logger.write_log(self._person("wait"), "", False,
                         f"{logger.UNCONFIRMED_CONNECT_MARKER} — повторю позже")
        final = logger.get_final_failure_urls()
        unconfirmed = [r["recruiter_url"] for r in logger.get_unconfirmed_connect_records()]
        logger.record_outcome("safe", "interview")
        logger.record_outcome("wait", "call")
        self.assertEqual(logger.get_final_failure_urls(), final)
        self.assertEqual([r["recruiter_url"] for r in logger.get_unconfirmed_connect_records()],
                         unconfirmed)
        self.assertTrue(final and unconfirmed)

    def test_outcome_needs_a_delivered_letter(self):
        # без доставленного письма отметка не попала бы в воронку — отказ
        logger.init_log()
        logger.write_log(self._person("invited", "hr"), "letter", True, "ok", "connect")
        with self.assertRaises(ValueError) as caught:
            logger.record_outcome("invited", "interview")
        self.assertIn("не доставлено", str(caught.exception))
        self.assertEqual(logger.get_outcomes(), {})

    def test_outcome_slug_with_percent_encoding(self):
        logger.init_log()
        person = self._person("x")
        person["recruiter_url"] = "https://www.linkedin.com/in/%D0%B8%D0%BC%D1%8F/"
        logger.write_log(person, "letter", True, "ok", "message")
        self.assertEqual(logger.record_outcome("https://www.linkedin.com/in/имя/", " Offer ")["stage"],
                         "offer")

    def test_outcome_needs_a_known_person_and_stage(self):
        logger.init_log()
        logger.write_log(self._person("rec", "recruiter"), "letter", True, "ok", "message")
        with self.assertRaises(ValueError):
            logger.record_outcome("nobody-here", "interview")
        with self.assertRaises(ValueError):
            logger.record_outcome("rec", "hired-maybe")
        self.assertEqual(logger.get_outcomes(), {})

    def test_outcome_funnel_by_direction_and_type(self):
        logger.init_log()
        people = [("a", "recruiter", "ba"), ("b", "referral", "ba"), ("c", "referral", "ba"),
                  ("d", "hr", "pm")]
        for slug, kind, direction in people:
            logger.write_log(self._person(slug, kind, direction), "letter", True, "ok", "message")
        logger.write_log(self._person("b"), "Peer: sure", True, "ответ", "reply")
        logger.record_outcome("b", "call")
        logger.record_outcome("b", "interview")     # человек считается по высшему этапу
        logger.record_outcome("c", "interview")     # созвон пропущен — всё равно дошёл
        logger.record_outcome("c", "rejected")
        logger.record_outcome("d", "call")
        st = logger.outcome_stats()
        # (подпись, писем, ответили или дошли дальше, созвон+, интервью+, оффер)
        by_dir = {row[0]: row[1:] for row in st["by_direction"]}
        self.assertEqual(by_dir["ba"], (3, 2, 2, 2, 0))
        self.assertEqual(by_dir["pm"], (1, 1, 1, 0, 0))
        by_type = {row[0]: row[1:] for row in st["by_type"]}
        self.assertEqual(by_type["коллеги"], (2, 2, 2, 2, 0))
        self.assertEqual(by_type["рекрутеры вакансий"], (1, 0, 0, 0, 0))
        self.assertEqual(st["rejected"], 1)
        self.assertEqual(st["total"], {"call": 3, "interview": 2, "offer": 0})

    def test_funnel_guesses_direction_of_old_letters(self):
        # у старых строк журнала направления нет — как в дожиме, по названию
        logger.init_log()
        old = dict(self._person("old"), direction="", title="Senior Project Manager")
        logger.write_log(old, "letter", True, "ok", "message")
        by_dir = {row[0]: row[1] for row in logger.outcome_stats()["by_direction"]}
        self.assertEqual(by_dir, {"pm": 1})

    def test_outcome_command_and_summary(self):
        import io
        import contextlib
        import outcome
        logger.init_log()
        logger.write_log(self._person("rec", "recruiter"), "letter", True, "ok", "message")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(outcome.main(["rec", "интервью", "первый", "раунд"]), 0)
        self.assertIn("интервью", out.getvalue())
        self.assertEqual(logger.get_outcomes()["https://www.linkedin.com/in/rec/"], {"interview"})
        # ошибка — код 1 и понятная причина, журнал не тронут
        err = io.StringIO()
        with contextlib.redirect_stdout(err), contextlib.redirect_stderr(err):
            self.assertEqual(outcome.main(["nobody-here", "offer"]), 1)
            self.assertEqual(outcome.main([]), 1)
        self.assertIn("нет человека", err.getvalue())
        # этап с пробелами: раньше строка записывалась, а команда падала
        ok = io.StringIO()
        with contextlib.redirect_stdout(ok):
            self.assertEqual(outcome.main(["rec", " offer "]), 0)
        self.assertIn("оффер", ok.getvalue())
        # воронка — и по команде, и в сводке прогона
        stats = io.StringIO()
        with contextlib.redirect_stdout(stats):
            self.assertEqual(outcome.main(["--stats"]), 0)
            logger.print_summary()
        text = stats.getvalue()
        self.assertIn("интервью 1", text)
        self.assertIn("рекрутеры вакансий", text)

    def test_jobs_state(self):
        logger.mark_job("https://x/jobs/view/1/", "done", "BA", "Acme")
        logger.mark_job("https://x/jobs/view/2/", "no_contacts", "BA", "Beta")
        logger.mark_job("https://x/jobs/view/3/", "open", "BA", "Gamma")
        st = logger.load_jobs_state()
        st["https://x/jobs/view/4/"] = dict(st["https://x/jobs/view/2/"], updated="2026-01-01")
        self.assertEqual(logger.skip_job_reason("https://x/jobs/view/1/", st), "уже отработаны")
        self.assertEqual(logger.skip_job_reason("https://x/jobs/view/2/", st),
                         "без контактов, повтор через 7 дней")
        self.assertEqual(logger.skip_job_reason("https://x/jobs/view/3/", st), "")
        self.assertEqual(logger.skip_job_reason("https://x/jobs/view/4/", st), "")
        self.assertEqual(logger.skip_job_reason("https://x/jobs/view/9/", st), "")

    def test_state_write_is_atomic(self):
        logger.mark_job("https://x/jobs/view/1/", "done", "BA", "Acme")
        before = logger.load_jobs_state()
        # запись, оборвавшаяся посреди, не должна портить то, что уже лежит
        with self.assertRaises(TypeError):
            logger._save_jobs_state({"https://x/jobs/view/2/": {"bad": object()}})
        self.assertEqual(logger.load_jobs_state(), before)
        self.assertFalse(os.path.exists(logger.JOBS_STATE_FILE + ".tmp"))

    def test_corrupted_state_is_set_aside(self):
        with open(logger.JOBS_STATE_FILE, "w", encoding="utf-8") as f:
            f.write('{"https://x/jobs/view/1/": {"status": "do')     # оборвано
        self.assertEqual(logger.load_jobs_state(), {})
        broken = [p for p in os.listdir(self.dir) if ".broken-" in p]
        self.assertEqual(len(broken), 1)                   # не затёрт — отложен
        logger.mark_job("https://x/jobs/view/2/", "done", "BA", "Beta")
        self.assertIn("https://x/jobs/view/2/", logger.load_jobs_state())

    def test_fit_rules_version(self):
        url = "https://x/jobs/view/12/"
        logger.set_job_fit(url, "fit", "подходит", "Junior BA", "Acme", rev=1)
        st = logger.load_jobs_state()
        # вердикт по прежним правилам не берём и вакансию проверяем заново
        self.assertIsNone(logger.get_job_fit(url, rev=2))
        self.assertEqual(logger.get_job_fit(url, rev=1)["verdict"], "fit")
        logger.set_job_fit(url, "mismatch", "junior", "Junior BA", "Acme", rev=1)
        st = logger.load_jobs_state()
        self.assertEqual(logger.skip_job_reason(url, st, fit_rev=1), "опыта явно не хватает")
        self.assertEqual(logger.skip_job_reason(url, st, fit_rev=2), "")

    def test_fit_state(self):
        url = "https://x/jobs/view/7/"
        logger.mark_job(url, "done", "BA", "Acme")
        logger.set_job_fit(url, "mismatch", "нужно 10+ лет", "BA", "Acme")
        st = logger.load_jobs_state()
        self.assertEqual(st[url]["status"], "done")          # статус не затёрт
        self.assertEqual(logger.get_job_fit(url), {"verdict": "mismatch", "reason": "нужно 10+ лет"})
        self.assertEqual(logger.skip_job_reason(url, st), "опыта явно не хватает")
        logger.mark_job(url, "retry", "BA", "Acme")           # и обратно: fit не затёрт
        self.assertEqual(logger.get_job_fit(url)["verdict"], "mismatch")
        self.assertIsNone(logger.get_job_fit("https://x/jobs/view/404/"))
        # проверенная и подходящая вакансия без статуса — открывать
        logger.set_job_fit("https://x/jobs/view/8/", "fit", "ok")
        self.assertEqual(logger.skip_job_reason("https://x/jobs/view/8/", logger.load_jobs_state()), "")

    def test_reposted_mismatch_is_skipped(self):
        # 07.12: RapidData выкладывала одну вакансию под новыми номерами,
        # и бот каждый раз открывал её и отклонял
        today = datetime.now().strftime("%Y-%m-%d")
        old = (datetime.now() - timedelta(days=120)).strftime("%Y-%m-%d")
        miss = lambda t, c, d=today, rev=2: {"status": "", "title": t, "company": c,
                                             "fit": "mismatch", "fit_rev": rev, "fit_checked": d}
        st = {
            "u1": miss("Business Analyst", "RapidData"),
            "u2": miss("Business  Analyst ", "rapiddata"),      # регистр и пробелы — та же
            # Halian: отказ, потом подошла — не пропускаем никогда
            "h1": miss("Senior Project Manager", "Halian"),
            "h2": miss("Senior Project Manager", "Halian"),
            "h3": dict(miss("Senior Project Manager", "Halian"), fit="fit"),
            # один отказ — мало
            "s1": miss("Business Analyst", "Synechron"),
            # отказы давние или по прежним правилам — не считаются
            "o1": miss("Project Manager", "Old Co", old), "o2": miss("Project Manager", "Old Co", old),
            "r1": miss("Project Manager", "Rev Co", rev=1), "r2": miss("Project Manager", "Rev Co", rev=1),
            # за «Confidential» — разные компании
            "c1": miss("Project Manager", "Confidential"), "c2": miss("Project Manager", "Confidential"),
            "f1": miss("Project Manager", "Confidentiel"), "f2": miss("Project Manager", "Confidentiel"),
        }
        rep = logger.rejected_repeats(st, fit_rev=2)
        job = lambda t, c: {"url": "https://x/jobs/view/99/", "title": t, "company": c}
        self.assertTrue(logger.is_rejected_repeat(job("Business Analyst", "RapidData"), rep))
        for t, c in (("Senior Project Manager", "Halian"), ("Business Analyst", "Synechron"),
                     ("Project Manager", "Old Co"), ("Project Manager", "Rev Co"),
                     ("Project Manager", "Confidential"), ("Project Manager", "Confidentiel"),
                     ("Senior Business Analyst", "RapidData"),
                     ("Business Analyst", "Other")):
            self.assertFalse(logger.is_rejected_repeat(job(t, c), rep), (t, c))

    def test_closed_vacancy_is_skipped(self):
        url = "https://x/jobs/view/11/"
        logger.mark_job(url, "closed", "BA - instashop", "talabat")
        self.assertEqual(logger.skip_job_reason(url, logger.load_jobs_state()), "вакансия закрыта")

    def test_closed_contact_leaves_queue(self):
        logger.init_log()
        job = {"company": "Luxoft", "title": "Senior CAMS BA", "url": "https://x/jobs/view/9/"}
        person = dict(job, recruiter_name="L S", recruiter_url="https://www.linkedin.com/in/ls/")
        logger.write_log(person, "m", True, "Pending", "connect")
        self.assertIn("https://www.linkedin.com/in/ls/",
                      {r["url"] for r in logger.get_pending_connect_records()})
        logger.write_log(person, "", True, "Вакансия не по опыту", "closed")
        self.assertIn("https://www.linkedin.com/in/ls/", logger.get_closed_urls())
        self.assertNotIn("https://www.linkedin.com/in/ls/",
                         {r["url"] for r in logger.get_pending_connect_records()})
        self.assertEqual(logger.get_today_count(), 0)         # закрытие — не письмо


class DataBackup(unittest.TestCase):
    """backup_data_files: копия log.csv/jobs_state.json в начале каждого прогона.

    Единственная копия всей истории обращений живёт на одном компьютере
    (в git log.csv/jobs_state.json не идут), а бот сам же их переписывает
    каждый прогон — без локального бэкапа повреждение файла необратимо.
    """

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self._log, self._state, self._backups = (
            logger.LOG_FILE, logger.JOBS_STATE_FILE, logger.BACKUPS_DIR)
        logger.LOG_FILE = os.path.join(self.dir, "log.csv")
        logger.JOBS_STATE_FILE = os.path.join(self.dir, "jobs_state.json")
        logger.BACKUPS_DIR = os.path.join(self.dir, "backups")
        Path(logger.LOG_FILE).write_text("date,x\n2026-01-01,1\n")
        Path(logger.JOBS_STATE_FILE).write_text("{}")

    def tearDown(self):
        logger.LOG_FILE, logger.JOBS_STATE_FILE, logger.BACKUPS_DIR = (
            self._log, self._state, self._backups)
        shutil.rmtree(self.dir)

    def test_copies_both_files(self):
        logger.backup_data_files()
        names = os.listdir(logger.BACKUPS_DIR)
        self.assertTrue(any(n.endswith("_log.csv") for n in names))
        self.assertTrue(any(n.endswith("_jobs_state.json") for n in names))

    def test_old_copies_are_pruned_per_file(self):
        base = datetime(2026, 1, 1, 10, 0, 0)
        for i in range(logger.BACKUPS_KEEP + 6):
            with mock.patch.object(logger, "datetime") as dt:
                dt.now.return_value = base + timedelta(minutes=i)
                logger.backup_data_files()
        names = os.listdir(logger.BACKUPS_DIR)
        self.assertEqual(sum(n.endswith("_log.csv") for n in names), logger.BACKUPS_KEEP)
        self.assertEqual(sum(n.endswith("_jobs_state.json") for n in names), logger.BACKUPS_KEEP)

    def test_missing_source_files_do_not_raise(self):
        os.remove(logger.LOG_FILE)
        os.remove(logger.JOBS_STATE_FILE)
        logger.backup_data_files()                  # не должно бросить исключение
        self.assertFalse(os.path.exists(logger.BACKUPS_DIR) and os.listdir(logger.BACKUPS_DIR))


class RunLog(unittest.TestCase):
    def test_crash_traceback_lands_in_run_log(self):
        # фоновый прогон пишет терминал в никуда — причина падения должна
        # остаться в runs/*.log
        import subprocess
        root = Path(__file__).resolve().parent.parent
        tmp = tempfile.mkdtemp()
        try:
            code = (f"import sys; sys.path.insert(0, {str(root)!r})\n"
                    "import main\n"
                    "main._start_run_log()\n"
                    "print('до падения')\n"
                    "raise RuntimeError('падение посреди прогона')\n")
            subprocess.run([sys.executable, "-c", code], cwd=tmp,
                           capture_output=True, timeout=60)
            logs = list(Path(tmp, "runs").glob("*.log"))
            self.assertEqual(len(logs), 1)
            text = logs[0].read_text(encoding="utf-8")
            self.assertIn("до падения", text)
            self.assertIn("Traceback", text)
            self.assertIn("RuntimeError: падение посреди прогона", text)
        finally:
            shutil.rmtree(tmp)


def _api_error(cls, status: int, msg: str):
    """Ошибка SDK Anthropic такая же, какую он бросает на ответ API."""
    import httpx
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls(msg, response=httpx.Response(status, request=req),
               body={"type": "error", "error": {"type": "x", "message": msg}})


class ModelErrors(unittest.TestCase):
    """Недоступная модель останавливает прогон, временный сбой — нет."""

    BLOCKED = "This organization can't receive replies from Claude right now."

    def call(self, fn, error):
        import message_gen as mg
        with mock.patch.object(mg.client.messages, "create", side_effect=error), \
             mock.patch("sys.stdout", new=__import__("io").StringIO()):
            return fn()

    def test_access_errors_stop_the_run(self):
        import anthropic
        import message_gen as mg
        fatal = [_api_error(anthropic.PermissionDeniedError, 403, self.BLOCKED),
                 _api_error(anthropic.AuthenticationError, 401, "invalid x-api-key"),
                 _api_error(anthropic.NotFoundError, 404, "model: claude-x"),
                 _api_error(anthropic.BadRequestError, 400,
                            "Your credit balance is too low to access the Anthropic API.")]
        for error in fatal:
            for fn in (lambda: mg.assess_fit("BA", "Acme", "описание"),
                       lambda: mg.generate_message("BA", "Acme", "Jane Roe"),
                       lambda: mg.score_job_relevance([{"title": "BA"}, {"title": "PM"}]),
                       mg.check_model):
                with self.assertRaises(mg.ModelUnavailable, msg=type(error).__name__):
                    self.call(fn, error)
        # в остановке — настоящая причина, а не класс ошибки
        with self.assertRaises(mg.ModelUnavailable) as caught:
            self.call(mg.check_model, fatal[0])
        self.assertIn("can't receive replies", str(caught.exception))

    def test_temporary_errors_fall_back_as_before(self):
        import anthropic
        import message_gen as mg
        busy = _api_error(anthropic.RateLimitError, 429, "rate limited")
        self.assertEqual(self.call(lambda: mg.assess_fit("BA", "Acme", "описание"), busy)["verdict"],
                         "unknown")
        self.assertIn("Hi Jane", self.call(lambda: mg.generate_message("BA", "Acme", "Jane Roe"), busy))
        self.assertIsNone(self.call(mg.check_model, busy))     # прогон не отменяется


class LetterVetting(unittest.TestCase):
    """Текст модели уходит человеку только если похож на письмо."""

    JOB = "https://www.linkedin.com/jobs/view/123/"
    ME = "https://www.linkedin.com/in/alex-example/"
    BODY = ("I came across the Business Analyst role at Acme and it fits what I do: "
            "gathering requirements, mapping processes and turning them into clear "
            "specifications for delivery teams. The focus on payments operations is "
            "exactly the kind of problem I want to work on next.\n\n"
            "I'm attaching my resume. Would you be open to a short call this week?")

    def letter(self, greeting="Hi Jane,", body=None, sign="Best regards,\nAlex"):
        return f"{greeting}\n\n{body or self.BODY}\n\n{sign}"

    def setUp(self):
        import message_gen as mg
        self.mg = mg
        for name, value in (("MY_SIGNATURE", "Alex"), ("MY_LINKEDIN_URL", self.ME)):
            p = mock.patch.object(mg, name, value)
            p.start()
            self.addCleanup(p.stop)

    def vet(self, text, name="Jane"):
        return self.mg._vet_letter(text, name, (self.JOB, self.ME))

    def generate(self, model_text):
        resp = mock.Mock(stop_reason="end_turn", content=[mock.Mock(text=model_text)])
        with mock.patch.object(self.mg.client.messages, "create", return_value=resp), \
             mock.patch("sys.stdout", new=__import__("io").StringIO()) as out:
            text = self.mg.generate_message("Business Analyst", "Acme", "Jane Roe",
                                            job_url=self.JOB)
        return text, out.getvalue()

    def test_normal_letter_passes(self):
        self.assertEqual(self.vet(self.letter()), "")
        self.assertEqual(self.vet(self.letter(body=self.BODY + f"\n\n{self.JOB}")), "")
        self.assertEqual(self.vet(self.letter(body=self.BODY + f"\nMy profile: {self.ME}")), "")
        # письмо после принятия приглашения начинается с благодарности
        self.assertEqual(self.vet(self.letter(greeting="Thanks for connecting, Jane!")), "")
        # имя адресата неизвестно — обращение «there» не проверяется
        self.assertEqual(self.vet(self.letter(greeting="Hi there,"), name="there"), "")

    def test_refusals_and_meta_text_are_rejected(self):
        for bad in ("I'm sorry, but I can't write this message. " * 10,
                    self.letter(body="I cannot help with that request. " + self.BODY),
                    self.letter(greeting="Here's a draft for Jane:"),
                    self.letter(sign="Alex\n\nLet me know if you'd like any changes."),
                    self.letter(body="As an AI language model I " + self.BODY)):
            self.assertNotEqual(self.vet(bad), "", bad[:50])

    def test_letter_shape_is_checked(self):
        self.assertIn("заглушка", self.vet(self.letter(body=self.BODY + " [Company]")))
        self.assertIn("заглушка", self.vet(self.letter(sign="Best,\n<Your Name>\nAlex")))
        self.assertIn("приветствия", self.vet(self.letter(greeting="Jane,")))
        self.assertIn("имени", self.vet(self.letter(greeting="Hi Maria,")))
        self.assertIn("подписи", self.vet(self.letter(sign="Best regards")))
        self.assertIn("длина", self.vet(self.letter(body="Short.")))

    def test_foreign_link_from_the_vacancy_text_is_rejected(self):
        # описание вакансии могло подсунуть свою ссылку
        for url in ("https://evil.example/apply", "www.evil.example",
                    "https://www.linkedin.com/jobs/view/999/"):
            self.assertIn("ссылка", self.vet(self.letter(body=f"{self.BODY}\nApply: {url}")))

    def test_rejected_text_falls_back_to_template(self):
        text, out = self.generate("I'm sorry, but I can't write this message.")
        self.assertNotIn("sorry", text.lower())
        self.assertTrue(text.startswith("Hi Jane"))
        self.assertIn(self.JOB, text)
        self.assertIn("отклонён", out)
        # причина печатается, текст модели — нет
        self.assertNotIn("can't write", out)

    def test_style_rules_reach_every_letter_prompt(self):
        # правила humanizer — в промпте каждого вида письма
        prompts = []
        def capture(**kw):
            prompts.append(kw["messages"][0]["content"])
            raise RuntimeError("стоп")   # дальше не нужно: сработает шаблон
        with mock.patch.object(self.mg.client.messages, "create", side_effect=capture), \
             mock.patch("sys.stdout", new=__import__("io").StringIO()):
            self.mg.generate_message("BA", "Acme", "Jane Roe", job_url=self.JOB)
            self.mg.generate_referral_message("Jane Roe", "Acme", self.JOB)
            self.mg.generate_followup_message("Jane Roe", "Acme", job_url=self.JOB)
        self.assertEqual(len(prompts), 3)
        for prompt in prompts:
            self.assertIn("No em dashes", prompt)
            self.assertIn("I hope you're doing well", prompt)   # как пример запрета

    def test_good_text_is_sent_as_written(self):
        good = self.letter(body=self.BODY + f"\n\n{self.JOB}")
        text, out = self.generate(good)
        self.assertEqual(text, good)
        self.assertNotIn("отклонён", out)


class JobSearchPaging(unittest.TestCase):
    """Когда поиск вакансий идёт на следующую страницу, а когда — нет."""

    def search(self, pages, want=40, pages_limit=4):
        """pages — сколько карточек отдаёт каждая страница (или готовые списки)."""
        ids = iter(range(10 ** 6))
        feed = [p if isinstance(p, list) else
                [{"id": str(next(ids)), "title": "Business Analyst", "company": "Acme",
                  "location": "Dubai"} for _ in range(p)] for p in pages]
        page = mock.Mock()
        with mock.patch.object(lsr, "_collect_cards",
                               side_effect=lambda *_: feed.pop(0) if feed else []), \
             mock.patch.object(lsr, "SEARCH_PAGES_PER_QUERY", pages_limit), \
             mock.patch.object(lsr, "check_session"), \
             mock.patch.object(lsr, "human_delay"), \
             mock.patch("sys.stdout", new=__import__("io").StringIO()):
            jobs = lsr.search_jobs(page, "Business Analyst", "Dubai", max_results=want)
        return jobs, page.goto.call_count

    def test_page_limit_stops_the_search(self):
        # щадящий режим: одна страница на запрос, даже если есть вторая
        jobs, loads = self.search([24, 25], pages_limit=1)
        self.assertEqual((len(jobs), loads), (24, 1))

    def test_page_of_24_is_not_the_end(self):
        # ноябрь: «Business Analyst» по Абу-Даби обрывался на 24 каждый прогон
        for first in (25, 24, 23, 26):
            jobs, loads = self.search([first, 25])
            self.assertEqual(len(jobs), 40, first)
            self.assertEqual(loads, 2, first)

    def test_short_page_ends_the_search_without_another_load(self):
        jobs, loads = self.search([7, 25])
        self.assertEqual((len(jobs), loads), (7, 1))

    def test_page_with_nothing_new_ends_the_search(self):
        first = [{"id": str(i), "title": "BA", "company": "Acme", "location": "Dubai"}
                 for i in range(24)]
        jobs, loads = self.search([first, list(first), 25])     # вторая — те же карточки
        self.assertEqual((len(jobs), loads), (24, 2))

    def test_empty_next_page_ends_the_search(self):
        jobs, loads = self.search([24, 0, 25])
        self.assertEqual((len(jobs), loads), (24, 2))


class SignIn(unittest.TestCase):
    """Входит человек: пароля у бота нет. Живая сессия человека не требует."""

    FEED = "https://www.linkedin.com/feed/"
    LOGIN = "https://www.linkedin.com/login"

    def sign_in(self, tty, session_alive=False, feed_opens=True):
        page, context = mock.Mock(), mock.Mock()
        page.url = "about:blank"
        opened = []

        def goto(url, **_):
            opened.append(url)
            if url == self.LOGIN:
                page.url = self.FEED if session_alive else self.LOGIN
            elif url == self.FEED:
                page.url = self.FEED if feed_opens else "https://www.linkedin.com/uas/login"
        page.goto.side_effect = goto
        saved, out = mock.Mock(), __import__("io").StringIO()
        stdin = mock.Mock()
        stdin.isatty.return_value = tty
        code = None
        with mock.patch.object(lsr, "LINKEDIN_EMAIL", "someone@example.test"), \
             mock.patch.object(lsr, "save_cookies", saved), \
             mock.patch.object(lsr, "human_delay"), \
             mock.patch("builtins.input", return_value=""), \
             mock.patch("sys.stdin", stdin), \
             mock.patch("sys.stdout", new=out):
            try:
                lsr.login(page, context)
            except SystemExit as e:
                code = e.code
        return {"feed_loads": opened.count(self.FEED), "saved": saved.call_count,
                "exit": code, "out": out.getvalue(), "page": page}

    def test_live_session_needs_no_human(self):
        r = self.sign_in(tty=False, session_alive=True)
        self.assertEqual((r["saved"], r["exit"]), (1, None))
        self.assertNotIn("ДЕЙСТВИЕ", r["out"])

    def test_bot_types_no_password(self):
        r = self.sign_in(tty=True)
        filled = [c.args[0] for c in r["page"].fill.call_args_list]
        self.assertEqual(filled, ["#username"])
        r["page"].click.assert_not_called()

    def test_login_page_is_not_abandoned(self):
        # до ENTER никуда не уходим: там может идти ввод кода
        r = self.sign_in(tty=True)
        self.assertIn("ДЕЙСТВИЕ", r["out"])
        self.assertEqual(r["feed_loads"], 1)          # только проверка после ENTER
        self.assertEqual((r["saved"], r["exit"]), (1, None))

    def test_without_terminal_stops(self):
        r = self.sign_in(tty=False)
        self.assertEqual((r["saved"], r["exit"], r["feed_loads"]), (0, 2, 0))

    def test_enter_without_feed_saves_nothing(self):
        r = self.sign_in(tty=True, feed_opens=False)
        self.assertEqual((r["saved"], r["exit"]), (0, 2))
        self.assertIn("Вход не подтверждён", r["out"])


class Secrets(unittest.TestCase):
    def test_key_comes_from_keychain(self):
        import keychain
        ok = mock.Mock(returncode=0, stdout="sk-ant-test\n")
        with mock.patch("subprocess.run", return_value=ok) as run:
            self.assertEqual(keychain.anthropic_api_key(), "sk-ant-test")
        self.assertIn(keychain.SERVICE, run.call_args.args[0])

    def test_no_entry_or_no_keychain_is_empty(self):
        import keychain
        with mock.patch("subprocess.run", return_value=mock.Mock(returncode=44, stdout="")):
            self.assertEqual(keychain.anthropic_api_key(), "")
        with mock.patch("subprocess.run", side_effect=FileNotFoundError):
            self.assertEqual(keychain.anthropic_api_key(), "")

    def test_missing_key_stops_the_run(self):
        import message_gen
        client = mock.Mock(api_key="")
        with mock.patch.object(message_gen, "client", client):
            with self.assertRaises(message_gen.ModelUnavailable):
                message_gen.check_model()
        client.messages.create.assert_not_called()

    def test_cookies_are_private(self):
        import json as _json
        d = tempfile.mkdtemp()
        try:
            path = os.path.join(d, "private", "cookies.json")
            ctx = mock.Mock()
            ctx.cookies.return_value = [{"name": "x", "value": "y"}]
            with mock.patch.object(lsr, "COOKIES_FILE", path), \
                 mock.patch("sys.stdout", new=__import__("io").StringIO()):
                lsr.save_cookies(ctx)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            self.assertEqual(os.stat(os.path.dirname(path)).st_mode & 0o777, 0o700)
            with open(path) as f:
                self.assertEqual(_json.load(f), [{"name": "x", "value": "y"}])
            self.assertFalse(os.path.exists(path + ".tmp"))
        finally:
            shutil.rmtree(d)


class PeopleSearchCount(unittest.TestCase):
    """Каждая открытая страница поиска людей идёт в потолок прогона."""

    def test_every_search_page_is_counted(self):
        page = mock.Mock()
        job = {"company": "Acme", "title": "Business Analyst", "direction": "ba"}
        lsr.reset_people_searches()
        with mock.patch.object(lsr, "_extract_people_from_search", return_value=[]), \
             mock.patch.object(lsr, "check_session"), \
             mock.patch.object(lsr, "human_delay"), \
             mock.patch("sys.stdout", new=__import__("io").StringIO()):
            lsr.find_company_contacts(page, job)
            self.assertEqual(lsr.people_searches_done(), lsr.PEOPLE_SEARCHES_PER_JOB)
            lsr.find_company_contacts(page, job, hr=False)
        self.assertEqual(lsr.people_searches_done(), lsr.PEOPLE_SEARCHES_PER_JOB + 1)
        self.assertEqual(page.goto.call_count, lsr.people_searches_done())
        lsr.reset_people_searches()
        self.assertEqual(lsr.people_searches_done(), 0)


class SearchPageReload(unittest.TestCase):
    """Выдача перезагрузилась посреди чтения — читаем заново, запрос не теряем."""

    GONE = "Page.evaluate: Execution context was destroyed, most likely because of a navigation"

    def cards(self, n):
        return [{"id": str(i), "title": "Business Analyst", "company": "Acme",
                 "location": "Dubai"} for i in range(n)]

    def run_search(self, feed):
        from playwright.sync_api import Error
        feed = [Error(x) if isinstance(x, str) else x for x in feed]
        page, out = mock.Mock(), __import__("io").StringIO()
        with mock.patch.object(lsr, "_collect_cards", side_effect=feed) as collect, \
             mock.patch.object(lsr, "check_session"), \
             mock.patch.object(lsr, "human_delay"), \
             mock.patch("sys.stdout", new=out):
            jobs = lsr.search_jobs(page, "Senior Business Analyst", "Dubai", max_results=40)
        return jobs, page.goto.call_count, collect.call_count, out.getvalue()

    def test_reload_mid_read_is_read_again(self):
        # 16.11: «Senior Business Analyst» по Дубаю пропал целиком
        jobs, loads, reads, _ = self.run_search([self.GONE, self.cards(7)])
        self.assertEqual((len(jobs), loads, reads), (7, 1, 2))     # страницу заново не открывали

    def test_gives_up_after_three_reloads(self):
        jobs, loads, reads, out = self.run_search([self.GONE] * 3 + [self.cards(7)])
        self.assertEqual((jobs, loads, reads), ([], 1, 3))
        self.assertIn("Ошибка", out)

    def test_other_errors_are_not_retried(self):
        jobs, _, reads, out = self.run_search(["Page.evaluate: Target closed", self.cards(7)])
        self.assertEqual((jobs, reads), ([], 1))
        self.assertIn("Target closed", out)

    def test_session_lost_after_reload_stops_the_run(self):
        # перезагрузка могла оказаться стеной входа
        from playwright.sync_api import Error
        page = mock.Mock()
        with mock.patch.object(lsr, "_collect_cards", side_effect=Error(self.GONE)), \
             mock.patch.object(lsr, "check_session",
                               side_effect=[None, lsr.SessionLost("login")]), \
             mock.patch.object(lsr, "human_delay"), \
             mock.patch("sys.stdout", new=__import__("io").StringIO()):
            with self.assertRaises(lsr.SessionLost):
                lsr.search_jobs(page, "Business Analyst", "Dubai", max_results=40)


class Ranking(unittest.TestCase):
    """Порядок обхода вакансий — по ответу модели, массиву номеров."""

    def rank(self, jobs, answer):
        import message_gen as mg
        reply = mock.Mock(content=[mock.Mock(text=answer)])
        out = __import__("io").StringIO()
        with mock.patch.object(mg.client.messages, "create", return_value=reply) as create, \
             mock.patch("sys.stdout", new=out):
            ranked = mg.score_job_relevance(jobs, "pitch", "Business Analyst")
        return [j["title"] for j in ranked], create.call_args.kwargs, out.getvalue()

    def test_order_follows_the_answer_and_nothing_is_lost_or_doubled(self):
        jobs = [{"title": t} for t in "abcd"]
        # 3 повторён, 9 — мимо списка, «a» и «c» модель не назвала вовсе
        titles, _, _ = self.rank(jobs, "Sure: [4, 2, 4, 9, 2]")
        self.assertEqual(titles, ["d", "b", "a", "c"])

    def test_long_list_gets_room_for_the_whole_answer(self):
        # с новыми запросами по BA в первый прогон приходит много вакансий
        # разом; в 200 токенов массив из 150 номеров не помещается
        jobs = [{"title": f"job {i}"} for i in range(150)]
        _, kwargs, _ = self.rank(jobs, "[1]")
        self.assertGreaterEqual(kwargs["max_tokens"], 600)
        _, kwargs, _ = self.rank(jobs[:5], "[1]")
        self.assertEqual(kwargs["max_tokens"], 200)

    def test_cut_off_answer_keeps_the_original_order_and_says_so(self):
        jobs = [{"title": t} for t in "abc"]
        titles, _, out = self.rank(jobs, "[3, 1, 2")          # без закрывающей скобки
        self.assertEqual(titles, ["a", "b", "c"])
        self.assertIn("Ранжирование не разобрано", out)


class FitCheck(unittest.TestCase):
    def test_parse(self):
        from message_gen import _parse_fit
        self.assertEqual(_parse_fit('{"verdict": "mismatch", "reason": "10+ лет"}'),
                         {"verdict": "mismatch", "reason": "10+ лет"})
        self.assertEqual(_parse_fit('Вот ответ:\n{"verdict": "Fit", "reason": "ок"}')["verdict"], "fit")
        self.assertEqual(_parse_fit("не JSON")["verdict"], "unknown")
        self.assertEqual(_parse_fit('{"verdict": "maybe"}')["verdict"], "unknown")
        self.assertEqual(_parse_fit('[1, 2]')["verdict"], "unknown")
        self.assertEqual(_parse_fit("")["verdict"], "unknown")

    def test_empty_description_is_not_rejected(self):
        # без описания модель не спрашиваем и вакансию не отбрасываем
        from message_gen import assess_fit
        self.assertEqual(assess_fit("BA", "Acme", "")["verdict"], "unknown")


if __name__ == "__main__":
    unittest.main()
