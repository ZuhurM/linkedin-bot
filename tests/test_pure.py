"""Тесты чистой логики — без браузера и без сети.

Запуск:  python -m unittest discover -s tests -v

Покрыто то, на чём бот уже ошибался: сверка имён и адресатов, компания по
карточке, стоп-лист, чистка имён, фильтр направления, миграция лога,
очередь на дожим, память вакансий.
"""
import csv
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import logger                                   # noqa: E402
import linkedin_sender as ls                    # noqa: E402
import linkedin_search as lsr                   # noqa: E402
from message_gen import clean_full_name, first_name_of   # noqa: E402
from config import (matches_direction, is_peer_level, matches_peer_profile,   # noqa: E402
                    is_below_level)


class _FrameStub:
    """Подменяет фрейм чата: отдаёт заранее заданный текст шапки."""

    def __init__(self, text, links=()):
        self._d = {"links": list(links), "text": text}

    def evaluate(self, *_):
        return self._d


class NameMatching(unittest.TestCase):
    def test_norm_name(self):
        self.assertEqual(ls._norm_name("  Muhammad Ammar Yasir - PMP, CSM "),
                         "muhammad ammar yasir - pmp csm")
        self.assertEqual(ls._norm_name(""), "")

    def test_same_person(self):
        self.assertTrue(ls._same_person("Connie Ng", "Connie Ng"))
        self.assertTrue(ls._same_person("Muhsen Ahmed", "Muhsen Ahmed, CBAP"))
        self.assertFalse(ls._same_person("Nadia Sultana", "Muhsen Ahmed"))
        self.assertFalse(ls._same_person("", "Muhsen Ahmed"))
        self.assertFalse(ls._same_person("Nadia Sultana", ""))

    def test_invite_recipient_regex(self):
        text = ("Add a note to your invitation?\n\nPersonalize your invitation to "
                "Nadia Sultana by adding a note. LinkedIn members are more likely...")
        self.assertEqual(ls._INVITE_RECIPIENT_RE.search(text).group(1), "Nadia Sultana")

    def test_chat_header_needs_first_and_last_name(self):
        def belongs(target, header):
            return ls._chat_belongs_to(_FrameStub(header),
                                       "https://www.linkedin.com/in/x-y/", target)[0]
        self.assertFalse(belongs("Ali Karim", "chat with Ali Mohammed · 2nd"))
        self.assertTrue(belongs("Ali Karim", "Ali Karim · Talent Partner"))
        self.assertFalse(belongs("Ana", "Svetlana Baburina · HR"))
        self.assertTrue(belongs("Prasangika", "Prasangika · Recruiter"))
        # подстрока внутри слова не считается: 'hammad' в 'muhammad'
        self.assertFalse(belongs("Muhammad Hammad", "Muhammad Ali · Analyst"))
        self.assertTrue(belongs("Muhammad Hammad", "Muhammad Hammad · Analyst"))

    def test_chat_confirmed_by_urn_in_url(self):
        class PageStub:
            url = "https://www.linkedin.com/messaging/compose/?recipient=ACoAAabc"
        ok, why = ls._chat_belongs_to(_FrameStub("x"), "https://www.linkedin.com/in/x/",
                                      "X", page=PageStub(), target_urns={"ACoAAabc"})
        self.assertTrue(ok)
        ok, why = ls._chat_belongs_to(_FrameStub("x"), "https://www.linkedin.com/in/x/",
                                      "X", page=PageStub(), target_urns={"ACoAAother"})
        self.assertFalse(ok)


class KnownConversationsTest(unittest.TestCase):
    def test_unknown_list_means_already_contacted(self):
        bad = ls.KnownConversations(ok=False)
        self.assertTrue(ls.already_in_conversations("Anyone", bad))

    def test_lookup(self):
        good = ls.KnownConversations(names={"swadhi shree", "razeena siddiq"}, ok=True)
        self.assertTrue(ls.already_in_conversations("Swadhi Shree", good))
        self.assertTrue(ls.already_in_conversations("Swadhi Shree, CBAP", good))
        self.assertFalse(ls.already_in_conversations("John Doe", good))
        self.assertTrue(ls.already_in_conversations("", good))


