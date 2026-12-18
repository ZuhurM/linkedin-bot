"""Оркестрация main.py без браузера и сети: лимиты, бюджет прогона, серия неудач.

Запуск:  python -m unittest discover -s tests -v

Всё, что ходит в LinkedIn или в модель, подменено; лог, память вакансий,
замок и логи прогонов живут во временной папке — настоящие файлы бота
тесты не трогают.
"""
import contextlib
import io
import os
import shutil
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import logger                                        # noqa: E402
import main                                          # noqa: E402
import telegram_notify                                # noqa: E402
from linkedin_sender import KnownConversations, PendingInvites   # noqa: E402
from message_gen import ModelUnavailable                         # noqa: E402

CONNECT = {"success": True, "action": "connect", "reason": "Connect-запрос отправлен"}
PENDING = {"success": False, "action": "pending", "reason": "Connect-запрос уже висит (Pending)"}

# Защита поверх того, что run_main() обнуляет TELEGRAM_BOT_TOKEN/CHAT_ID:
# если config.py прогоняющего тесты содержит НАСТОЯЩИЙ токен (как у бота,
# подключённого к реальному чату), один забытый патч не должен закончиться
# тестовым мусором в чьём-то настоящем Telegram. На весь модуль блокируем
# сам сетевой вызов — даже вызванный напрямую, в обход run_main().
_telegram_guard = mock.patch.object(
    telegram_notify.urllib.request, "urlopen",
    side_effect=AssertionError(
        "Тест попытался отправить реальное сообщение в Telegram — "
        "используй run_main() (обнуляет TELEGRAM_BOT_TOKEN) или замокай "
        "telegram_notify.send явно."))


def setUpModule():
    _telegram_guard.start()


def tearDownModule():
    _telegram_guard.stop()


class _Playwright:
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class _Context:
    def new_page(self):
        return object()


def _job(n):
    return {"url": f"https://www.linkedin.com/jobs/view/{n}/", "title": "Business Analyst",
            "company": f"Company{n}", "location": "Dubai (On-site)", "description": "text"}


def _person(n):
    return {"name": f"Person Number{n}", "url": f"https://www.linkedin.com/in/p{n}/",
            "role": "Recruiter"}


