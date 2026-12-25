"""Рейс: локальная диспетчерская веб-система для учебной практики."""

import argparse
from contextvars import ContextVar
current_role = ContextVar("role", default="dispatcher")
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime
from html import escape
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

ROOT = Path(__file__).resolve().parent
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
 id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS clients (
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, phone TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS drivers (
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, phone TEXT NOT NULL, license TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS vehicles (
 id INTEGER PRIMARY KEY, plate TEXT NOT NULL UNIQUE, model TEXT NOT NULL,
 capacity_kg INTEGER NOT NULL CHECK (capacity_kg > 0)
);
CREATE TABLE IF NOT EXISTS trips (
 id INTEGER PRIMARY KEY,
 client_id INTEGER NOT NULL REFERENCES clients(id) ON DELETE RESTRICT,
 driver_id INTEGER NOT NULL REFERENCES drivers(id) ON DELETE RESTRICT,
 vehicle_id INTEGER NOT NULL REFERENCES vehicles(id) ON DELETE RESTRICT,
 origin TEXT NOT NULL, destination TEXT NOT NULL,
 departure TEXT NOT NULL, arrival TEXT NOT NULL CHECK (arrival > departure),
 distance_km INTEGER NOT NULL CHECK (distance_km > 0),
 cargo_kg INTEGER NOT NULL CHECK (cargo_kg > 0),
 status TEXT NOT NULL CHECK (status IN ('planned','active','done','cancelled')),
 notes TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS requests (
 id INTEGER PRIMARY KEY, client_id INTEGER NOT NULL REFERENCES clients(id),
 origin TEXT NOT NULL, destination TEXT NOT NULL, cargo_kg INTEGER NOT NULL,
 departure TEXT NOT NULL, trip_id INTEGER UNIQUE REFERENCES trips(id) ON DELETE SET NULL
);
CREATE TABLE IF NOT EXISTS events (
 id INTEGER PRIMARY KEY, actor TEXT NOT NULL, action TEXT NOT NULL,
 created TEXT DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_trips_departure ON trips(departure);
CREATE INDEX IF NOT EXISTS idx_trips_client ON trips(client_id);
CREATE INDEX IF NOT EXISTS idx_trips_driver ON trips(driver_id);
CREATE INDEX IF NOT EXISTS idx_trips_vehicle ON trips(vehicle_id);
"""
TRIP_SELECT = """SELECT t.*, c.name AS client, c.phone AS client_phone,
 d.name AS driver, d.phone AS driver_phone, d.license AS driver_license,
 v.plate, v.model, v.capacity_kg
 FROM trips t JOIN clients c ON t.client_id=c.id
 JOIN drivers d ON t.driver_id=d.id JOIN vehicles v ON t.vehicle_id=v.id"""
STAT_SQL = """SELECT COUNT(*) AS total,
 COUNT(CASE WHEN status = 'active' THEN 1 END) AS active,
 COUNT(CASE WHEN status = 'done' THEN 1 END) AS done,
 MIN(distance_km) AS min_km, ROUND(AVG(distance_km),1) AS avg_km, MAX(distance_km) AS max_km
 FROM trips WHERE status != 'cancelled'"""
STATUS = {
    "planned": "Запланирован",
    "active": "В пути",
    "done": "Выполнен",
    "cancelled": "Отменён",
}
CARDS = {
    "clients": ("Клиенты", [("name", "Название организации"), ("phone", "Телефон")]),
    "drivers": (
        "Водители",
        [("name", "ФИО"), ("phone", "Телефон"), ("license", "Номер удостоверения")],
    ),
    "vehicles": (
        "Транспорт",
        [
            ("plate", "Государственный номер"),
            ("model", "Марка и модель"),
            ("capacity_kg", "Грузоподъёмность, кг"),
        ],
    ),
}
TRIP_FIELDS = (
    "client_id",
    "driver_id",
    "vehicle_id",
    "origin",
    "destination",
    "departure",
    "arrival",
    "distance_km",
    "cargo_kg",
    "status",
    "notes",
)
DEMO_USER, DEMO_PASSWORD = "dispatcher", "reis-demo"
SESSION_TTL = 3600 * 8


@contextmanager
def connect(path):
    """SQLite открывается отдельно для каждого HTTP-запроса."""
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.create_function("fold", 1, lambda value: (value or "").casefold())
    db.execute("PRAGMA foreign_keys=ON")
    try:
        with db:
            yield db
    finally:
        db.close()


def password_hash(password, salt=None):
    salt = salt if salt is not None else os.urandom(16).hex()
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt), 260_000
    )
    return salt + ":" + digest.hex()


def verify_password(password, stored):
    return hmac.compare_digest(stored, password_hash(password, stored.split(":")[0]))


def setup(path, demo=True):
    """Создать учебную БД; демо-данные записываются только один раз."""
    new = not Path(path).exists() or Path(path).stat().st_size == 0
    with connect(path) as db:
        db.executescript(SCHEMA)
        if not new:
            upgrade(db, demo)
            return
        db.execute(
            "INSERT INTO users(username,password_hash) VALUES (?,?)",
            (DEMO_USER, password_hash(DEMO_PASSWORD)),
        )
        if not demo:
            upgrade(db, False)
            return
        db.executemany(
            "INSERT INTO clients(name,phone) VALUES (?,?)",
            [
                ("ООО «Меридиан Логистика»", "+7 (000) 101-10-10"),
                ("ООО «Норд Комплект»", "+7 (000) 102-20-20"),
                ("ИП «Вектор Поставка»", "+7 (000) 103-30-30"),
                ("ООО «Тихий склад»", "+7 (000) 104-40-40"),
            ],
        )
        db.executemany(
            "INSERT INTO drivers(name,phone,license) VALUES (?,?,?)",
            [
                ("Кирилл Орлов", "+7 (000) 201-10-10", "УЧ-00101"),
                ("Елена Белова", "+7 (000) 202-20-20", "УЧ-00102"),
                ("Максим Серов", "+7 (000) 203-30-30", "УЧ-00103"),
                ("Анна Лебедева", "+7 (000) 204-40-40", "УЧ-00104"),
            ],
        )
        db.executemany(
            "INSERT INTO vehicles(plate,model,capacity_kg) VALUES (?,?,?)",
            [
                ("УЧЕБ-101", "ГАЗель Next", 1500),
                ("УЧЕБ-102", "ГАЗон Next", 5000),
                ("УЧЕБ-103", "Foton S120", 7000),
                ("УЧЕБ-104", "Соболь NN", 900),
            ],
        )
        db.executemany(
            "INSERT INTO trips ("
            + ", ".join(TRIP_FIELDS)
            + ") VALUES ("
            + ",".join("?" * len(TRIP_FIELDS))
            + ")",
            [
                (
                    1,
                    1,
                    1,
                    "Москва",
                    "Тверь",
                    "2026-12-09T08:30",
                    "2026-12-09T12:15",
                    178,
                    1050,
                    "active",
                    "Погрузка со двора, ворота №2.",
                ),
                (
                    2,
                    2,
                    2,
                    "Москва",
                    "Ярославль",
                    "2026-12-09T09:10",
                    "2026-12-09T15:40",
                    272,
                    3200,
                    "active",
                    "Груз на четырёх палетах.",
                ),
                (
                    3,
                    3,
                    3,
                    "Мытищи",
                    "Владимир",
                    "2026-12-09T15:00",
                    "2026-12-09T19:00",
                    194,
                    4900,
                    "planned",
                    "Созвон за час до разгрузки.",
                ),
                (
                    4,
                    4,
                    4,
                    "Москва",
                    "Подольск",
                    "2026-12-08T14:00",
                    "2026-12-08T16:30",
                    45,
                    550,
                    "done",
                    "Приёмка на складе №3.",
                ),
                (
                    1,
                    3,
                    3,
                    "Москва",
                    "Рязань",
                    "2026-12-08T08:00",
                    "2026-12-08T12:30",
                    212,
                    2750,
                    "done",
                    "Документы переданы.",
                ),
                (
                    2,
                    1,
                    1,
                    "Химки",
                    "Клин",
                    "2026-12-10T10:00",
                    "2026-12-10T12:30",
                    71,
                    850,
                    "planned",
                    "Не ставить груз на ребро.",
                ),
            ],
        )


        upgrade(db, demo)


def e(value):
    return escape(str(value if value is not None else ""), quote=True)


def dt(value):
    return datetime.fromisoformat(value).strftime("%d.%m.%Y, %H:%M")


def number(value, suffix=""):
    if value is None:
        return "—"
    num = (
        f"{value:,.1f}".replace(",", " ").replace(".", ",")
        if value % 1
        else f"{int(value):,}".replace(",", " ")
    )
    return num + (" " + suffix if suffix else "")


def positive(data, key, title, errors):
    try:
        n = int(data.get(key, ""))
        if not 0 < n <= 1_000_000:
            raise ValueError
        return n
    except ValueError:
        errors.append(f"«{title}»: укажите целое число от 1 до 1 000 000.")
        return 0


def required(data, key, label, errors, maximum=100):
    value = data.get(key, "").strip()
    if not value or len(value) > maximum:
        errors.append(f"«{label}»: заполните поле, не более {maximum} символов.")
    return value


def parse_id(value: str) -> int | None:
    try:
        number = int(value)
    except ValueError:
        return None
    if 0 < number <= 9_223_372_036_854_775_807:
        return number
    return None


def validate_trip(db, data, current_id=None):
    """Проверка ссылок, хронологии, веса, пробега и занятости ресурсов."""
    errors = []
    clean = {
        key: required(data, key, label, errors)
        for key, label in [
            ("origin", "Пункт отправления"),
            ("destination", "Пункт назначения"),
        ]
    }
    if (
        clean["origin"]
        and clean["origin"].casefold() == clean["destination"].casefold()
    ):
        errors.append("Пункты отправления и назначения должны различаться.")
    for key, label in [("distance_km", "Расстояние"), ("cargo_kg", "Вес груза")]:
        clean[key] = positive(data, key, label, errors)
    for field, table, title in [
        ("client_id", "clients", "клиента"),
        ("driver_id", "drivers", "водителя"),
        ("vehicle_id", "vehicles", "транспорт"),
    ]:
        val = parse_id(data.get(field, ""))
        clean[field] = val
        row = db.execute(f"SELECT * FROM {table} WHERE id=?", (val,)).fetchone()
        if row is None:
            errors.append(f"Выберите {title} из списка.")
        if row and table == "vehicles" and clean["cargo_kg"] > row["capacity_kg"]:
            errors.append(
                f"Вес груза превышает грузоподъёмность машины: {number(row['capacity_kg'], 'кг')}."
            )
    for key, label in [
        ("departure", "Дата и время отправления"),
        ("arrival", "Дата и время прибытия"),
    ]:
        clean[key] = data.get(key, "")
        try:
            if (
                len(clean[key]) != 16
                or datetime.fromisoformat(clean[key]).strftime("%Y-%m-%dT%H:%M")
                != clean[key]
            ):
                raise ValueError
        except ValueError:
            errors.append(f"Укажите корректные дату и время: «{label}».")
    if clean["arrival"] <= clean["departure"]:
        errors.append("Прибытие должно быть позже отправления.")
    clean["status"] = data.get("status", "")
    if clean["status"] not in STATUS:
        errors.append("Выберите статус из списка.")
    clean["notes"] = data.get("notes", "").strip()
    if len(clean["notes"]) > 500:
        errors.append("Примечание должно содержать не более 500 символов.")
    if not errors and clean["status"] in {"planned", "active"}:
        overlap = db.execute(
            """SELECT id FROM trips WHERE id != ? AND status IN ('planned','active')
          AND departure < ? AND arrival > ? AND (driver_id = ? OR vehicle_id = ?) LIMIT 1""",
            (
                current_id or 0,
                clean["arrival"],
                clean["departure"],
                clean["driver_id"],
                clean["vehicle_id"],
            ),
        ).fetchone()
        if overlap:
            errors.append(
                f"Водитель или машина уже заняты в рейсе №{overlap['id']:04d} на это время."
            )
    return clean, errors


def validate_card(db, kind, data, current_id):
    values, errors = {}, []
    for key, label in CARDS[kind][1]:
        if key == "capacity_kg":
            values[key] = positive(data, key, label, errors)
        else:
            values[key] = required(
                data, key, label, errors, 100 if key in {"name", "model"} else 30
            )
    if (
        "phone" in values
        and values["phone"]
        and (
            not re.fullmatch(r"[+0-9 ()-]+", values["phone"])
            or not 7 <= sum(c.isdigit() for c in values["phone"]) <= 15
        )
    ):
        errors.append(
            "Укажите телефон с 7–15 цифрами; допустимы +, пробелы, скобки и дефисы."
        )
    if kind == "vehicles" and current_id and not errors:
        bad = db.execute(
            "SELECT id FROM trips WHERE vehicle_id=? AND cargo_kg>? LIMIT 1",
            (current_id, values["capacity_kg"]),
        ).fetchone()
        if bad:
            errors.append(
                f"Новая грузоподъёмность меньше веса груза в рейсе №{bad['id']:04d}."
            )
    return values, errors


def csrf(token):
    return f'<input type="hidden" name="csrf" value="{e(token)}">'


def alerts(messages):
    return (
        '<div class="alerts" role="alert">'
        + "".join(f"<p>{e(x)}</p>" for x in messages)
        + "</div>"
        if messages
        else ""
    )


def notice(msg):
    return f'<div class="notice" role="status">{e(msg)}</div>' if msg else ""


def field(name, label, value="", kind="text", extra=""):
    return f'<label>{e(label)}<input name="{e(name)}" type="{kind}" value="{e(value)}" {extra}></label>'


def select(name, label, options, chosen="", placeholder="Выберите"):
    rows = f'<option value="">{e(placeholder)}</option>' if placeholder else ""
    for key, val in options:
        rows += f'<option value="{e(key)}" {"selected" if str(key) == str(chosen) else ""}>{e(val)}</option>'
    return f'<label>{e(label)}<select name="{e(name)}">{rows}</select></label>'


def button(label="Сохранить"):
    return f'<button type="submit">{e(label)}</button>'


def document(title, body):
    return (
        '<!doctype html><html lang="ru"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<script>try{{document.documentElement.dataset.theme=localStorage.reisTheme||"dark"}}catch{{}}</script><link rel="manifest" href="/manifest.webmanifest"><link rel="apple-touch-icon" href="/icon-192.png"><meta name="theme-color" content="#172738"><meta name="apple-mobile-web-app-capable" content="yes"><script defer src="/sync.js?v=7"></script><title>{e(title)} · Рейс</title><link rel="stylesheet" href="/assets/style.css?v=11"></head>{body}</html>'
    )


def shell(title, main, token, active=""):
    navs = [
        ("home", "/", "Обзор"),
        ("trips", "/trips", "Рейсы"),
        ("clients", "/cards?kind=clients", "Клиенты"),
        ("drivers", "/cards?kind=drivers", "Водители"),
        ("vehicles", "/cards?kind=vehicles", "Транспорт"),
    ]
    role = current_role.get()
    if role in ("client", "driver"):
        navs = [("home", "/", "Мои рейсы")]
    if role != "driver":
        navs.append(("requests", "/requests", "Заявки"))
    if role == "admin":
        navs.append(("admin", "/admin", "Пользователи"))
    nav = "".join(
        f'<a href="{url}" {"class=selected aria-current=page" if key == active else ""}>{label}</a>'
        for key, url, label in navs
    )
    return document(
        title,
        f"""<body class="app"><aside class="sidebar">
      <a class="brand" href="/"><span>↗</span>Рейс<span class="brand-period">.</span></a>
      <p class="side-label">Навигация</p><nav aria-label="Основная навигация">{nav}</nav>
      </aside>
      <div class="workspace"><header class="top"><span><span class="dot"></span> {ROLES[role]}</span>
      <button type="button" class="theme-switch" aria-label="Сменить тему" title="Сменить тему">◐</button><form method="post" action="/logout">{csrf(token)}<span id="sync" role="status">Соединение…</span>
      <button class="outline small" type="submit">Выйти</button></form></header>
      <main>{main}</main></div></body>""",
    )


def login(token, error="", name="", accounts=(), signup=None):
    registering = signup is not None
    extra_fields = ""
    if registering:
        extra_fields = field("name", "Имя или организация", signup.get("name",""), extra='maxlength="100" required')
        extra_fields += field("phone", "Телефон", signup.get("phone",""), "tel", 'maxlength="24" autocomplete="tel" required')
    link = '<a href="/login">Войти</a>' if registering else '<a href="/register">Зарегистрироваться</a>'
    password_attrs = 'autocomplete="new-password" minlength="8" maxlength="256" required' if registering else 'autocomplete="current-password" required'

    return document(
        "Регистрация" if registering else "Вход",
        f"""<body class="login"><main class="login-wrap">
      <section class="login-cover"><a class="brand" href="/"><span>↗</span>Рейс<span class="brand-period">.</span></a>
      <div class="cover-copy">
      <h1>Управление<br>перевозками</h1>
      <p>Принимайте заявки, назначайте водителей и следите за рейсами.</p></div>
      <svg class="route-art" viewBox="0 0 460 154" fill="none" aria-hidden="true">
      <g stroke="currentColor" opacity=".22" stroke-width="1.5"><path d="M0 72H116L170 18H350L440 108H460M92 154L152 94H340L434 0M0 130H62L192 0M312 154L456 10M212 0V154M252 0V154M40 0L172 132H308L440 0M0 36H460M34 0V154M392 0V154"/></g>
      <path d="M36 112H106Q116 112 124 104L170 58Q178 50 188 50H260Q270 50 278 58L308 88Q316 96 326 96H348Q358 96 366 88L422 32" stroke="#9de4c8" stroke-linecap="round" stroke-width="4"/>
      <circle cx="36" cy="112" r="7" stroke="#9de4c8" stroke-width="4" fill="#13232d"/><circle cx="422" cy="32" r="16" fill="#9de4c8" opacity=".2"/><circle cx="422" cy="32" r="7" fill="#9de4c8"/></svg></section>
      <section class="login-content"><div><button type="button" class="theme-switch" aria-label="Сменить тему" title="Сменить тему">◐</button><h2>{"Регистрация" if registering else "Вход в систему"}</h2>
      {alerts([error] if error else [])}
      <form method="post" action="/{'register' if registering else 'login'}">{csrf(token)}{extra_fields}
      {field("username", "Логин", name, extra='autocomplete="username" required')}
      {field("password", "Пароль от 8 символов" if registering else "Пароль", kind="password", extra=password_attrs)}
      {button("Создать кабинет клиента" if registering else "Войти")}</form>
      <p>{"Уже есть аккаунт?" if registering else "Нет аккаунта?"} {link}</p>
      {"" if registering else demo_panel(token, accounts)}</div></section>
      </main></body>""",
    )


def title_block(kicker, title, sub, action=""):
    return f'<section class="title"><div><p class="eyebrow">{kicker}</p><h1>{title}</h1><p>{sub}</p></div>{action}</section>'


def badge(status):
    return f'<span class="badge {status}"><i></i>{STATUS[status]}</span>'


def trips_table(rows):
    if not rows:
        return '<div class="empty">Рейсов не найдено. Измените фильтр или добавьте новый рейс.</div>'
    body = ""
    for r in rows:
        body += f"""<tr><td class="mono">Р-{r["id"]:04d}</td>
        <td><b>{e(r["origin"])} <em>→</em> {e(r["destination"])}</b><small>{e(r["client"])}</small></td>
        <td>{e(r["driver"])}<small>{e(r["plate"])}</small></td>
        <td>{dt(r["departure"])}<small>{number(r["distance_km"], "км")}</small></td><td>{badge(r["status"])}</td>
        <td class="tr-actions"><a href="/trips/edit?id={r["id"]}">Открыть</a>
        <a aria-label="Маршрутный лист Р-{r["id"]:04d}" href="/print?id={r["id"]}">Лист</a></td></tr>"""
    return (
        '<div class="table-wrap"><table><thead><tr><th>Номер</th><th>Маршрут</th><th>Водитель / транспорт</th><th>Отправление</th><th>Статус</th><th>Действия</th></tr></thead><tbody>'
        + body
        + "</tbody></table></div>"
    )


def dashboard(db, token):
    stat = db.execute(STAT_SQL).fetchone()
    pending = db.execute(
        TRIP_SELECT
        + " WHERE t.status IN ('planned','active') ORDER BY t.status='active' DESC, t.departure LIMIT 6"
    ).fetchall()
    tiles = ""
    waiting = db.execute("SELECT COUNT(*) FROM requests WHERE trip_id IS NULL AND decision=''").fetchone()[0]
    for label, value, target in [
        ("Новые заявки", waiting, "/requests"),
        ("В пути", stat["active"], "/trips?status=active"),
        ("Запланировано", stat["total"] - stat["active"] - stat["done"], "/trips?status=planned"),
        ("Выполнено", stat["done"], "/trips?status=done"),
    ]:
        tiles += f'<a class="tile" href="{target}"><span>{label}</span><strong>{value}</strong></a>'
    main = title_block(
        "Обзор",
        "Диспетчерская доска",
        "Рейсы в работе и предстоящие отправления",
        '<a class="btn" href="/trips/new">Новый рейс</a>',
    )
    main += f'<div class="tiles">{tiles}</div><div class="stats"><b>Длина маршрута</b><span>В среднем <strong>{number(stat["avg_km"], "км")}</strong></span> <span>Минимум <strong>{number(stat["min_km"], "км")}</strong></span> <span>Максимум <strong>{number(stat["max_km"], "км")}</strong></span></div>'
    main += f'<section class="panel"><div class="panel-head"><h2>В пути и по плану</h2><a href="/trips">Все рейсы</a></div>{trips_table(pending)}</section>'
    return shell("Диспетчерская доска", main, token, "home")


def trip_list(db, query, token):
    status = query.get("status", "")
    q = query.get("q", "").strip()[:100]
    where, args = [], []
    if status in STATUS:
        where.append("t.status = ?")
        args.append(status)
    if q:
        where.append(
            "(instr(fold(t.origin), ?) OR instr(fold(t.destination), ?) OR instr(fold(c.name), ?) "
            "OR instr(fold(d.name), ?) OR instr(fold(v.plate), ?) OR instr(fold(v.model), ?) "
            "OR printf('Р-%04d',t.id)=? OR CAST(t.id AS TEXT)=?)"
        )
        args.extend([q.casefold()] * 6 + [q.upper().replace("P-", "Р-"), q])
    rows = db.execute(
        TRIP_SELECT
        + (" WHERE " + " AND ".join(where) if where else "")
        + " ORDER BY t.departure DESC,t.id DESC",
        args,
    ).fetchall()
    main = title_block(
        "Перевозки",
        "Рейсы",
        "Поиск по номеру рейса, маршруту, машине или водителю",
        '<a class="btn" href="/trips/new">Новый рейс</a>',
    )
    main += f"""<section class="panel">{notice(query.get("m", ""))}<form method="get" action="/trips" class="filters">
        {field("q", "Поиск", q, kind="search", extra='placeholder="Р-0001, город, клиент, номер машины"')}
        {select("status", "Статус", STATUS.items(), status, "Все статусы")}{button("Найти")}
        <a class="btn outline" href="/trips">Сбросить</a></form>{trips_table(rows)}</section>"""
    return shell("Рейсы", main, token, "trips")


def trip_version(row):
    return hashlib.sha256(repr([row[k] for k in TRIP_FIELDS]).encode()).hexdigest()


def trip_form(db, token, record=None, trip_id=None, errors=()):
    r = record or {}
    name = f"Рейс Р-{trip_id:04d}" if trip_id else "Новый рейс"
    fields = ""
    if r.get("request_id") and not trip_id:
        fields = f'<input type="hidden" name="request_id" value="{e(r["request_id"])}">'
        name = f'Назначение по заявке № {e(r["request_id"])}'
    if trip_id:
        fields = f'<input type="hidden" name="id" value="{trip_id}">'
        version = r.get("version") or (trip_version(r) if all(k in r for k in TRIP_FIELDS) else "")
        fields += f'<input type="hidden" name="version" value="{e(version)}">'
    options = []
    for kind in ("clients", "drivers", "vehicles"):
        rs = db.execute(f"SELECT * FROM {kind} ORDER BY id").fetchall()
        options.append(
            [
                (
                    x["id"],
                    x["name"]
                    if kind != "vehicles"
                    else f"{x['plate']} · {x['model']} · {number(x['capacity_kg'], 'кг')}",
                )
                for x in rs
            ]
        )
    fields += '<h3>Участники перевозки</h3><div class="form-grid three">'
    for idx, (key, label) in enumerate(
        [
            ("client_id", "Клиент"),
            ("driver_id", "Водитель"),
            ("vehicle_id", "Автомобиль"),
        ]
    ):
        fields += select(key, label, options[idx], r.get(key, ""))
    fields += '</div><h3>Маршрут и график</h3><div class="form-grid">'
    for key, label, input_type, extra in [
        ("origin", "Пункт отправления", "text", 'placeholder="Например, Москва"'),
        ("destination", "Пункт назначения", "text", 'placeholder="Например, Тверь"'),
        ("departure", "Дата и время отправления", "datetime-local", ""),
        ("arrival", "Дата и время прибытия", "datetime-local", ""),
        ("distance_km", "Расстояние, км", "number", 'min="1" step="1"'),
        ("cargo_kg", "Вес груза, кг", "number", 'min="1" step="1"'),
    ]:
        fields += field(key, label, r.get(key, ""), input_type, extra)
    fields += select(
        "status", "Статус", STATUS.items(), r.get("status", "planned"), None
    )
    fields += f'<label class="wide">Примечание<textarea name="notes" rows="2" maxlength="500">{e(r.get("notes", ""))}</textarea></label></div>'
    delete = (
        f'''<form class="delete-form" method="post" action="/trips/delete">{csrf(token)}
    <input type="hidden" name="version" value="{e(version)}"><input type="hidden" name="id" value="{trip_id}"><label><input type="checkbox" name="confirm" required> Подтверждаю удаление рейса</label><button class="danger" type="submit">Удалить рейс</button></form>'''
        if trip_id
        else ""
    )
    main = title_block(
        "Перевозки",
        name,
        "Заполните маршрут, назначьте водителя и автомобиль.",
        '<a class="btn outline" href="/trips">← К рейсам</a>',
    )
    main += f"""<section class="panel form-panel">{alerts(errors)}<form method="post" action="/trips/save">{csrf(token)}{fields}
      <div class="form-actions">{button("Сохранить рейс")}{f'<a class="btn outline" href="/print?id={trip_id}">Маршрутный лист</a>' if trip_id else ""}</div>
      </form>{delete}</section>"""
    return shell(name, main, token, "trips")


def cards_page(db, token, kind, editing=None, values=None, errors=(), message=""):
    name, defs = CARDS[kind]
    rows = db.execute(f"SELECT * FROM {kind} ORDER BY id").fetchall()
    body = "".join(
        "<tr>"
        + "".join(f"<td>{e(row[k])}</td>" for k, _ in defs)
        + f'<td><a href="/cards?kind={kind}&id={row["id"]}">Редактировать</a></td></tr>'
        for row in rows
    )
    table = (
        '<div class="table-wrap"><table><thead><tr>'
        + "".join(f"<th>{e(label)}</th>" for _, label in defs)
        + "<th>Действия</th></tr></thead><tbody>"
        + body
        + "</tbody></table></div>"
        if rows
        else '<div class="empty">Нет записей. Добавьте первую.</div>'
    )
    values = values or {}
    fields = []
    for key, label in defs:
        if key == "capacity_kg":
            fields.append(
                field(key, label, values.get(key, ""), "number", 'min="1" step="1"')
            )
        else:
            input_type = "tel" if key == "phone" else "text"
            fields.append(field(key, label, values.get(key, ""), input_type))
    fields = "".join(fields)
    hidden = f'<input type="hidden" name="kind" value="{kind}"><input type="hidden" name="id" value="{editing or ""}">'
    delete = (
        f"""<form class="delete-form" method="post" action="/cards/delete">{csrf(token)}{hidden}
     <label><input type="checkbox" name="confirm" required> Подтверждаю удаление записи</label>
     <button type="submit" class="danger">Удалить запись</button></form>"""
        if editing
        else ""
    )
    main = title_block(
        "Справочники", name, "Справочник используется при планировании новых рейсов."
    )
    main += f"""{notice(message)}{alerts(errors)}<div class="card-split">
      <section class="panel"><div class="panel-head"><h2>Записи справочника</h2></div>{table}</section>
      <section class="panel form-panel"><h2>{"Редактирование записи" if editing else "Новая запись"}</h2>
      <form method="post" action="/cards/save">{csrf(token)}{hidden}{fields}
        <div class="form-actions">{button("Сохранить")}{f'<a href="/cards?kind={kind}">Отменить</a>' if editing else ""}</div>
      </form>{delete}</section></div>"""
    return shell(name, main, token, kind)


def print_sheet(trip):
    t = trip
    fields = [
        ("Заказчик", t["client"]),
        ("Телефон заказчика", t["client_phone"]),
        ("Водитель", t["driver"]),
        ("Телефон водителя", t["driver_phone"]),
        ("Удостоверение", t["driver_license"]),
        ("Автомобиль", f"{t['model']} · {t['plate']}"),
        ("Плановое отправление", dt(t["departure"])),
        ("Плановое прибытие", dt(t["arrival"])),
        ("Расстояние", number(t["distance_km"], "км")),
        ("Масса груза", number(t["cargo_kg"], "кг")),
        ("Статус", STATUS[t["status"]]),
        ("Примечание", t["notes"] or "—"),
    ]
    pairs = "".join(f"<dt>{e(k)}</dt><dd>{e(v)}</dd>" for k, v in fields)
    # Для маршрутного листа берём данные из рейса и связанных справочников.
    return document(
        "Маршрутный лист",
        f"""<body class="print-page"><main class="sheet">
      <div class="sheet-tools"><a href="/trips">← К рейсам</a><button type="button" onclick="window.print()">Печать / PDF</button></div>
      <div class="eyebrow">РЕЙС / Диспетчерская</div>
      <h1>Маршрутный лист № Р-{t["id"]:04d}</h1><p>Внутренний документ перевозчика</p>
      <div class="sheet-route">{e(t["origin"])} <span>→</span> {e(t["destination"])}</div>
      <dl>{pairs}</dl><div class="signature">Диспетчер _____________________ <span>Водитель _____________________</span></div>
      <div class="sheet-note">Для внутреннего учёта. Не заменяет обязательные транспортные документы.</div>
      </main></body>""",
    )


ROLES = {"admin": "Администратор", "dispatcher": "Диспетчер",
         "driver": "Водитель", "client": "Клиент"}


def upgrade(db, demo):
    if "decision" not in {r[1] for r in db.execute("PRAGMA table_info(requests)")}:
        db.execute("ALTER TABLE requests ADD COLUMN decision TEXT NOT NULL DEFAULT ''")
        db.execute("ALTER TABLE requests ADD COLUMN reason TEXT NOT NULL DEFAULT ''")
    if "role" not in {r[1] for r in db.execute("PRAGMA table_info(users)")}:
        db.execute("ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'dispatcher'")
        db.execute("ALTER TABLE users ADD COLUMN client_id INTEGER REFERENCES clients(id)")
        db.execute("ALTER TABLE users ADD COLUMN driver_id INTEGER REFERENCES drivers(id)")
        db.execute("ALTER TABLE users ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1")
    if demo:
        for role in ("admin", "client", "driver"):
            if db.execute("SELECT 1 FROM users WHERE username=?", (role,)).fetchone():
                continue
            if role != "admin" and not db.execute(
                f"SELECT 1 FROM {role}s WHERE id=1"
            ).fetchone():
                continue
            db.execute("INSERT INTO users(username,password_hash,role,client_id,driver_id) VALUES(?,?,?,?,?)",
                       (role, password_hash(DEMO_PASSWORD), role,
                        1 if role == "client" else None, 1 if role == "driver" else None))


def demo_panel(token, accounts):
    if not accounts:
        return ""
    tiles = ""
    for user in accounts:
        name = user["username"]
        if name in ROLES and user["role"] == name:
            tiles += f"""<form method="post" action="/login">{csrf(token)}
            <input type="hidden" name="quick" value="1">
            <button name="username" value="{name}"><span>{ROLES[name]}<small>{name}</small></span>↗</button></form>"""
    if not tiles:
        return ""
    return f"""<div class="demo"><strong>Быстрый вход</strong>
    <div class="tiles">{tiles}</div></div>"""


def log_event(db, actor, action):
    db.execute("INSERT INTO events(actor,action) VALUES(?,?)", (actor, action))


def action_form(token, path, idx, label, value=""):
    return f"""<form method="post" action="{path}">{csrf(token)}
    <input type="hidden" name="id" value="{idx}">
    <button class="small" name="expected" value="{value}">{label}</button></form>"""


def administration(db, token):
    main = title_block("Администрирование", "Пользователи", "Блокировка закрывает доступ ко всем разделам.")
    for u in db.execute("SELECT * FROM users ORDER BY id"):
        control = "Текущий профиль" if u["role"] == "admin" else action_form(
            token, "/access", u["id"], "Заблокировать" if u["enabled"] else "Разблокировать", u["enabled"])
        main += f"""<article class="panel item"><div><b>{e(u['username'])}</b>
        <small>{ROLES[u['role']]} · {'Активен' if u['enabled'] else 'Заблокирован'}</small></div>{control}</article>"""
    main += "<h2>Последние действия</h2>"
    for row in db.execute("SELECT * FROM events ORDER BY id DESC LIMIT 50"):
        main += f"""<div class="item"><span>{e(row['action'])}</span>
        <small>{e(row['actor'])} · {row['created']}</small></div>"""
    return shell("Пользователи", main, token, "admin")


def requests_page(db, token, client=None, errors=(), data=None):
    data = data or {}
    main = title_block("Заявки", "Заявки на перевозку", "До начала поездки заявку можно отменить." if client else "Сначала показаны заявки, ожидающие решения.")
    if client:
        fields = "".join(field(k, label, data.get(k, ""), kind, "required maxlength=100")
                         for k, label, kind in [("origin","Откуда","text"), ("destination","Куда","text"),
                                                ("cargo_kg","Вес груза, кг","number"), ("departure","Желаемая отправка","datetime-local")])
        main += f"""<section class="panel form-panel">{alerts(errors)}<form method="post" action="/request">
        {csrf(token)}<div class="form-grid">{fields}</div>{button('Отправить заявку')}</form></section>"""
    rows = db.execute("""SELECT r.*, c.name, t.status FROM requests r JOIN clients c ON c.id=r.client_id LEFT JOIN trips t ON t.id=r.trip_id
                         WHERE (? IS NULL OR r.client_id=?) ORDER BY (r.trip_id IS NULL AND r.decision='') DESC, r.id DESC""", (client, client)).fetchall()
    if not rows:
        main += '<div class="panel empty">Заявок пока нет</div>'
    for r in rows:
        control = ""
        if r["trip_id"]:
            control = f"<span>Рейс Р-{r['trip_id']:04d} · {STATUS[r['status']]}</span>"
        if r["decision"]:
            result = "Отменена клиентом" if r["decision"] == "cancelled" else "Отклонена диспетчером"
            control += f'<b class="closed">{result}</b>'
            if r["reason"]:
                control += f'<span>Причина отказа — {e(r["reason"])}</span>'
        elif r["status"] in (None, "planned"):
            if not r["trip_id"]:
                control = "Ожидает диспетчера" if client else f'<a class="btn" href="/assign?id={r["id"]}">Назначить рейс</a>'
            label = "Отменить заявку" if client else "Отклонить заявку"
            reason = "" if client else '<label>Причина отказа<input name="reason" maxlength="240" required placeholder="Например, нет свободной машины"></label>'
            warning = "Назначенный рейс тоже будет отменён." if r["trip_id"] else "Заявка останется в истории."
            control += f"""<details><summary>{label}</summary>
            <form method="post" action="/request/close">{csrf(token)}
            <input type="hidden" name="id" value="{r['id']}">
            <input type="hidden" name="expected" value="{r['trip_id'] or 0}">
            <p>{warning}</p>{reason}<button class="danger" name="confirm" value="yes">{"Подтвердить отмену" if client else "Подтвердить отказ"}</button>
            </form></details>"""
        control = f'<div class="decision">{control}</div>'
        main += f"""<article class="panel item"><div><small>Заявка № {r['id']} · {e(r['name'])}</small>
        <b>{e(r['origin'])} → {e(r['destination'])}</b>
        <small>{dt(r['departure'])} · {number(r['cargo_kg'],'кг')}</small></div>{control}</article>"""
    return shell("Заявки", main, token, "requests")


def personal(db, token, user):
    driver = user["role"] == "driver"
    key = "driver_id" if driver else "client_id"
    title = "Мои рейсы" if driver else "Мои перевозки"
    who = db.execute("SELECT name FROM " + ("drivers" if driver else "clients") + " WHERE id=?", (user[key],)).fetchone()
    main = title_block(ROLES[user['role']], title, e(who[0]), "" if driver else
                       '<a class="btn" href="/requests">Новая заявка</a>')
    rows = db.execute(TRIP_SELECT + f""" WHERE t.{key}=? ORDER BY CASE t.status
                      WHEN 'active' THEN 0 WHEN 'planned' THEN 1 ELSE 2 END,t.departure DESC""", (user[key],)).fetchall()
    if not rows:
        main += '<div class="panel empty">Назначенных рейсов пока нет</div>'
    for r in rows:
        controls = ""
        if driver:
            controls = f'<a href="/print?id={r["id"]}">Маршрутный лист</a>'
            if r["status"] in ("planned", "active"):
                controls += action_form(token, "/advance", r["id"],
                    "Начать рейс" if r["status"] == "planned" else "Завершить рейс", r["status"])
        main += f"""<article class="panel journey"><div class="item"><b>Р-{r['id']:04d}</b>{badge(r['status'])}</div>
        <h2>{e(r['origin'])} → {e(r['destination'])}</h2>
        <p>{dt(r['departure'])} — {dt(r['arrival'])} · {number(r['distance_km'],'км')} · {number(r['cargo_kg'],'кг')}</p>
        <div class="item"><span>{e(r['model'])} · {e(r['plate'])}<small>{e(r['client'] if driver else r['driver'])}</small></span>{controls}</div></article>"""
    return shell(title, main, token, "home")


def submit_request(db, token, user, data):
    errors = []
    a = required(data,"origin","Откуда",errors)
    b = required(data,"destination","Куда",errors)
    weight = positive(data,"cargo_kg","Вес груза",errors)
    when = data.get("departure","")
    if a.casefold() == b.casefold():
        errors.append("Укажите разные города.")
    try:
        if datetime.strptime(when,"%Y-%m-%dT%H:%M") <= datetime.now():
            errors.append("Выберите время в будущем.")
    except ValueError:
        errors.append("Проверьте время отправки.")
    if errors:
        return requests_page(db,token,user["client_id"],errors,data)
    result = db.execute("INSERT INTO requests(client_id,origin,destination,cargo_kg,departure) VALUES(?,?,?,?,?)",
                        (user["client_id"],a,b,weight,when))
    log_event(db,user["username"],f"Создана заявка № {result.lastrowid}")



class RejsServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, db_path, demo=True):
        self.pair_key = None
        self.link = None
        self.demo = demo
        self.db_path = db_path
        self.sessions = {}
        self.login_nonces = {}
        super().__init__(address, Handler)


class Handler(BaseHTTPRequestHandler):
    def send(self, data, status=200, headers=None, kind="text/html; charset=utf-8"):
        raw = data.encode("utf-8") if isinstance(data, str) else data
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        cacheable = urlsplit(self.path).path in ("/assets/style.css","/sync.js","/icon-192.png","/icon-512.png")
        self.send_header("Cache-Control", "private, max-age=600" if cacheable else "no-store")
        for k, v in (headers or {}).items():
            if self.server.pair_key and k.lower()=="set-cookie" and "; Secure" not in v:
                v += "; Secure"
            self.send_header(k, v)
        self.end_headers()
        if raw:
            self.wfile.write(raw)

    def redir(self, path, headers=None):
        self.send("", 303, {"Location": path, **(headers or {})})

    def cookies(self):
        try:
            return SimpleCookie(self.headers.get("Cookie", ""))
        except CookieError:
            return SimpleCookie()

    def session(self):
        cookie = self.cookies().get(f"reis_session_{self.server.server_port}")
        if not cookie:
            return None, None
        token = cookie.value
        session = self.server.sessions.get(token)
        if not session or session[1] < time.monotonic():
            self.server.sessions.pop(token, None)
            return None, None
        return token, session[0]

    def render_login(self, error="", name="", status=200, signup=None):
        token = secrets.token_urlsafe(24)
        now = time.monotonic()
        for k, x in list(self.server.login_nonces.items()):
            if x < now:
                self.server.login_nonces.pop(k, None)
        self.server.login_nonces[token] = now + 900
        accounts = []
        if self.server.demo:
            with connect(self.server.db_path) as db:
                accounts = db.execute("SELECT username,role FROM users WHERE enabled=1 ORDER BY id").fetchall()
        self.send(
            login(token, error, name, accounts, signup),
            status,
            {
                "Set-Cookie": f"reis_login_{self.server.server_port}_{token}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age=900"
            },
        )

    def form(self):
        length = int(self.headers.get("Content-Length", "0"))
        if (
            not 0 < length <= 16_384
            or self.headers.get_content_type() != "application/x-www-form-urlencoded"
        ):
            raise ValueError
        return {
            k: v[0]
            for k, v in parse_qs(
                self.rfile.read(length).decode("utf-8"),
                keep_blank_values=True,
                max_num_fields=40,
            ).items()
        }

    def missing(self, token):
        self.send(
            shell(
                "Страница не найдена",
                title_block(
                    "404 / РЕЙС",
                    "Страница не найдена",
                    "Вернитесь в рабочую область.",
                    '<a class="btn" href="/">К обзору</a>',
                ),
                token,
            ),
            404,
        )

    def denied(self, status=403, msg="Недостаточно прав для этого действия."):
        return self.send(document("Доступ", f'<body><main><h2>{msg}</h2><a href="/">Вернуться в кабинет</a></main></body>'), status)

    def account(self, db, user):
        row = db.execute("SELECT * FROM users WHERE username=? AND enabled=1", (user,)).fetchone()
        if row and row["role"] in ROLES:
            current_role.set(row["role"])
            return row

    def paired(self):
        if not self.server.pair_key:
            return True
        cookie = self.cookies().get("__Host-reis_device")
        return cookie and hmac.compare_digest(cookie.value.encode(), self.server.pair_key.encode())

    def pairing(self, error=""):
        return self.send(document("Подключение", f"""<body class="login"><main class="panel pair">
        <h1>Рейс</h1><p>Введите код из окна «Подключить телефон» на компьютере.</p>
        <form action="/pair" method="post"><label>Код устройства<input type="password" name="key" autocomplete="off" required></label>
        <button>Подключиться</button></form><p>{error}</p></main></body>"""))

    def do_GET(self):
        page = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(page.query, keep_blank_values=True).items()}
        static = {"/manifest.webmanifest":"application/manifest+json","/sync.js":"text/javascript",
                  "/sw.js":"text/javascript","/icon-192.png":"image/png","/icon-512.png":"image/png"}
        if page.path == "/favicon.ico":
            return self.send(b"",204)
        if page.path in static:
            return self.send((ROOT/"assets"/page.path[1:]).read_bytes(),kind=static[page.path])
        if page.path == "/connect" and self.server.link:
            if self.headers.get("Host") != "127.0.0.1:8020":
                return self.denied()
            return self.send(self.server.link.panel())
        if page.path == "/assets/style.css":
            return self.send(
                (ROOT / "assets/style.css").read_bytes(), kind="text/css; charset=utf-8"
            )
        if not self.paired():
            return self.pairing()
        token, user = self.session()
        if page.path == "/register":
            return self.render_login(signup={})
        if page.path == "/login":
            return self.redir("/") if user else self.render_login()
        if not user:
            return self.redir("/login")
        with connect(self.server.db_path) as db:
            u = self.account(db, user)
            if not u:
                self.server.sessions.pop(token, None)
                return self.redir("/login")
            role = u["role"]
            if (role == "client" and not u["client_id"]) or (role == "driver" and not u["driver_id"]):
                return self.denied()
            if page.path == "/requests" and role != "driver":
                return self.send(requests_page(db, token, u["client_id"]))
            if role in ("client", "driver"):
                if page.path == "/":
                    return self.send(personal(db, token, u))
                if role == "driver" and page.path == "/print":
                    trip = db.execute(TRIP_SELECT + " WHERE t.id=? AND t.driver_id=?",
                                      (parse_id(q.get("id","")), u["driver_id"])).fetchone()
                    if trip:
                        return self.send(print_sheet(trip))
                return self.denied()
            if page.path == "/admin":
                return self.send(administration(db, token)) if role == "admin" else self.denied()
            if page.path == "/assign":
                row = db.execute("SELECT * FROM requests WHERE id=? AND trip_id IS NULL AND decision=''",
                                 (parse_id(q.get("id","")),)).fetchone()
                if not row:
                    return self.denied(409, "Заявка уже обработана или не найдена.")
                return self.send(trip_form(db, token, dict(row, request_id=row["id"])))
            if page.path == "/":
                return self.send(dashboard(db, token))
            if page.path == "/trips":
                return self.send(trip_list(db, q, token))
            if page.path == "/trips/new":
                return self.send(trip_form(db, token))
            if page.path in {"/trips/edit", "/print"}:
                row = db.execute(
                    TRIP_SELECT + " WHERE t.id=?", (parse_id(q.get("id", "")),)
                ).fetchone()
                if not row:
                    return self.missing(token)
                return self.send(
                    print_sheet(row)
                    if page.path == "/print"
                    else trip_form(db, token, dict(row), row["id"])
                )
            if page.path == "/cards" and q.get("kind") in CARDS:
                kind = q["kind"]
                idx = parse_id(q.get("id", ""))
                row = (
                    db.execute(f"SELECT * FROM {kind} WHERE id=?", (idx,)).fetchone()
                    if idx
                    else None
                )
                if q.get("id") and not row:
                    return self.missing(token)
                return self.send(
                    cards_page(
                        db,
                        token,
                        kind,
                        idx,
                        dict(row) if row else None,
                        message=q.get("m", ""),
                    )
                )
        self.missing(token)

    def do_POST(self):
        page = urlsplit(self.path).path
        try:
            data = self.form()
        except ValueError:
            return self.send(
                "Некорректная форма.", 400, kind="text/plain; charset=utf-8"
            )
        if self.server.pair_key and page == "/pair":
            if hmac.compare_digest(data.get("key","").strip().lower().encode(),self.server.pair_key.encode()):
                return self.redir("/login", {"Set-Cookie":f"__Host-reis_device={self.server.pair_key}; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age=86400"})
            return self.pairing("Код не подошёл. Проверьте код на ПК.")
        if not self.paired():
            return self.denied()
        token, user = self.session()
        if page == "/register":
            return self.post_login(data, user, registering=True)
        if page == "/login":
            return self.post_login(data, user)
        if not user:
            return self.redir("/login")
        if not hmac.compare_digest(token.encode(), data.get("csrf", "").encode()):
            return self.send(
                "Форма устарела. Обновите страницу.",
                403,
                kind="text/plain; charset=utf-8",
            )
        if page == "/logout":
            self.server.sessions.pop(token, None)
            return self.redir(
                "/login",
                {
                    "Set-Cookie": f"reis_session_{self.server.server_port}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"
                },
            )
        idx = parse_id(data.get("id", ""))
        with connect(self.server.db_path) as db:
            # Проверяем занятость и сохраняем рейс в одной транзакции, чтобы избежать двойного назначения.
            db.execute("BEGIN IMMEDIATE")
            u = self.account(db, user)
            if not u:
                return self.denied()
            role = u["role"]
            if page == "/request/close":
                client = role == "client"
                if role not in ("admin", "dispatcher", "client") or (client and not u["client_id"]):
                    return self.denied()
                req = db.execute("SELECT * FROM requests WHERE id=?", (idx,)).fetchone()
                if not req or (client and req["client_id"] != u["client_id"]):
                    return self.denied()
                if req["decision"] or str(req["trip_id"] or 0) != data.get("expected"):
                    return self.denied(409, "Заявка изменилась. Проверьте её статус.")
                reason = "" if client else data.get("reason", "").strip()
                if data.get("confirm") != "yes" or (not client and not 1 <= len(reason) <= 240):
                    return self.denied(422, "Подтвердите действие. Для отказа нужна причина до 240 символов.")
                if req["trip_id"]:
                    changed = db.execute("""UPDATE trips SET status='cancelled'
                        WHERE id=? AND client_id=? AND status='planned'""",
                        (req["trip_id"],req["client_id"])).rowcount
                    if not changed:
                        return self.denied(409,"Можно отменить только запланированный рейс.")
                decision = "cancelled" if client else "rejected"
                db.execute("UPDATE requests SET decision=?, reason=? WHERE id=?", (decision,reason,idx))
                action = "Отмена" if client else "Отказ"
                log_event(db, user, f"{action} · заявка № {idx}" + (f" · {reason}" if reason else ""))
                db.commit()
                return self.redir("/requests")
            if role == "client" and u["client_id"] and page == "/request":
                error = submit_request(db, token, u, data)
                if error:
                    return self.send(error, 422)
                db.commit()
                return self.redir("/requests")
            if role == "driver" and page == "/advance":
                old = data.get("expected")
                new = {"planned":"active", "active":"done"}.get(old)
                if not new or not db.execute("UPDATE trips SET status=? WHERE id=? AND driver_id=? AND status=?",
                                             (new, idx, u["driver_id"], old)).rowcount:
                    return self.denied(409,"Рейс недоступен или его статус уже изменился.")
                log_event(db,user,f"Рейс Р-{idx:04d} · {STATUS[new]}")
                db.commit()
                return self.redir("/")
            if role not in ("admin","dispatcher"):
                return self.denied()
            if page == "/access":
                if role != "admin":
                    return self.denied()
                target = db.execute("SELECT * FROM users WHERE id=? AND role!='admin' AND enabled=?",
                                    (idx,data.get("expected",""))).fetchone()
                if not target:
                    return self.denied(409,"Обновите список пользователей.")
                db.execute("UPDATE users SET enabled=1-enabled WHERE id=?", (idx,))
                for key, session in list(self.server.sessions.items()):
                    if session[0] == target["username"]:
                        self.server.sessions.pop(key, None)
                action = "Блокировка" if target["enabled"] else "Разблокировка"
                log_event(db, user, action + " · " + target["username"])
                db.commit()
                return self.redir("/admin")
            if page in {"/trips/save", "/trips/delete"}:
                return self.write_trip(db, token, page, data, idx)
            if page in {"/cards/save", "/cards/delete"} and data.get("kind") in CARDS:
                return self.write_card(db, token, page, data, idx)
        self.missing(token)

    def post_login(self, data, user, registering=False):
        if user and not registering:
            return self.redir("/")
        login_token = data.get("csrf", "")
        cookie = self.cookies().get(f"reis_login_{self.server.server_port}_{login_token}")
        expiry = 0
        if cookie and hmac.compare_digest(cookie.value.encode(), login_token.encode()):
            expiry = self.server.login_nonces.pop(login_token, 0)
        if expiry < time.monotonic():
            return self.render_login("Форма устарела. Попробуйте ещё раз.", status=403)
        username = data.get("username", "").strip()
        if registering:
            def reject(message):
                return self.render_login(message, username, 422, data)
            name = data.get("name","").strip()
            phone = data.get("phone","").strip()
            password = data.get("password","")
            if not 1 <= len(name) <= 100 or not re.fullmatch(r"[+0-9 ()-]{7,24}",phone) or not 7 <= sum(c.isdigit() for c in phone) <= 15:
                return reject("Укажите имя и телефон с кодом города или оператора.")
            if not re.fullmatch(r"[A-Za-zА-Яа-яЁё0-9_.-]{3,40}",username) or username.casefold() in ROLES:
                return reject("Выберите другой логин от 3 до 40 символов без пробелов.")
            if not 8 <= len(password) <= 256 or not password.strip():
                return reject("Пароль должен содержать от 8 до 256 символов.")
            digest = password_hash(password)
            with connect(self.server.db_path) as db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("SELECT 1 FROM users WHERE fold(username)=?",(username.casefold(),)).fetchone():
                    return reject("Этот логин уже занят.")
                client_id = db.execute("INSERT INTO clients(name,phone) VALUES(?,?)",(name,phone)).lastrowid
                db.execute("INSERT INTO users(username,password_hash,role,client_id) VALUES(?,?,'client',?)",(username,digest,client_id))
            return self.start_session(username, "client")
        with connect(self.server.db_path) as db:
            row = db.execute(
                "SELECT * FROM users WHERE username=?", (username,)
            ).fetchone()
        password = data.get("password", "")
        if (self.server.demo and data.get("quick") == "1" and row
                and username in ROLES and row["role"] == username):
            password = DEMO_PASSWORD
        if (
            not row or not row["enabled"]
            or len(password) > 256
            or not verify_password(password, row["password_hash"])
        ):
            return self.render_login("Неверный логин или пароль.", username, 401)
        return self.start_session(username, row["role"])

    def start_session(self, username, role):
        token = secrets.token_urlsafe(32)
        self.server.sessions[token] = (username, time.monotonic() + SESSION_TTL)
        return self.redir(
            "/admin" if role == "admin" else "/",
            {
                "Set-Cookie": f"reis_session_{self.server.server_port}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_TTL}"
            },
        )

    def write_trip(self, db, token, page, data, idx):
        row = (
            db.execute("SELECT * FROM trips WHERE id=?", (idx,)).fetchone()
            if idx
            else None
        )
        if data.get("id") and not row:
            return self.missing(token)
        linked = db.execute("SELECT client_id,decision FROM requests WHERE trip_id=?", (idx,)).fetchone() if idx else None
        if linked and linked["decision"]:
            return self.denied(409,"Заявка закрыта. Для новой перевозки создайте новый рейс.")
        if linked and page.endswith("/save") and str(linked["client_id"]) != data.get("client_id"):
            return self.denied(409,"Нельзя менять клиента связанной заявки.")
        if row and data.get("version") and data["version"] != trip_version(row):
            return self.denied(409,"Другой пользователь изменил рейс. Откройте свежую запись.")
        if page.endswith("/delete"):
            if not row:
                return self.missing(token)
            if data.get("confirm") != "on":
                return self.send(
                    trip_form(
                        db,
                        token,
                        dict(row),
                        idx,
                        ["Подтвердите удаление рейса флажком."],
                    ),
                    422,
                )
            log_event(db, current_role.get(), f"Удалён рейс Р-{idx:04d}")
            db.execute("DELETE FROM trips WHERE id=?", (idx,))
            db.commit()
            return self.redir("/trips?" + urlencode({"m": "Рейс удалён."}))
        request_id = parse_id(data.get("request_id", ""))
        if data.get("request_id"):
            req = db.execute("SELECT * FROM requests WHERE id=? AND trip_id IS NULL AND decision=''", (request_id,)).fetchone()
            if idx or not req:
                return self.denied(409,"Заявка уже обработана или не найдена.")
            if str(req["client_id"]) != data.get("client_id"):
                return self.send(trip_form(db, token, data, errors=["Нельзя менять клиента заявки."]),422)
        clean, errs = validate_trip(db, data, idx)
        if errs:
            return self.send(trip_form(db, token, data, idx, errs), 422)
        vals = [clean[k] for k in TRIP_FIELDS]
        if idx:
            db.execute(
                "UPDATE trips SET "
                + ",".join(k + "=?" for k in TRIP_FIELDS)
                + " WHERE id=?",
                (*vals, idx),
            )
        else:
            db.execute(
                "INSERT INTO trips("
                + ",".join(TRIP_FIELDS)
                + ") VALUES ("
                + ",".join("?" * len(TRIP_FIELDS))
                + ")",
                vals,
            )
            idx = db.execute("SELECT last_insert_rowid()").fetchone()[0]
            if request_id:
                db.execute("UPDATE requests SET trip_id=? WHERE id=?", (idx, request_id))
        log_event(db, current_role.get(), f"Сохранён рейс Р-{idx:04d} · {STATUS[clean['status']]}")
        db.commit()
        return self.redir("/trips?" + urlencode({"m": "Рейс сохранён."}))

    def write_card(self, db, token, page, data, idx):
        kind = data["kind"]
        row = (
            db.execute(f"SELECT * FROM {kind} WHERE id=?", (idx,)).fetchone()
            if idx
            else None
        )
        if data.get("id") and not row:
            return self.missing(token)
        if page.endswith("/delete"):
            if not row:
                return self.missing(token)
            if data.get("confirm") != "on":
                return self.send(
                    cards_page(
                        db,
                        token,
                        kind,
                        idx,
                        dict(row),
                        ["Подтвердите удаление записи флажком."],
                    ),
                    422,
                )
            try:
                db.execute(f"DELETE FROM {kind} WHERE id=?", (idx,))
            except sqlite3.IntegrityError:
                return self.send(
                    cards_page(
                        db,
                        token,
                        kind,
                        idx,
                        dict(row),
                        [
                            "Запись используется в рейсе, заявке или профиле. Удаление невозможно."
                        ],
                    ),
                    409,
                )
            db.commit()
            return self.redir(
                "/cards?" + urlencode({"kind": kind, "m": "Запись удалена."})
            )
        clean, errs = validate_card(db, kind, data, idx)
        if errs:
            return self.send(cards_page(db, token, kind, idx, data, errs), 422)
        keys = list(clean)
        vals = [clean[key] for key in keys]
        try:
            if idx:
                db.execute(
                    f"UPDATE {kind} SET "
                    + ",".join(k + "=?" for k in keys)
                    + " WHERE id=?",
                    (*vals, idx),
                )
            else:
                db.execute(
                    f"INSERT INTO {kind}("
                    + ",".join(keys)
                    + ") VALUES ("
                    + ",".join("?" * len(keys))
                    + ")",
                    vals,
                )
        except sqlite3.IntegrityError:
            return self.send(
                cards_page(
                    db,
                    token,
                    kind,
                    idx,
                    data,
                    [
                        "Такой регистрационный номер уже есть. Укажите уникальное значение."
                    ],
                ),
                409,
            )
        db.commit()
        return self.redir(
            "/cards?" + urlencode({"kind": kind, "m": "Запись сохранена."})
        )


def main():
    parser = argparse.ArgumentParser(
        description="Рейс — локальная диспетчерская система"
    )
    parser.add_argument("--open-browser", action="store_true", help="Открыть страницу входа")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--db", type=Path, default=ROOT / "reis.sqlite3")
    parser.add_argument(
        "--no-demo", action="store_true", help="Создать пустой справочник в новой БД"
    )
    args = parser.parse_args()
    setup(args.db, not args.no_demo)
    with RejsServer(("127.0.0.1", args.port), args.db, not args.no_demo) as server:
        print(f"Рейс · http://127.0.0.1:{server.server_port}", flush=True)
        if args.open_browser:
            import webbrowser
            webbrowser.open(f"http://127.0.0.1:{server.server_port}/login")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