class Blocklist(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8")
        self.tmp.write("# комментарий\nhttps://www.linkedin.com/in/nadia-sultana-87139878/\n"
                       "atisha-gupta-769954a7   # слаг без ссылки\n")
        self.tmp.close()
        self._orig = ls.DO_NOT_CONTACT_FILE
        ls.DO_NOT_CONTACT_FILE = Path(self.tmp.name)

    def tearDown(self):
        ls.DO_NOT_CONTACT_FILE = self._orig
        os.unlink(self.tmp.name)

    def test_slug(self):
        self.assertEqual(ls._profile_slug("https://www.linkedin.com/in/Connie-Ng-7b43a4131/?trk=x"),
                         "connie-ng-7b43a4131")
        self.assertEqual(ls._profile_slug("мусор"), "")

    def test_blocked(self):
        self.assertTrue(ls.is_blocked("https://www.linkedin.com/in/nadia-sultana-87139878"))
        self.assertTrue(ls.is_blocked("https://www.linkedin.com/in/Nadia-Sultana-87139878/?trk=abc"))
        self.assertTrue(ls.is_blocked("https://www.linkedin.com/in/atisha-gupta-769954a7/"))
        self.assertFalse(ls.is_blocked("https://www.linkedin.com/in/connie-ng-7b43a4131/"))
        self.assertFalse(ls.is_blocked(""))

    def test_send_functions_refuse_before_touching_page(self):
        url = "https://www.linkedin.com/in/nadia-sultana-87139878/"
        self.assertFalse(ls.send_via_message(None, url, "text")["success"])
        self.assertFalse(ls.send_via_connect(None, profile_url=url)["success"])


class CompanyCheck(unittest.TestCase):
    def test_key(self):
        self.assertEqual(lsr._company_key("LanceSoft Middle East"), "lancesoft")
        self.assertEqual(lsr._company_key("The Emirates Group"), "emirates")
        self.assertEqual(lsr._company_key("IHG Hotels & Resorts"), "ihg")
        self.assertEqual(lsr._company_key(""), "")

    def test_works_at(self):
        self.assertTrue(lsr._works_at({"raw": "K\nTalent Partner at talabat\nDubai"}, "talabat"))
        self.assertFalse(lsr._works_at({"raw": "A\nRecruiter at Yandex"}, "talabat"))
        self.assertFalse(lsr._works_at({"raw": "A\nHR\nPast: Recruiter at talabat"}, "talabat"))
        self.assertTrue(lsr._works_at({"raw": "N\nSenior Recruiter, LanceSoft Inc"}, "LanceSoft Middle East"))
        self.assertFalse(lsr._works_at({"raw": ""}, "talabat"))


class Names(unittest.TestCase):
    def test_clean_full_name(self):
        self.assertEqual(clean_full_name("Charlotte Brown Charlotte Brown  2ndTalent Acquisition"), "Charlotte Brown")
        self.assertEqual(clean_full_name("Bogdan K. is open to workBogdan K."), "Bogdan K.")
        self.assertEqual(clean_full_name("Marc Kaufman is open to workMarc Kaufman"), "Marc Kaufman")
        self.assertEqual(clean_full_name("Marc KaufmanMarc Kaufman"), "Marc Kaufman")
        self.assertEqual(clean_full_name("Ali Karim hiring"), "Ali Karim")
        self.assertEqual(clean_full_name("Shijina ."), "Shijina .")
        self.assertEqual(clean_full_name(""), "")

    def test_first_name(self):
        self.assertEqual(first_name_of("Charlotte Brown Charlotte Brown - 2nd"), "Charlotte")
        self.assertEqual(first_name_of(""), "there")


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
                               ("KBR, Inc.", "PMC Project Manager")):
            self.assertTrue(is_blocked_company(company, title, "pm"), company)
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
        # окончательный отказ — не повторять; таймаут — повторить
        self.assertEqual(logger.get_final_failure_urls(), {"https://www.linkedin.com/in/p3/"})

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