class MainFlow(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self._cwd = os.getcwd()
        os.chdir(self.dir)                  # замок, runs/ — сюда
        # настоящие cookies лежат в домашней папке: тесты их не читают и не пишут
        cookies = os.path.join(self.dir, "linkedin_cookies.json")
        for module in (main, sys.modules["linkedin_search"]):
            patcher = mock.patch.object(module, "COOKIES_FILE", cookies)
            patcher.start()
            self.addCleanup(patcher.stop)
        self._saved = (sys.stdout, sys.stderr, logger.LOG_FILE, logger.JOBS_STATE_FILE)
        logger.LOG_FILE = os.path.join(self.dir, "log.csv")
        logger.JOBS_STATE_FILE = os.path.join(self.dir, "jobs_state.json")

    def tearDown(self):
        if main._lock_handle:
            main._lock_handle.close()
            main._lock_handle = None
        if isinstance(sys.stderr, main._Tee):       # файл лога прогона
            sys.stderr.file.close()
        sys.stdout, sys.stderr, logger.LOG_FILE, logger.JOBS_STATE_FILE = self._saved
        os.chdir(self._cwd)
        shutil.rmtree(self.dir)

    def run_main(self, *, connects_week=0, jobs=(), people=(), results=(), convos=None,
                 model_ok=True, company_people=None, follow_up=(0, 0), fit=None):
        """Прогон main() с подменами → (вывод, кому ушли обращения, сбор вакансий).

        Подменённый дожим лежит в self.follow_up, запуск браузера — в
        self.browser: проверить, дошло ли до них.
        """
        def check_model():
            if not model_ok:
                raise ModelUnavailable("This organization can't receive replies from Claude")
        self.browser = mock.Mock(return_value=(mock.Mock(), _Context()))
        sent, queue = [], list(results)

        def send(page, url, message, allow_connect=True, cv_path=None):
            sent.append(url)
            return dict(queue.pop(0))

        if convos is None:
            convos = KnownConversations(names={"someone else entirely"}, ok=True)
        self.follow_up = mock.Mock(return_value=follow_up)
        collect = mock.Mock(return_value=[dict(j) for j in jobs])
        # поиск людей в компании: company_people(hr) → список; по умолчанию никого
        self.company_search = mock.Mock(
            side_effect=lambda page, job, hr=True: list((company_people or (lambda hr: []))(hr)))
        # запрет сна: настоящий caffeinate висел бы до конца всех тестов
        self.keep_awake = mock.Mock(return_value=None)
        patches = {
            "WORK_HOURS_START": 0, "WORK_HOURS_END": 24,
            "MIN_DELAY_SECONDS": 0, "MAX_DELAY_SECONDS": 0,
            "keep_awake": self.keep_awake,
            "check_model": check_model,       # настоящий API тестам не нужен
            "sync_playwright": lambda: _Playwright(),
            "get_browser_context": self.browser,
            "_close": lambda *_: None,
            "login": lambda *_: None,
            "is_logged_in": lambda *_: True,
            "fetch_conversation_names": lambda *_: convos,
            "follow_up_accepted": self.follow_up,
            "get_connects_last_week": lambda: connects_week,
            "collect_all_jobs": collect,
            "score_job_relevance": lambda jobs, *_: jobs,
            "load_job_page": lambda *_: True,
            "assess_fit": lambda *_: dict(fit or {"verdict": "fit", "reason": ""}),
            "hiring_team_from_page": lambda *_: [dict(p) for p in people],
            "find_company_contacts": self.company_search,
            "generate_message": lambda **_: "text",
            "generate_referral_message": lambda **_: "text",
            "send_connection_request": send,
            "is_blocked": lambda *_: False,
            # Тесты не должны слать настоящие сообщения в настоящий Telegram
            # человека, даже если в его config.py стоят настоящие токен и
            # chat_id: пустые значения отключают отправку (см. telegram_notify).
            "TELEGRAM_BOT_TOKEN": "",
            "TELEGRAM_CHAT_ID": "",
        }
        out = io.StringIO()
        with contextlib.ExitStack() as stack:
            for name, value in patches.items():
                stack.enter_context(mock.patch.object(main, name, value))
            stack.enter_context(mock.patch.object(main.time, "sleep", lambda *_: None))
            stack.enter_context(contextlib.redirect_stdout(out))
            main.main()
        return out.getvalue(), sent, collect


class InviteLimit(MainFlow):
    def test_exhausted_limit_skips_new_people_entirely(self):
        # раньше: письмо каждому (вызов модели), отказ, и после пяти —
        # «похоже, что-то сломалось»
        out, sent, collect = self.run_main(connects_week=80, jobs=[_job(1)],
                                           people=[_person(1)], results=[CONNECT])
        self.assertEqual(sent, [])
        collect.assert_not_called()                 # и вакансии не собираем
        self.assertIn("Недельный лимит приглашений исчерпан", out)
        self.assertNotIn("неудач подряд", out)

    def test_limit_running_out_mid_run_stops_new_contacts(self):
        out, sent, _ = self.run_main(connects_week=79, jobs=[_job(1), _job(2)],
                                     people=[_person(1), _person(2)],
                                     results=[CONNECT, CONNECT, CONNECT])
        self.assertEqual(sent, ["https://www.linkedin.com/in/p1/"])
        self.assertIn("исчерпан посреди прогона", out)


class RunCaps(MainFlow):
    """Щадящий режим: объём одного прогона ограничен (после 16.11)."""

    def jobs(self, n):
        return [{"url": f"https://www.linkedin.com/jobs/view/{i}/", "title": "Business Analyst",
                 "company": f"Company {i}", "location": "Dubai", "description": "",
                 "recruiters": []} for i in range(n)]

    def test_no_more_than_the_cap_of_vacancy_pages(self):
        with mock.patch.object(main, "MAX_JOBS_PER_RUN", 4):
            out, sent, _ = self.run_main(jobs=self.jobs(10))
        self.assertEqual(out.count("Загружаю вакансию"), 4)
        self.assertIn("Потолок вакансий за прогон (4)", out)
        self.assertEqual(sent, [])

    def test_people_search_cap_stops_before_a_job_is_marked_empty(self):
        done = [0]

        def company_people(hr):
            done[0] += 4                      # вакансия без рекрутеров — четыре поиска
            return []
        marked = mock.Mock()
        with mock.patch.object(main, "MAX_PEOPLE_SEARCHES_PER_RUN", 10), \
             mock.patch.object(main, "people_searches_done", lambda: done[0]), \
             mock.patch.object(main, "mark_job", marked):
            out, sent, _ = self.run_main(jobs=self.jobs(8), company_people=company_people)
        # 0 и 4 поиска — берём вакансию, при 8 четыре уже не помещаются в 10
        self.assertEqual(self.company_search.call_count, 2)
        self.assertEqual(marked.call_count, 2)
        self.assertEqual(out.count("Загружаю вакансию"), 2)
        self.assertIn("Потолок поисков людей за прогон: открыто 8 из 10", out)

    def test_budget_spent_on_follow_up_skips_the_search(self):
        with mock.patch.object(main, "MAX_ACTIONS_PER_RUN", 3):
            out, sent, collect = self.run_main(jobs=self.jobs(3), follow_up=(1, 3))
        collect.assert_not_called()
        self.assertIn("вакансии не собираю", out)
        self.assertEqual(sent, [])


class KeepAwake(MainFlow):
    """03.10 Mac уснул посреди сбора переписок; раньше спасал только запуск
    под caffeinate вручную."""

    def test_run_asks_the_mac_to_stay_awake(self):
        self.run_main(jobs=[_job(1)], people=[_person(1)], results=[CONNECT])
        self.keep_awake.assert_called_once()

    def test_run_that_exits_at_once_does_not(self):
        with mock.patch.object(main, "get_today_count", lambda: 10 ** 6):
            out, _, _ = self.run_main()
        self.assertIn("Дневной лимит сообщений достигнут", out)
        self.keep_awake.assert_not_called()

    def test_caffeinate_is_tied_to_the_bot_process(self):
        # -w <pid>: caffeinate выходит вместе с ботом, запрет сна не зависает
        with mock.patch.object(main.sys, "platform", "darwin"), \
                mock.patch.object(main.subprocess, "Popen") as popen:
            self.assertIs(main.keep_awake(), popen.return_value)
        args = popen.call_args[0][0]
        self.assertEqual(args, ["caffeinate", "-i", "-w", str(os.getpid())])

    def test_not_a_mac_or_no_caffeinate_does_not_break_the_run(self):
        with mock.patch.object(main.sys, "platform", "linux"), \
                mock.patch.object(main.subprocess, "Popen") as popen:
            self.assertIsNone(main.keep_awake())
        popen.assert_not_called()
        out = io.StringIO()
        with mock.patch.object(main.sys, "platform", "darwin"), \
                mock.patch.object(main.subprocess, "Popen", side_effect=FileNotFoundError("caffeinate")), \
                contextlib.redirect_stdout(out):
            self.assertIsNone(main.keep_awake())
        self.assertIn("Mac может уснуть", out.getvalue())


class ModelAccess(MainFlow):
    def test_unavailable_model_stops_before_the_browser(self):
        # 03.11: организация приостановлена (403) — LinkedIn даже не открываем
        with self.assertRaises(ModelUnavailable):
            self.run_main(jobs=[_job(1)], people=[_person(1)], results=[CONNECT],
                          model_ok=False)
        self.browser.assert_not_called()

    def test_available_model_runs_as_usual(self):
        out, sent, _ = self.run_main(jobs=[_job(1)], people=[_person(1)], results=[CONNECT])
        self.assertIn("Модель отвечает", out)
        self.assertEqual(sent, ["https://www.linkedin.com/in/p1/"])


class ConversationList(MainFlow):
    def test_truncated_list_stops_before_any_outreach(self):
        # 03.10: Mac уснул посреди сбора — 84 диалога вместо ~480
        Path("convos_state.json").write_text('{"count": 481}')
        cut = KnownConversations(names={f"person {i}" for i in range(84)}, ok=True)
        out, sent, collect = self.run_main(jobs=[_job(1)], people=[_person(1)],
                                           results=[CONNECT], convos=cut)
        self.follow_up.assert_not_called()          # ни дожима
        collect.assert_not_called()                 # ни вакансий
        self.assertEqual(sent, [])
        self.assertIn("собран не целиком", out)
        self.assertIn("прогон остановлен", out)

    def test_count_is_remembered_and_slow_decline_passes(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(main.conversations_look_complete(481))     # первый сбор
            self.assertFalse(main.conversations_look_complete(84))     # обрыв
            self.assertTrue(main.conversations_look_complete(470))     # пара в архиве
            self.assertFalse(main.conversations_look_complete(400))    # от 470 — обрыв
        self.assertIn('"count": 470', Path(main.CONVOS_STATE_FILE).read_text())


class PeerNextToRecruiters(MainFlow):
    PEER = {"name": "Peer Colleague", "url": "https://www.linkedin.com/in/peer/",
            "role": "Business Analyst", "contact_type": "referral"}
    HR = {"name": "Hr Person", "url": "https://www.linkedin.com/in/hr/",
          "role": "Recruiter", "contact_type": "hr"}

    def people(self, hr):
        return [self.PEER] if not hr else [self.HR, self.PEER]

    def logged(self):
        with open(logger.LOG_FILE, encoding="utf-8") as f:
            return {r["recruiter_url"].rstrip("/").rsplit("/", 1)[1]: r["contact_type"]
                    for r in __import__("csv").DictReader(f)}

    def test_peer_is_added_to_the_hiring_team(self):
        # 15.11: с рекрутерами вакансий разговор не завязался ни разу (0 из 16),
        # с коллегами — 13 из 31; раньше при рекрутерах коллегу не искали
        out, sent, _ = self.run_main(jobs=[_job(1)], people=[_person(1)],
                                     results=[CONNECT, CONNECT], company_people=self.people)
        self.assertEqual(sent, ["https://www.linkedin.com/in/p1/",
                                "https://www.linkedin.com/in/peer/"])
        self.assertEqual(self.company_search.call_args.kwargs, {"hr": False})   # без второго HR
        self.assertEqual(self.logged(), {"p1": "recruiter", "peer": "referral"})

    def test_no_peer_found_keeps_the_recruiters(self):
        out, sent, _ = self.run_main(jobs=[_job(1)], people=[_person(1)], results=[CONNECT])
        self.assertEqual(sent, ["https://www.linkedin.com/in/p1/"])
        self.assertNotIn("HR в компании не найден", out)

    def test_recruiter_found_again_as_peer_is_written_once(self):
        same = dict(_person(1), contact_type="referral")
        out, sent, _ = self.run_main(jobs=[_job(1)], people=[_person(1)], results=[CONNECT],
                                     company_people=lambda hr: [same])
        self.assertEqual(sent, ["https://www.linkedin.com/in/p1/"])

    def test_without_hiring_team_hr_and_peer_as_before(self):
        out, sent, _ = self.run_main(jobs=[_job(1)], people=[], results=[CONNECT, CONNECT],
                                     company_people=self.people)
        self.assertEqual(sent, ["https://www.linkedin.com/in/hr/",
                                "https://www.linkedin.com/in/peer/"])
        self.assertEqual(self.company_search.call_args.kwargs, {})


class FailStreak(MainFlow):
    def setUp(self):
        super().setUp()
        # здесь проверяется серия неудач, а не потолок обращений щадящего режима
        cap = mock.patch.object(main, "MAX_ACTIONS_PER_RUN", 30)
        cap.start()
        self.addCleanup(cap.stop)

    def test_pending_invites_are_not_a_breakage(self):
        # у шестерых подряд приглашение уже висит — это не поломка
        people = [_person(n) for n in range(1, 7)]
        out, sent, _ = self.run_main(jobs=[_job(1)], people=people, results=[PENDING] * 6)
        self.assertEqual(len(sent), 6)
        self.assertNotIn("неудач подряд", out)

    def test_real_failures_still_stop_the_run(self):
        people = [_person(n) for n in range(1, 8)]
        fail = {"success": False, "reason": "Чат не подтверждён"}
        out, sent, _ = self.run_main(jobs=[_job(1), _job(2)], people=people,
                                     results=[fail] * 7)
        self.assertEqual(len(sent), main.MAX_FAIL_STREAK)
        self.assertIn("неудач подряд", out)

    def test_unverified_vacancy_is_not_written_about(self):
        # Claude не ответил на проверку соответствия — людям не пишем,
        # вакансию не помечаем, чтобы она вернулась в следующий прогон
        marks = mock.Mock()
        with mock.patch.object(main, "mark_job", marks), \
             mock.patch.object(main, "get_job_fit", lambda *_: None):
            out, sent, _ = self.run_main(
                jobs=[_job(1)], people=[_person(1)], results=[CONNECT],
                fit={"verdict": "unknown", "reason": "проверка не удалась"})
        self.assertEqual(sent, [])
        marks.assert_not_called()
        self.assertIn("проверить не удалось", out)

    def test_unconfirmed_letter_is_not_repeated_in_the_same_run(self):
        # Тот же рекрутер в двух вакансиях. Первое письмо: Send нажата, исход
        # неизвестен — второго письма через другую вакансию быть не должно.
        unsure = {"success": False, "action": "message", "uncertain": True,
                  "reason": "Отправка не подтверждена: поле ввода исчезло"}
        out, sent, _ = self.run_main(jobs=[_job(1), _job(2)], people=[_person(1)],
                                     results=[unsure, CONNECT])
        self.assertEqual(sent, [_person(1)["url"]])


class JobSelection(MainFlow):
    def test_filters_and_interleaves_directions(self):
        def job(n, title, company="Acme", location="Dubai (On-site)"):
            return {"url": f"https://www.linkedin.com/jobs/view/{n}/", "title": title,
                    "company": company, "location": location}
        found = [
            job(1, "Business Analyst"),
            job(2, "Sales Manager"),                              # не по направлению
            job(3, "Project Manager", company="AECOM"),           # стройка
            job(4, "Business Analyst", location="Dubai (Remote)"),
            job(5, "Junior Business Analyst"),                    # ниже уровня
            job(6, "IT Project Manager"),
            job(7, "Senior Business Analyst"),                    # уже отработана
            job(8, "Senior Business Analyst"),
            job(9, "Senior SAP Business Analyst"),                # платформа в названии
            job(10, "Services Program Analyst, Dubai, 2027"),     # набор на будущий год
        ]
        logger.mark_job("https://www.linkedin.com/jobs/view/7/", "done")
        with mock.patch.object(main, "score_job_relevance", lambda jobs, *_: jobs), \
             mock.patch.object(main, "EXCLUDE_REMOTE_JOBS", True), \
             contextlib.redirect_stdout(io.StringIO()):
            got = main.select_jobs(found)
        # направления чередуются: BA, PM, BA; 9 и 10 отсеяны по названию
        self.assertEqual([j["url"].rstrip("/").rsplit("/", 1)[1] for j in got], ["1", "6", "8"])
        self.assertEqual([j["direction"] for j in got], ["ba", "pm", "ba"])

    def test_dry_run_selects_like_the_real_run(self):
        import dry_run
        self.assertIs(dry_run.select_jobs, main.select_jobs)


class _TempLog(unittest.TestCase):
    """Лог и память — во временной папке: дожим читает log.csv сам
    (сверка неподтверждённых приглашений), настоящий лог тестам не нужен."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self._saved = (logger.LOG_FILE, logger.JOBS_STATE_FILE)
        logger.LOG_FILE = os.path.join(self.dir, "log.csv")
        logger.JOBS_STATE_FILE = os.path.join(self.dir, "jobs_state.json")

    def tearDown(self):
        logger.LOG_FILE, logger.JOBS_STATE_FILE = self._saved
        shutil.rmtree(self.dir)


class FollowUpSchedule(_TempLog):
    TODAY = main.date(2026, 9, 28)

    def rec(self, days_ago):
        return {"invited": (self.TODAY - timedelta(days=days_ago)).isoformat()}

    def test_schedule(self):
        due = lambda d: main.due_for_check(self.rec(d), self.TODAY)
        for d in (0, 1, 12, 20):
            self.assertTrue(due(d), d)              # первые три недели — каждый прогон
        self.assertEqual([d for d in range(21, 60) if due(d)],
                         [21, 28, 35, 42, 49, 56])  # дальше — раз в неделю
        for d in (60, 90, 400):
            self.assertFalse(due(d), d)             # потом — не проверяем
        self.assertTrue(main.due_for_check({}, self.TODAY))   # без даты — как раньше

    def test_resting_invites_are_not_visited(self):
        # у всех приглашения старые и сегодня не их день: на профили не ходим
        old = [dict(url=f"https://www.linkedin.com/in/o{n}/", name=f"Old Person{n}",
                    job_title="Business Analyst", invited="2026-08-01") for n in range(5)]
        page = mock.Mock()
        # список отправленных не собрался — работает прежнее расписание
        with mock.patch.object(main, "get_pending_connect_records", return_value=old), \
             mock.patch.object(main, "fetch_pending_invitations",
                               return_value=PendingInvites()), \
             mock.patch.object(main, "date", mock.Mock(today=lambda: self.TODAY,
                                                       fromisoformat=main.date.fromisoformat)), \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main.follow_up_accepted(page, 10, set(), None), (0, 0))
        page.goto.assert_not_called()


class FollowUpBySentList(_TempLog):
    """Профиль открываем только у тех, кого нет среди висящих приглашений."""

    def rec(self, slug):
        return dict(url=f"https://www.linkedin.com/in/{slug}/", name=slug.replace("-", " ").title(),
                    job_title="Business Analyst", company="Acme", direction="ba",
                    job_url="https://www.linkedin.com/jobs/view/1/", contact_type="hr",
                    invited=main.date.today().isoformat())

    def test_only_missing_profiles_are_visited(self):
        recs = [self.rec("waiting-one"), self.rec("accepted-two"), self.rec("withdrawn-three")]
        visited = []
        page = mock.Mock()
        page.goto.side_effect = lambda url, **_: visited.append(url)
        degree = {"accepted-two": "1st", "withdrawn-three": "2nd"}
        log = mock.Mock()
        send = mock.Mock(return_value={"success": True, "action": "message", "reason": "ok"})
        patches = {
            "get_pending_connect_records": lambda: recs,
            "fetch_pending_invitations": lambda *_: PendingInvites({"waiting-one"}, 1, ok=True),
            "check_session": lambda *_: None, "dismiss_popups": lambda *_: None,
            "human_delay": lambda *_: None, "is_blocked": lambda *_: False,
            "get_connection_degree": lambda *_: degree[visited[-1].rstrip("/").rsplit("/", 1)[1]],
            "get_btn_type": lambda *_: "connect",
            "job_status": lambda *_: {"closed": False, "verdict": "fit", "reason": ""},
            "generate_followup_message": lambda **_: "text",
            "send_via_message": send, "write_log": log,
            "MIN_DELAY_SECONDS": 0, "MAX_DELAY_SECONDS": 0,
        }
        with contextlib.ExitStack() as stack:
            for name, value in patches.items():
                stack.enter_context(mock.patch.object(main, name, value))
            stack.enter_context(mock.patch.object(main.time, "sleep", lambda *_: None))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            delivered, _ = main.follow_up_accepted(
                page, 10, set(), KnownConversations(names={"nobody at all"}, ok=True))
        # висящее приглашение — профиль не открываем
        self.assertEqual(visited, ["https://www.linkedin.com/in/accepted-two/",
                                   "https://www.linkedin.com/in/withdrawn-three/"])
        # принявшему — письмо
        self.assertEqual(delivered, 1)
        self.assertEqual(send.call_args.args[1], "https://www.linkedin.com/in/accepted-two/")
        # отозванное приглашение — снят с очереди, письма нет
        closed = [c for c in log.call_args_list if c.args[4] == "closed"]
        self.assertEqual([c.args[0]["recruiter_url"] for c in closed],
                         ["https://www.linkedin.com/in/withdrawn-three/"])

    def test_unverified_vacancy_postpones_the_letter(self):
        # принял приглашение, но вакансию проверить не удалось — письмо ждёт
        recs = [self.rec("accepted-two")]
        page, log = mock.Mock(), mock.Mock()
        send = mock.Mock(return_value={"success": True, "action": "message", "reason": "ok"})
        sent_urls = set()
        unknown = {"closed": False, "verdict": "unknown",
                   "reason": "страница вакансии не загрузилась"}
        patches = {
            "get_pending_connect_records": lambda: recs,
            "fetch_pending_invitations": lambda *_: PendingInvites(set(), 0, ok=True),
            "check_session": lambda *_: None, "dismiss_popups": lambda *_: None,
            "human_delay": lambda *_: None, "is_blocked": lambda *_: False,
            "get_connection_degree": lambda *_: "1st",
            "get_btn_type": lambda *_: "message",
            "job_status": lambda *_: unknown,
            "generate_followup_message": lambda **_: "text",
            "send_via_message": send, "write_log": log,
        }
        out = io.StringIO()
        with contextlib.ExitStack() as stack:
            for name, value in patches.items():
                stack.enter_context(mock.patch.object(main, name, value))
            stack.enter_context(contextlib.redirect_stdout(out))
            delivered, _ = main.follow_up_accepted(
                page, 10, sent_urls, KnownConversations(names={"nobody at all"}, ok=True))
        send.assert_not_called()
        self.assertEqual(delivered, 0)
        # не снят с очереди: ни строки в журнале, ни отметки «не трогать»
        log.assert_not_called()
        self.assertEqual(sent_urls, set())
        self.assertIn("отложу", out.getvalue())

    def test_closing_needs_a_read_profile_without_pending(self):
        # кнопка Connect спрятана в More (unknown) — всё равно снимаем;
        # профиль показывает Pending или не прочитан — не трогаем
        cases = {"hidden-connect": ("2nd", "unknown", True),
                 "shows-pending": ("2nd", "pending", False),
                 "not-read": ("", "unknown", False),
                 "far-away": ("3rd+", "unknown", True)}
        recs = [self.rec(slug) for slug in cases]
        visited, log = [], mock.Mock()
        page = mock.Mock()
        page.goto.side_effect = lambda url, **_: visited.append(url)
        slug = lambda: visited[-1].rstrip("/").rsplit("/", 1)[1]
        with mock.patch.object(main, "get_pending_connect_records", lambda: recs), \
             mock.patch.object(main, "fetch_pending_invitations",
                               lambda *_: PendingInvites(set(), 0, ok=True)), \
             mock.patch.object(main, "check_session", lambda *_: None), \
             mock.patch.object(main, "dismiss_popups", lambda *_: None), \
             mock.patch.object(main, "human_delay", lambda *_: None), \
             mock.patch.object(main, "is_blocked", lambda *_: False), \
             mock.patch.object(main, "get_connection_degree", lambda *_: cases[slug()][0]), \
             mock.patch.object(main, "get_btn_type", lambda *_: cases[slug()][1]), \
             mock.patch.object(main, "write_log", log), \
             contextlib.redirect_stdout(io.StringIO()):
            main.follow_up_accepted(page, 10, set(),
                                    KnownConversations(names={"nobody at all"}, ok=True))
        closed = {c.args[0]["recruiter_url"].rstrip("/").rsplit("/", 1)[1]
                  for c in log.call_args_list if c.args[4] == "closed"}
        self.assertEqual(closed, {s for s, (_, _, close) in cases.items() if close})

    def test_no_more_than_a_handful_of_profiles_per_run(self):
        # 16.11: после отзыва сорока приглашений бот открыл 42 профиля подряд
        from datetime import timedelta
        today = main.date.today()
        recs = []
        for i in range(40):
            r = self.rec(f"person-{i:02d}")
            r["invited"] = (today - timedelta(days=40 - i)).isoformat()   # последние — свежие
            recs.append(r)
        recs[3]["invited"] = ""                                           # дата неизвестна
        visited, pauses, log = [], [], mock.Mock()
        page = mock.Mock()
        page.goto.side_effect = lambda url, **_: visited.append(url)
        out = io.StringIO()
        with mock.patch.object(main, "get_pending_connect_records", lambda: recs), \
             mock.patch.object(main, "fetch_pending_invitations",
                               lambda *_: PendingInvites(set(), 0, ok=True)), \
             mock.patch.object(main, "check_session", lambda *_: None), \
             mock.patch.object(main, "dismiss_popups", lambda *_: None), \
             mock.patch.object(main, "human_delay", lambda *a: pauses.append(a)), \
             mock.patch.object(main, "is_blocked", lambda *_: False), \
             mock.patch.object(main, "get_connection_degree", lambda *_: "2nd"), \
             mock.patch.object(main, "get_btn_type", lambda *_: "connect"), \
             mock.patch.object(main, "write_log", log), \
             contextlib.redirect_stdout(out):
            main.follow_up_accepted(page, 10, set(),
                                    KnownConversations(names={"nobody at all"}, ok=True))
        limit = main.FOLLOW_UP_CHECKS_PER_RUN
        self.assertEqual(len(visited), limit)
        # свежие приглашения — первыми, запись без даты — в хвосте
        slugs = [u.rstrip("/").rsplit("/", 1)[1] for u in visited]
        self.assertEqual(slugs, [f"person-{i:02d}" for i in range(39, 39 - limit, -1)])
        self.assertIn(f"остальных {40 - limit} проверю в следующие прогоны", out.getvalue())
        # между профилями пауза длиннее, чем после загрузки страницы
        self.assertEqual(pauses.count((4, 8)), limit - 1)

    def test_short_queue_is_checked_whole_in_its_own_order(self):
        recs = [self.rec(f"person-{i}") for i in range(main.FOLLOW_UP_CHECKS_PER_RUN)]
        visited = []
        page = mock.Mock()
        page.goto.side_effect = lambda url, **_: visited.append(url)
        with mock.patch.object(main, "get_pending_connect_records", lambda: recs), \
             mock.patch.object(main, "fetch_pending_invitations",
                               lambda *_: PendingInvites(set(), 0, ok=True)), \
             mock.patch.object(main, "check_session", lambda *_: None), \
             mock.patch.object(main, "dismiss_popups", lambda *_: None), \
             mock.patch.object(main, "human_delay", lambda *_: None), \
             mock.patch.object(main, "is_blocked", lambda *_: False), \
             mock.patch.object(main, "get_connection_degree", lambda *_: "2nd"), \
             mock.patch.object(main, "get_btn_type", lambda *_: "connect"), \
             mock.patch.object(main, "write_log", mock.Mock()), \
             contextlib.redirect_stdout(io.StringIO()):
            main.follow_up_accepted(page, 10, set(),
                                    KnownConversations(names={"nobody at all"}, ok=True))
        self.assertEqual(visited, [r["url"] for r in recs])

    def test_partial_sent_list_never_closes_anyone(self):
        # список собран не целиком: отсутствие в нём ничего не значит
        recs = [self.rec("missing-one")]
        page, log = mock.Mock(), mock.Mock()
        with mock.patch.object(main, "get_pending_connect_records", lambda: recs), \
             mock.patch.object(main, "fetch_pending_invitations",
                               lambda *_: PendingInvites({"someone"}, 30, ok=False)), \
             mock.patch.object(main, "check_session", lambda *_: None), \
             mock.patch.object(main, "dismiss_popups", lambda *_: None), \
             mock.patch.object(main, "human_delay", lambda *_: None), \
             mock.patch.object(main, "is_blocked", lambda *_: False), \
             mock.patch.object(main, "get_connection_degree", lambda *_: "2nd"), \
             mock.patch.object(main, "get_btn_type", lambda *_: "connect"), \
             mock.patch.object(main, "write_log", log), \
             contextlib.redirect_stdout(io.StringIO()):
            main.follow_up_accepted(page, 10, set(),
                                    KnownConversations(names={"nobody at all"}, ok=True))
        log.assert_not_called()


class UnconfirmedInvites(_TempLog):
    """Профиль не показал Pending, а приглашение ушло — вернуть в очередь."""

    def test_sent_invite_returns_to_queue(self):
        logger.init_log()
        job = {"company": "Halian", "title": "Business Analyst", "url": "https://x/jobs/view/1/",
               "direction": "ba"}
        fail = "Клик прошёл, но LinkedIn не показал Pending — запрос НЕ отправлен"
        for slug in ("mairaj-khan", "really-not-sent"):
            logger.write_log(dict(job, recruiter_name=slug.replace("-", " ").title(),
                                  recruiter_url=f"https://www.linkedin.com/in/{slug}/",
                                  contact_type="hr"), "письмо", False, fail, "")
        self.assertEqual(logger.get_pending_connect_records(), [])     # выпали из очереди
        page = mock.Mock()
        sent_urls = set()
        with mock.patch.object(main, "fetch_pending_invitations",
                               lambda *_: PendingInvites({"mairaj-khan"}, 1, ok=True)), \
             contextlib.redirect_stdout(io.StringIO()):
            main.follow_up_accepted(page, 10, sent_urls,
                                    KnownConversations(names={"nobody at all"}, ok=True))
        # фаза вакансий в этом же прогоне не должна счесть его новым
        self.assertEqual(sent_urls, {"https://www.linkedin.com/in/mairaj-khan/"})
        queue = {r["url"]: r for r in logger.get_pending_connect_records()}
        # среди висящих — вернулся в очередь, с письмом и типом контакта
        self.assertIn("https://www.linkedin.com/in/mairaj-khan/", queue)
        self.assertEqual(queue["https://www.linkedin.com/in/mairaj-khan/"]["contact_type"], "hr")
        self.assertEqual(queue["https://www.linkedin.com/in/mairaj-khan/"]["message"], "письмо")
        # не среди висящих — приглашение и правда не ушло, в очередь не ставим
        self.assertNotIn("https://www.linkedin.com/in/really-not-sent/", queue)
        # возвращённое — «ожидает», в недельный лимит сегодня не идёт
        self.assertEqual(logger.get_connects_last_week(), 0)
        self.assertEqual(logger.get_unconfirmed_connect_records()[0]["recruiter_url"],
                         "https://www.linkedin.com/in/really-not-sent/")


class ReplyTracking(_TempLog):
    """Кто ответил на письмо — по списку переписок, без захода в диалоги."""

    LETTER = "Hi there,\n\nI came across the Business Analyst role at Acme and would like to apply."

    def setUp(self):
        super().setUp()
        logger.init_log()

    def letter(self, name, kind="referral", slug=None):
        slug = slug or name.lower().replace(" ", "-").replace(".", "")
        logger.write_log({"company": "Acme", "title": "Business Analyst",
                          "url": "https://x/jobs/view/1/", "recruiter_name": name,
                          "recruiter_url": f"https://www.linkedin.com/in/{slug}/",
                          "contact_type": kind, "direction": "ba"},
                         self.LETTER, True, "ok", "message")

    def run_replies(self, previews):
        known = KnownConversations(names=set(previews), ok=True, previews=previews)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            main.record_replies(known)
        return out.getvalue()

    def marks(self):
        with open(logger.LOG_FILE, encoding="utf-8") as f:
            return [(r["recruiter"], r["action"], r["message"])
                    for r in __import__("csv").DictReader(f) if r["status"].startswith("💬")]

    def test_reply_talk_and_silence(self):
        for name in ("Replied Person", "Talked Person", "Silent Person", "Not Listed"):
            self.letter(name)
        out = self.run_replies({"replied person": "Replied: Sure, send your CV",
                                "talked person": "You: Thank you!",
                                "silent person": "You sent an attachment"})
        self.assertEqual(self.marks(), [("Replied Person", "reply", "Replied: Sure, send your CV"),
                                        ("Talked Person", "talk", "")])
        self.assertIn("Новые ответы на письма: 1", out)
        self.assertIn("Sure, send your CV", out)
        self.assertIn("Talked Person", out)
        self.assertNotIn("Silent Person", out)
        # «был разговор» в ответы не засчитывается
        self.assertEqual(logger.reply_stats()["replied"], 1)
        self.assertEqual(logger.reply_stats()["talked"], 1)

    def test_marked_once_and_reminded_while_unanswered(self):
        self.letter("Replied Person")
        previews = {"replied person": "Replied: Sure, send your CV"}
        self.run_replies(previews)
        out = self.run_replies(previews)                 # следующий прогон
        self.assertEqual(len(self.marks()), 1)           # вторая отметка не пишется
        self.assertNotIn("Новые ответы", out)
        self.assertIn("ты им пока не написал: Replied Person", out)
        # ты ответил — напоминание уходит, отметка остаётся
        out = self.run_replies({"replied person": "You: Sent, thanks"})
        self.assertEqual(out, "")
        self.assertEqual(len(self.marks()), 1)

    def test_talk_becomes_reply_when_the_answer_is_seen(self):
        self.letter("Talked Person")
        self.run_replies({"talked person": "You: Thank you!"})
        out = self.run_replies({"talked person": "Talked: Call me tomorrow"})
        self.assertEqual([m[1] for m in self.marks()], ["talk", "reply"])
        self.assertIn("Новые ответы на письма: 1", out)
        self.assertEqual(logger.reply_stats()["replied"], 1)     # человек один
        self.run_replies({"talked person": "Talked: Call me tomorrow"})
        self.assertEqual(len(self.marks()), 2)

    def test_two_people_with_one_name_are_not_guessed(self):
        self.letter("Mohammed Imran", slug="mohammed-imran-1")
        self.letter("Mohammed Imran", slug="mohammed-imran-2")
        self.assertEqual(self.run_replies({"mohammed imran": "Mohammed: Hello"}), "")
        self.assertEqual(self.marks(), [])

    def test_dirty_name_from_search_is_matched(self):
        self.letter("Bogdan K. is open to workBogdan K.", slug="bogdan-k")
        self.run_replies({"bogdan klimenko": "Bogdan: Спасибо!"})
        self.assertEqual([m[1] for m in self.marks()], ["reply"])


class ReplyTrackingInRun(MainFlow):
    def test_broken_tracking_does_not_stop_the_run(self):
        with mock.patch.object(main, "record_replies", side_effect=RuntimeError("boom")):
            out, sent, _ = self.run_main(jobs=[_job(1)], people=[_person(1)], results=[CONNECT])
        self.assertIn("Ответы на письма не посчитаны", out)
        self.assertEqual(sent, ["https://www.linkedin.com/in/p1/"])


if __name__ == "__main__":
    unittest.main()
