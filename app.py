"""Local web prototype. Run with Python 3.10+ without external packages."""
import argparse
from collections import Counter
from datetime import date
from html import escape
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from secrets import compare_digest, token_urlsafe
from urllib.parse import parse_qs, urlsplit

import storage as store

ROOT = Path(__file__).resolve().parent
PORT = 8765
MAX_FORM_BYTES = 8192
ROLES = {"manager": "Руководитель", "member": "Участник"}


def field(name, label, value="", kind="text"):
    limit = ' maxlength="100"' if kind == "text" else ""
    return (f'<label>{label}<input type="{kind}" name="{name}" value="{escape(value)}"'
            f'{limit} required></label>')


def select(name, label, choices, current=""):
    options = "".join(
        f'<option value="{escape(str(value))}" {"selected" if str(value) == str(current) else ""}>'
        f'{escape(text)}</option>' for value, text in choices
    )
    return f'<select aria-label="{escape(label)}" name="{name}" required>{options}</select>'


def table(headings, rows, kind, label):
    header = "".join(
        f'<th role="columnheader" scope="col">{escape(heading)}</th>' for heading in headings
    )
    body = []
    for row in rows:
        cells = "".join(
            f'<td role="cell"><span class="cell-label" aria-hidden="true">{escape(heading)}</span>{cell}</td>'
            for heading, cell in zip(headings, row, strict=True)
        )
        body.append(f'<tr role="row">{cells}</tr>')
    return (
        f'<table class="records {kind}" role="table" aria-label="{escape(label)}">'
        f'<thead role="rowgroup"><tr role="row">{header}</tr></thead>'
        f'<tbody role="rowgroup">{"".join(body)}</tbody></table>'
    )


def show_date(iso):
    return date.fromisoformat(iso).strftime("%d.%m.%Y")


def date_label(iso):
    return f'<time datetime="{iso}">{show_date(iso)}</time>'


def progress_bar(count, total):
    return f'<progress aria-hidden="true" value="{count}" max="{max(total, 1)}"></progress>'


def tag(value, labels):
    return f'<span class="tag {value}">{labels[value]}</span>'


def one(form, name, default=""):
    return form.get(name, [default])[0]


def title_value(form):
    title = one(form, "title").strip()
    if not 1 <= len(title) <= 100:
        raise ValueError("Введите название длиной от 1 до 100 символов.")
    return title


def valid_date(form, key):
    raw = one(form, key)
    try:
        valid = date.fromisoformat(raw).isoformat()
        if raw == valid:
            return valid
    except ValueError:
        pass
    raise ValueError("Укажите корректные даты.")


class App(HTTPServer):
    def __init__(self, address, path, clock=date.today):
        super().__init__(address, Handler)
        self.path = path
        self.clock = clock
        self.sessions = {}


class Handler(BaseHTTPRequestHandler):
    def send(self, code, body="", extra=(), content_type="text/html; charset=utf-8"):
        payload = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; style-src 'self'; form-action 'self'; frame-ancestors 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in extra:
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(payload)

    def redirect(self, target, cookie=None):
        headers = [("Location", target)]
        if cookie:
            headers.append(("Set-Cookie", cookie))
        self.send(HTTPStatus.SEE_OTHER, extra=headers)

    def auth(self, db):
        try:
            self.token = SimpleCookie(self.headers.get("Cookie", "")).get("pm_session")
        except CookieError:
            self.token = None
        self.token = self.token.value if self.token else ""
        session = self.server.sessions.get(self.token)
        if session is None:
            self.csrf = ""
            return None
        uid, self.csrf = session
        return db.execute("SELECT id, display_name, role FROM users WHERE id = ?", (uid,)).fetchone()

    def csrf_field(self):
        return f'<input type="hidden" name="csrf" value="{self.csrf}">'

    def page(self, title, content, status=HTTPStatus.OK):
        brand = '<span class="brand">Проектный журнал</span>'
        navigation = ""
        account = ""
        if self.user:
            name = escape(self.user["display_name"])
            role = ROLES[self.user["role"]]
            path = urlsplit(self.path).path
            project_current = ' aria-current="location"' if path.startswith("/project/") else ""
            if path in ("/", "/login"):
                project_current = ' aria-current="page"'
            report_current = ' aria-current="page"' if path == "/report" else ""
            navigation = (
                f'<nav class="sections" aria-label="Разделы"><a href="/"{project_current}>Проекты</a>'
                f'<a href="/report"{report_current}>Отчёт</a></nav>'
            )
            account = (
                f'<div class="account"><span class="identity"><strong>{name}</strong><small>{role}</small></span>'
                f'<form method="post" action="/logout">{self.csrf_field()}'
                '<button class="sign-out">Выйти</button></form></div>'
            )
        mode = "workspace" if self.user else "auth"
        self.send(status, f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)} | Проектный журнал</title><link rel="stylesheet" href="/style.css"></head>
