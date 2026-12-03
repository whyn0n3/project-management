"""SQLite storage and business rules for variant 12."""
from contextlib import contextmanager
from datetime import date, timedelta
from hashlib import pbkdf2_hmac
from hmac import compare_digest
from secrets import token_bytes
import sqlite3

STATUSES = {"todo": "К выполнению", "doing": "В работе", "done": "Готово"}
PRIORITIES = {"low": "Низкий", "normal": "Обычный", "high": "Высокий"}
DEMO_PASSWORD = "Project12!"

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    login TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('manager', 'member')),
    password_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL CHECK (end_date >= start_date)
);
CREATE TABLE IF NOT EXISTS project_members (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    joined_on TEXT NOT NULL,
    UNIQUE (project_id, user_id)
);
CREATE TABLE IF NOT EXISTS tasks (
    project_id INTEGER NOT NULL REFERENCES projects(id),
    title TEXT NOT NULL,
    assignee_id INTEGER NOT NULL,
    due_date TEXT NOT NULL,
    priority TEXT NOT NULL CHECK (priority IN ('low', 'normal', 'high')),
    status TEXT NOT NULL CHECK (status IN ('todo', 'doing', 'done')),
    PRIMARY KEY (project_id, title),
    FOREIGN KEY (project_id, assignee_id) REFERENCES project_members(project_id, user_id)
);
"""

PROJECT_SCOPE = """
    (:manager = 1 OR EXISTS (
        SELECT 1 FROM project_members AS m
        WHERE m.project_id = p.id AND m.user_id = :viewer
    ))
"""


def make_hash(password, salt=None):
    if salt is None:
        salt = token_bytes(16)
    digest = pbkdf2_hmac("sha256", password.encode(), salt, 600_000)
    return f"{salt.hex()}${digest.hex()}"


def matches_password(password, encoded):
    salt, _ = encoded.split("$")
    return compare_digest(make_hash(password, bytes.fromhex(salt)), encoded)


@contextmanager
def database(path):
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def initialize(path, today=None):
    today = today or date.today()

    def day(offset):
        return (today + timedelta(days=offset)).isoformat()

    path.parent.mkdir(parents=True, exist_ok=True)
    with database(path) as db:
        db.executescript(SCHEMA)
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            return
        accounts = (
            (1, "manager", "Олег Смирнов", "manager"),
            (2, "anna", "Анна Белова", "member"),
            (3, "ivan", "Иван Котов", "member"),
            (4, "olga", "Ольга Громова", "member"),
        )
        db.executemany("INSERT INTO users VALUES (?, ?, ?, ?, ?)",
                       [(*account, make_hash(DEMO_PASSWORD)) for account in accounts])
        db.executemany("INSERT INTO projects VALUES (?, ?, ?, ?)", [
            (1, "Портал поддержки", day(-14), day(17)),
            (2, "Внутренняя аналитика", day(-12), day(20)),
        ])
        db.executemany(
            "INSERT INTO project_members (project_id, user_id, joined_on) VALUES (?, ?, ?)",
            [(1, 2, day(-14)), (1, 3, day(-14)), (2, 4, day(-12))],
        )
        db.executemany("INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?)", [
            (1, "Собрать требования", 2, day(-10), "high", "done"),
            (1, "Проверить форму заявки", 2, day(-3), "high", "doing"),
            (1, "Подготовить шаблон ответа", 3, day(-1), "normal", "todo"),
            (1, "Обновить инструкцию", 2, day(0), "normal", "todo"),
            (1, "Провести показ команде", 3, day(5), "low", "todo"),
            (2, "Согласовать поля отчёта", 4, day(-7), "high", "done"),
            (2, "Проверить сводную таблицу", 4, day(-4), "high", "doing"),
            (2, "Подготовить итоговую выгрузку", 4, day(6), "normal", "todo"),
        ])


def scope(user):
    return {"manager": int(user["role"] == "manager"), "viewer": user["id"]}


def list_projects(db, user):
    return db.execute(f"""
        SELECT p.* FROM projects AS p WHERE {PROJECT_SCOPE} ORDER BY p.id
    """, scope(user)).fetchall()


def project_for(db, user, project_id):
    return db.execute(f"""
        SELECT p.* FROM projects AS p WHERE {PROJECT_SCOPE} AND p.id = :project
    """, {**scope(user), "project": project_id}).fetchone()


def project_people(db, project_id):
    return db.execute("""
        SELECT u.id, u.display_name, m.joined_on FROM project_members AS m
        JOIN users AS u ON u.id = m.user_id WHERE m.project_id = ? ORDER BY m.id
    """, (project_id,)).fetchall()


def list_tasks(db, user, project_id=None):
    query = f"""
        SELECT t.*, p.name AS project_name, u.display_name
        FROM tasks AS t
        JOIN projects AS p ON p.id = t.project_id
        JOIN users AS u ON u.id = t.assignee_id
        WHERE {PROJECT_SCOPE} AND (:project IS NULL OR p.id = :project)
        ORDER BY t.due_date, t.title
    """
    return db.execute(query, {**scope(user), "project": project_id}).fetchall()


def report_tasks(db, user, today):
    tasks = list_tasks(db, user)
    counts = {code: sum(task["status"] == code for task in tasks) for code in STATUSES}
    overdue = [
        task for task in tasks
        if task["status"] != "done" and task["due_date"] <= today.isoformat()
    ]
    return counts, overdue


def create_project(db, name, start, end, people, today):
    if not people:
        raise ValueError("Выберите хотя бы одного участника.")
    ids = {int(value) for value in people}
    available = {row["id"] for row in db.execute("SELECT id FROM users WHERE role = 'member'")}
    if not ids <= available:
        raise ValueError("Выберите участников из списка.")
    if end < start:
        raise ValueError("Дата окончания должна быть не раньше даты начала.")
    project = db.execute(
        "INSERT INTO projects (name, start_date, end_date) VALUES (?, ?, ?)", (name, start, end)
    ).lastrowid
    db.executemany(
        "INSERT INTO project_members (project_id, user_id, joined_on) VALUES (?, ?, ?)",
        [(project, person, today.isoformat()) for person in sorted(ids)],
    )
    return project


def create_task(db, project, title, assignee, due, priority, status):
    if priority not in PRIORITIES or status not in STATUSES:
        raise ValueError("Выберите приоритет и статус из списка.")
    if not project["start_date"] <= due <= project["end_date"]:
        raise ValueError("Срок задачи должен попадать в даты проекта.")
    if assignee not in {row["id"] for row in project_people(db, project["id"])}:
        raise ValueError("Исполнитель должен быть участником этого проекта.")
    try:
        db.execute("INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?)",
                   (project["id"], title, assignee, due, priority, status))
    except sqlite3.IntegrityError as error:
        raise ValueError("В проекте уже есть задача с таким названием.") from error
