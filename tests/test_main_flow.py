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
from linkedin_sender import KnownConversations, PendingInvites   # noqa: E402
from message_gen import ModelUnavailable                         # noqa: E402

CONNECT = {"success": True, "action": "connect", "reason": "Connect-запрос отправлен"}
PENDING = {"success": False, "action": "pending", "reason": "Connect-запрос уже висит (Pending)"}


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
        os.chdir(self.dir)                  # замок, runs/, cookies — сюда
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
                 model_ok=True):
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
        self.follow_up = mock.Mock(return_value=(0, 0))
        collect = mock.Mock(return_value=[dict(j) for j in jobs])
        patches = {
            "WORK_HOURS_START": 0, "WORK_HOURS_END": 24,
            "MIN_DELAY_SECONDS": 0, "MAX_DELAY_SECONDS": 0,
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
            "assess_fit": lambda *_: {"verdict": "fit", "reason": ""},
            "hiring_team_from_page": lambda *_: [dict(p) for p in people],
            "generate_message": lambda **_: "text",
            "send_connection_request": send,
            "is_blocked": lambda *_: False,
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


class FailStreak(MainFlow):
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
        ]
        logger.mark_job("https://www.linkedin.com/jobs/view/7/", "done")
        with mock.patch.object(main, "score_job_relevance", lambda jobs, *_: jobs), \
             mock.patch.object(main, "EXCLUDE_REMOTE_JOBS", True), \
             contextlib.redirect_stdout(io.StringIO()):
            got = main.select_jobs(found)
        # направления чередуются: BA, PM, BA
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


if __name__ == "__main__":
    unittest.main()
