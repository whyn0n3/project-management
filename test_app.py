"""Seven acceptance cases. Each test starts with the same demo records."""
from contextlib import contextmanager
from datetime import date
from http.cookiejar import CookieJar
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, build_opener
import re
import unittest

from app import App
import storage as store

TODAY = date(2026, 12, 3)


class Client:
    def __init__(self, base):
        self.base = base
        self.opener = build_opener(HTTPCookieProcessor(CookieJar()))
        self.csrf = ""

    def go(self, path, form=None):
        data = None
        if form is not None:
            data = urlencode({**form, "csrf": self.csrf}, doseq=True).encode()
        try:
            response = self.opener.open(self.base + path, data=data, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            markup = response.read().decode()
            token = re.search(r'name="csrf" value="([^"]+)"', markup)
            if token:
                self.csrf = token[1]
            return response.status, markup

    def login(self, name):
        return self.go("/login", {"login": name, "password": store.DEMO_PASSWORD})


class Acceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.seed = Path(cls.temp.name) / "seed.sqlite3"
        store.initialize(cls.seed, TODAY)

    def setUp(self):
        self.path = Path(self.temp.name) / f"{self._testMethodName}.sqlite3"
        copyfile(self.seed, self.path)

    @contextmanager
    def server(self):
        with App(("127.0.0.1", 0), self.path, lambda: TODAY) as app:
            app.RequestHandlerClass.log_message = lambda *args: None
            thread = Thread(target=app.serve_forever)
            thread.start()
            try:
                yield f"http://127.0.0.1:{app.server_port}"
            finally:
                app.shutdown()
                thread.join()

    def test_01_create_project(self):
        with self.server() as base:
            client = Client(base)
            self.assertEqual(client.login("manager")[0], 200)
            status, body = client.go("/project/new", {
                "title": "План защиты", "start": "2026-12-03", "end": "2026-12-09",
                "member": ["2", "3"],
            })
            self.assertEqual(status, 200)
            for name in ("План защиты", "Анна Белова", "Иван Котов", "09.12.2026"):
                self.assertIn(name, body)

    def test_02_create_task(self):
        with self.server() as base:
            client = Client(base)
            client.login("manager")
            status, body = client.go("/project/1/task/new", {
                "title": "Собрать презентацию", "assignee": "2", "due": "2026-12-07",
                "priority": "high", "status": "todo",
            })
            self.assertEqual(status, 200)
            row = next(
                (row for row in body.split("</tr>") if "<strong>Собрать презентацию</strong>" in row),
                "",
            )
            self.assertTrue(row, "Новая задача отсутствует в таблице")
            for value in ("Анна Белова", "07.12.2026", "Высокий", 'value="todo" selected'):
                self.assertIn(value, row)

    def test_03_reject_blank_task(self):
        with self.server() as base:
            client = Client(base)
            client.login("manager")
            status, body = client.go("/project/1/task/new", {
                "title": "   ", "assignee": "2", "due": "2026-12-07",
                "priority": "high", "status": "todo",
            })
            self.assertEqual(status, 422)
            self.assertIn("Введите название", body)
            with store.database(self.path) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 8)

    def test_04_filter_doing(self):
        with self.server() as base:
            client = Client(base)
            client.login("anna")
            _, body = client.go("/project/1?status=doing")
            self.assertIn("Проверить форму заявки", body)
            self.assertNotIn("Подготовить шаблон ответа", body)
            self.assertNotIn("Собрать требования", body)

    def test_05_update_status_survives_restart(self):
        with self.server() as base:
            client = Client(base)
            client.login("anna")
            status, body = client.go("/project/1/status", {
                "title": "Проверить форму заявки", "status": "done",
            })
            self.assertEqual(status, 200)
            self.assertIn("Статус обновлён", body)
        with self.server() as base:
            client = Client(base)
            client.login("anna")
            _, body = client.go("/project/1?status=done")
            self.assertIn("Проверить форму заявки", body)

    def test_06_due_today_is_not_overdue(self):
        with self.server() as base:
            client = Client(base)
            client.login("manager")
            _, report = client.go("/report")
            self.assertIn("Подготовить шаблон ответа", report)
            self.assertNotIn("Обновить инструкцию", report)
            self.assertIn("Просроченные задачи <span class=\"overdue\">(3)", report)

    def test_07_member_cannot_open_another_project(self):
        with self.server() as base:
            client = Client(base)
            client.login("anna")
            status, body = client.go("/project/2")
            self.assertEqual(status, 404)
            self.assertNotIn("Внутренняя аналитика", body)
