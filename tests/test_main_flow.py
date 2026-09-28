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
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import logger                                        # noqa: E402
import main                                          # noqa: E402
from linkedin_sender import KnownConversations       # noqa: E402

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

    def run_main(self, *, connects_week=0, jobs=(), people=(), results=()):
        """Прогон main() с подменами → (вывод, кому ушли обращения, сбор вакансий)."""
        sent, queue = [], list(results)

        def send(page, url, message, allow_connect=True, cv_path=None):
            sent.append(url)
            return dict(queue.pop(0))

        collect = mock.Mock(return_value=[dict(j) for j in jobs])
        patches = {
            "WORK_HOURS_START": 0, "WORK_HOURS_END": 24,
            "MIN_DELAY_SECONDS": 0, "MAX_DELAY_SECONDS": 0,
            "sync_playwright": lambda: _Playwright(),
            "get_browser_context": lambda pw: (mock.Mock(), _Context()),
            "_close": lambda *_: None,
            "login": lambda *_: None,
            "is_logged_in": lambda *_: True,
            "fetch_conversation_names":
                lambda *_: KnownConversations(names={"someone else entirely"}, ok=True),
            "follow_up_accepted": lambda *_: (0, 0),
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


if __name__ == "__main__":
    unittest.main()