<body class="{mode}"><a class="skip" href="#content">К содержимому</a>
<header class="top"><div class="bar">{brand}{navigation}{account}</div></header>
<main id="content" tabindex="-1">{content}</main></body></html>""")

    def login_page(self, error=""):
        self.form_page("Вход в систему", "/login", """
          <label>Логин<input name="login" required autocomplete="username"></label>
          <label>Пароль<input type="password" name="password" required autocomplete="current-password"></label>
        """, "Войти", error=error, login=True)

    def form_page(self, heading, action, fields, submit, back="", error="", login=False):
        alert = f'<p class="error" role="alert">{escape(error)}</p>' if error else ""
        cancel = f'<a href="{back}">Отмена</a>' if back else ""
        classes = "entry login" if login else "entry"
        self.page(heading, f'<div class="{classes}"><h1>{heading}</h1>'
                           f'<form class="fields" method="post" action="{action}">{self.csrf_field()}{alert}{fields}'
                           f'<div class="actions"><button>{submit}</button>{cancel}</div></form></div>',
                  HTTPStatus.UNPROCESSABLE_ENTITY if error else HTTPStatus.OK)

    def projects(self, db):
        projects = store.list_projects(db, self.user)
        tasks = store.list_tasks(db, self.user)
        totals = Counter(task["project_id"] for task in tasks)
        completed = Counter(task["project_id"] for task in tasks if task["status"] == "done")
        rows = []
        for project in projects:
            project_id = project["id"]
            members = ", ".join(member["display_name"] for member in store.project_people(db, project_id))
            done, total = completed[project_id], totals[project_id]
            progress = (
                f'<span class="fraction">{done} из {total}</span>{progress_bar(done, total)}'
                if total else "Нет задач"
            )
            rows.append((
                f'<a class="record-link" href="/project/{project_id}">{escape(project["name"])}</a>',
                f'{date_label(project["start_date"])} <span class="date-separator">–</span> {date_label(project["end_date"])}',
                escape(members),
                progress,
            ))
        listing = (
            table(["Проект", "Сроки", "Участники", "Выполнено"], rows, "project-list", "Доступные проекты")
            if rows else '<p class="empty">У вас пока нет проектов.</p>'
        )
        button = '<a class="button" href="/project/new">Создать проект</a>' if self.manager else ""
        self.page("Проекты", f'<div class="heading"><div><h1>Проекты</h1>'
                             f'<p class="muted">Доступно проектов: {len(projects)}</p></div>{button}</div>{listing}')

    def project_form(self, db, form, error=""):
        available = db.execute("SELECT id, display_name FROM users WHERE role = 'member' ORDER BY id")
        choices = "".join(
            f'<label class="choice"><input type="checkbox" name="member" value="{row["id"]}"'
            f'{" checked" if str(row["id"]) in form.get("member", []) else ""}> {escape(row["display_name"])}</label>'
            for row in available
        )
        self.form_page(
            "Новый проект", "/project/new",
            field("title", "Название проекта", one(form, "title"))
            + '<div class="split">'
            + field("start", "Дата начала", one(form, "start"), "date")
            + field("end", "Дата окончания", one(form, "end"), "date")
            + f'</div><fieldset><legend>Участники</legend>{choices}</fieldset>',
            "Сохранить проект", "/", error,
        )

    def task_form(self, db, project, form, error=""):
        base = f'/project/{project["id"]}'
        available = [(row["id"], row["display_name"]) for row in store.project_people(db, project["id"])]
        assignee = select("assignee", "Исполнитель", available, one(form, "assignee"))
        priority = select("priority", "Приоритет", store.PRIORITIES.items(), one(form, "priority", "normal"))
        status = select("status", "Статус", store.STATUSES.items(), one(form, "status", "todo"))
        self.form_page(
            "Новая задача", base + "/task/new",
            f'<p class="form-context">Проект: {escape(project["name"])}</p>'
            + field("title", "Название задачи", one(form, "title"))
            + f'<label>Исполнитель{assignee}</label>'
            + field("due", "Срок", one(form, "due"), "date")
            + f'<div class="split"><label>Приоритет{priority}</label><label>Статус{status}</label></div>',
            "Сохранить задачу", base, error,
        )

    def project(self, db, project, query):
        project_id = project["id"]
        base = f"/project/{project_id}"
        status = one(query, "status")
        if status not in store.STATUSES:
            status = ""
        tasks = store.list_tasks(db, self.user, project_id)
        today = self.server.clock().isoformat()
        rows = [
            self.task_row(task, base, status, today)
            for task in tasks if not status or task["status"] == status
        ]
        links = "".join(
            f'<a href="{base}{("?status=" + key) if key else ""}"'
            f'{" aria-current=page" if key == status else ""}>{text}</a>'
            for key, text in [("", "Все задачи"), *store.STATUSES.items()]
        )
        button = f'<a class="button" href="{base}/task/new">Добавить задачу</a>' if self.manager else ""
        name = escape(project["name"])
        people = escape(", ".join(row["display_name"] for row in store.project_people(db, project_id)))
        if rows:
            listing = table(["Задача", "Исполнитель", "Срок", "Приоритет", "Статус"], rows, "task-list", "Задачи проекта")
        elif status:
            listing = f'<p class="empty">Задач с таким статусом нет. <a href="{base}">Показать все задачи</a></p>'
        else:
            listing = '<p class="empty">У проекта пока нет задач.</p>'
        notice = '<p class="notice" role="status">Статус обновлён.</p>' if one(query, "updated") == "1" else ""
        self.page(project["name"],
                  '<a class="back-link" href="/"><span aria-hidden="true">←</span> К проектам</a>'
                  f'<div class="heading project-heading"><div><h1>{name}</h1>'
                  f'<dl class="project-meta"><div><dt>Сроки проекта</dt><dd>{date_label(project["start_date"])}'
                  f' – {date_label(project["end_date"])}</dd></div>'
                  f'<div><dt>Участники</dt><dd>{people}</dd></div></dl></div>{button}</div>{notice}'
                  f'<div class="table-toolbar"><h2>Задачи</h2>'
                  f'<nav class="tabs" aria-label="Фильтр задач">{links}</nav></div>{listing}')

    def task_row(self, task, base, status, today):
        title = escape(task["title"])
        status_cell = tag(task["status"], store.STATUSES)
        if self.manager or task["assignee_id"] == self.user["id"]:
            current = select("status", f'Статус задачи {task["title"]}', store.STATUSES.items(), task["status"])
            status_cell = (
                f'<form class="inline" method="post" action="{base}/status">{self.csrf_field()}'
                f'<input type="hidden" name="title" value="{title}">'
                f'<input type="hidden" name="filter" value="{status}">{current}'
                f'<button class="secondary" aria-label="Сохранить статус задачи {title}">Сохранить</button></form>'
            )
        deadline = date_label(task["due_date"])
        if task["status"] != "done" and task["due_date"] < today:
            deadline += '<span class="deadline-note">Просрочена</span>'
        return (f"<strong>{title}</strong>", escape(task["display_name"]),
                deadline, tag(task["priority"], store.PRIORITIES), status_cell)

    def report(self, db):
        today = self.server.clock()
        counts, overdue = store.report_tasks(db, self.user, today)
        total = sum(counts.values())
        bars = "".join(
            f'<li><div class="bar-label"><span>{store.STATUSES[key]}</span><strong class="metric">{count}</strong></div>'
            f'{progress_bar(count, total)}</li>'
            for key, count in counts.items()
        )
        rows = [(f'<strong>{escape(t["title"])}</strong>', escape(t["project_name"]), escape(t["display_name"]),
                 date_label(t["due_date"]), tag(t["status"], store.STATUSES))
                for t in overdue]
        listing = (
            table(["Задача", "Проект", "Исполнитель", "Срок", "Статус"], rows, "overdue-list", "Просроченные задачи")
            if rows else '<p class="empty">Просроченных задач нет.</p>'
        )
        self.page(
            "Отчёт по задачам",
            f'<div class="heading"><div><h1>Отчёт по задачам</h1>'
            f'<p class="muted">На {date_label(today.isoformat())} по доступным проектам</p></div></div>'
            f'<div class="report-layout"><section><h2>Просроченные задачи <span class="overdue">({len(overdue)})</span></h2>'
            f'{listing}</section><section class="summary"><h2>Задачи по статусам</h2>'
            f'<p class="muted">Всего задач: {total}</p><ul>{bars}</ul></section></div>',
        )

    def reject(self, code, message):
        self.page(message, f'<div class="entry"><h1>{message}</h1>'
                           '<a class="back-link" href="/">Вернуться к проектам</a></div>', code)

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/style.css":
            return self.send(HTTPStatus.OK, (ROOT / "style.css").read_text(encoding="utf-8"),
                             content_type="text/css; charset=utf-8")
        with store.database(self.server.path) as db:
            self.user = self.auth(db)
            if not self.user:
                return self.login_page() if url.path == "/login" else self.redirect("/login")
            self.manager = self.user["role"] == "manager"
            if url.path in ("/", "/login"):
                return self.projects(db)
            if url.path == "/report":
                return self.report(db)
            if url.path == "/project/new":
                if self.manager:
                    return self.project_form(db, {})
                return self.reject(HTTPStatus.FORBIDDEN, "Действие доступно руководителю")
            project, action = self.project_route(db, url.path)
            if project and not action:
                return self.project(db, project, parse_qs(url.query))
            if project and action == "task/new":
                if self.manager:
                    return self.task_form(db, project, {})
                return self.reject(HTTPStatus.FORBIDDEN, "Действие доступно руководителю")
            return self.reject(HTTPStatus.NOT_FOUND, "Страница недоступна")

    def project_route(self, db, path):
        parts = path.strip("/").split("/")
        if len(parts) < 2 or parts[0] != "project":
            return None, ""
        try:
            project_id = int(parts[1])
            if not 0 < project_id <= 2**63 - 1:
                return None, ""
        except ValueError:
            return None, ""
        return store.project_for(db, self.user, project_id), "/".join(parts[2:])

    def login(self, db, form):
        user = db.execute("SELECT id, password_hash FROM users WHERE login = ?",
                          (one(form, "login").strip(),)).fetchone()
        if not user or not store.matches_password(one(form, "password"), user["password_hash"]):
            return self.login_page("Проверьте логин и пароль.")
        self.server.sessions.pop(self.token, None)
        token = token_urlsafe(32)
        self.server.sessions[token] = (user["id"], token_urlsafe(32))
        self.redirect("/", f"pm_session={token}; Path=/; HttpOnly; SameSite=Strict")

    def do_POST(self):
        path = urlsplit(self.path).path
        with store.database(self.server.path) as db:
            self.user = self.auth(db)
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 <= size <= MAX_FORM_BYTES:
                    raise ValueError
                form = parse_qs(self.rfile.read(size).decode("utf-8"), max_num_fields=24)
            except ValueError:
                return self.reject(HTTPStatus.BAD_REQUEST, "Некорректная форма")
            if path == "/login":
                expected_origin = f'http://{self.headers.get("Host", "")}'
                if self.headers.get("Origin", expected_origin) != expected_origin:
                    return self.reject(HTTPStatus.FORBIDDEN, "Обновите страницу и повторите действие")
                return self.login(db, form)
            if not self.user:
                return self.redirect("/login")
            if not compare_digest(self.csrf.encode(), one(form, "csrf").encode()):
                return self.reject(HTTPStatus.FORBIDDEN, "Обновите страницу и повторите действие")
            self.manager = self.user["role"] == "manager"
            if path == "/logout":
                self.server.sessions.pop(self.token, None)
                return self.redirect("/login", "pm_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict")
            if path == "/project/new" and self.manager:
                return self.save_project(db, form)
            project, action = self.project_route(db, path)
            if project and action == "task/new" and self.manager:
                return self.save_task(db, project, form)
            if project and action == "status":
                return self.save_status(db, project, form)
            return self.reject(HTTPStatus.NOT_FOUND, "Страница недоступна")

    def save_project(self, db, form):
        try:
            project_id = store.create_project(
                db, title_value(form), valid_date(form, "start"), valid_date(form, "end"),
                form.get("member", []), self.server.clock(),
            )
        except ValueError as error:
            return self.project_form(db, form, str(error))
        db.commit()
        self.redirect(f"/project/{project_id}")

    def save_task(self, db, project, form):
        try:
            raw_assignee = one(form, "assignee")
            if not raw_assignee.isascii() or not raw_assignee.isdecimal() or len(raw_assignee) > 18:
                raise ValueError("Выберите исполнителя из списка.")
            store.create_task(db, project, title_value(form), int(raw_assignee),
                              valid_date(form, "due"), one(form, "priority"), one(form, "status"))
        except ValueError as error:
            return self.task_form(db, project, form, str(error))
        db.commit()
        self.redirect(f'/project/{project["id"]}')

    def save_status(self, db, project, form):
        status = one(form, "status")
        if status not in store.STATUSES:
            return self.reject(HTTPStatus.BAD_REQUEST, "Некорректный статус")
        updated = db.execute("""
            UPDATE tasks SET status = ? WHERE project_id = ? AND title = ?
                AND (? = 1 OR assignee_id = ?)
        """, (status, project["id"], one(form, "title"), int(self.manager), self.user["id"]))
        if updated.rowcount == 0:
            return self.reject(HTTPStatus.NOT_FOUND, "Задача недоступна")
        db.commit()
        current = one(form, "filter")
        suffix = f"&status={current}" if current in store.STATUSES else ""
        self.redirect(f'/project/{project["id"]}?updated=1{suffix}')


def main():
    parser = argparse.ArgumentParser(description="Система управления проектами")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--db", type=Path, default=ROOT / "data" / "projects.sqlite3")
    args = parser.parse_args()
    store.initialize(args.db)
    with App(("127.0.0.1", args.port), args.db) as app:
        print(f"Откройте http://127.0.0.1:{app.server_port}", flush=True)
        try:
            app.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
