"""Модульные, компонентные и интеграционные тесты на временных базах."""

import re
import sqlite3
import tempfile
import threading
import unittest
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import HTTPCookieProcessor, Request, build_opener

from app import (
    DEMO_PASSWORD,
    DEMO_USER,
    STAT_SQL,
    RejsServer,
    connect,
    password_hash,
    setup,
    validate_trip,
    verify_password,
)


def example(**kwargs):
    return {
        "client_id": "1",
        "driver_id": "1",
        "vehicle_id": "1",
        "origin": "Москва",
        "destination": "Казань",
        "departure": "2026-12-20T08:30",
        "arrival": "2026-12-20T16:00",
        "distance_km": "822",
        "cargo_kg": "1100",
        "status": "planned",
        "notes": "Тестовый рейс.",
        **kwargs,
    }


class Unit(unittest.TestCase):
    def test_password_hash_and_verification(self):
        first, second = password_hash("correct"), password_hash("correct")
        self.assertNotEqual(first, second)
        self.assertTrue(verify_password("correct", first))
        self.assertFalse(verify_password("incorrect", first))


class DB(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "test.sqlite3"
        setup(self.path)

    def test_rejects_bad_time_and_over_capacity(self):
        with connect(self.path) as db:
            _, errs = validate_trip(
                db, example(arrival="2026-12-20T07:30", cargo_kg="2000")
            )
        self.assertTrue(any("позже отправления" in x for x in errs))
        self.assertTrue(any("превышает грузоподъёмность" in x for x in errs))

    def test_overlap_guard_and_exact_boundary(self):
        with connect(self.path) as db:
            _, over = validate_trip(
                db, example(departure="2026-12-09T12:14", arrival="2026-12-09T12:45")
            )
            _, touch = validate_trip(
                db, example(departure="2026-12-09T12:15", arrival="2026-12-09T12:45")
            )
        self.assertTrue(any("уже заняты" in x for x in over))
        self.assertFalse(touch)

    def test_foreign_keys_and_aggregates(self):
        with connect(self.path) as db:
            self.assertEqual(
                tuple(db.execute(STAT_SQL).fetchone()), (6, 2, 2, 45, 162, 272)
            )
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("DELETE FROM vehicles WHERE id=1")


class HTTP(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "test.sqlite3"
        setup(self.path)
        self.server = RejsServer(("127.0.0.1", 0), self.path)
        self.worker = threading.Thread(
            target=self.server.serve_forever, args=(0.01,), daemon=True
        )
        self.worker.start()
        self.addCleanup(self.finish)
        self.host = f"http://127.0.0.1:{self.server.server_port}"
        self.opener = build_opener(HTTPCookieProcessor(CookieJar()))

    def finish(self):
        self.server.shutdown()
        self.worker.join()
        self.server.server_close()

    def request(self, path, params=None):
        data = urlencode(params).encode() if params is not None else None
        req = Request(self.host + path, data=data)
        try:
            response = self.opener.open(req, timeout=4)
        except HTTPError as exc:
            response = exc
        with response:
            return response.status, response.read().decode(), response.geturl()

    @staticmethod
    def token(body):
        return re.search(r'name="csrf" value="([^"]+)"', body).group(1)

    def login(self):
        _, body, _ = self.request("/login")
        status, body, _ = self.request(
            "/login",
            {
                "csrf": self.token(body),
                "username": DEMO_USER,
                "password": DEMO_PASSWORD,
            },
        )
        self.assertEqual(status, 200)
        return self.token(body)

    def sign_in_as(self, name):
        self.opener = build_opener(HTTPCookieProcessor(CookieJar()))
        token = self.token(self.request("/login")[1])
        code, body, _ = self.request("/login", {"username":name, "password":DEMO_PASSWORD, "csrf":token})
        self.assertEqual(code, 200)
        return self.token(body)

    def test_scoped_access(self):
        for role in ("client", "driver"):
            token = self.sign_in_as(role)
            self.assertNotIn("Р-0002", self.request("/")[1])
            for path in ("/admin", "/trips", "/trips/edit?id=2", "/print?id=2", "/cards?kind=drivers"):
                self.assertEqual(self.request(path)[0], 403)
            self.assertEqual(self.request("/trips/save", example(csrf=token))[0], 403)
            self.assertEqual(self.request("/access", {"csrf":token, "id":"1"})[0], 403)
        self.assertEqual(self.request("/advance", {"csrf":token, "id":"2", "expected":"active"})[0],409)
        self.assertEqual(self.request("/print?id=1")[0],200)

    def test_delivery(self):
        token = self.sign_in_as("client")
        data = example(csrf=token, departure="2099-12-20T08:30", arrival="2099-12-20T16:00")
        self.assertEqual(self.request("/request", dict(data,cargo_kg="0"))[0],422)
        self.assertIn("Ожидает", self.request("/request", data)[1])
        data.update(csrf=self.sign_in_as("dispatcher"), request_id="1")
        self.assertIn('name="request_id"',self.request("/assign?id=1")[1])
        self.assertEqual(self.request("/trips/save",data)[0],200)
        self.assertEqual(self.request("/trips/save",data)[0],409)
        token = self.sign_in_as("driver")
        for state in ("planned", "active"):
            params = {"csrf":token, "id":"7", "expected":state}
            self.assertEqual(self.request("/advance",params)[0],200)
            self.assertEqual(self.request("/advance",params)[0],409)
        self.sign_in_as("client")
        self.assertIn("Р-0007", self.request("/requests")[1])
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT status FROM trips WHERE id=7").fetchone()[0],"done")
        self.sign_in_as("admin")
        self.assertIn("Р-0007 · Выполнен",self.request("/admin")[1])

    def test_access_revocation(self):
        self.sign_in_as("driver")
        other = self.opener
        token = self.sign_in_as("admin")
        with connect(self.path) as db:
            idx = str(db.execute("SELECT id FROM users WHERE username='driver'").fetchone()[0])
        for state in ("1","0"):
            self.assertEqual(self.request("/access",{"id":idx,"csrf":token,"expected":state})[0],200)
        self.opener = other
        self.assertTrue(self.request("/")[2].endswith("/login"))
        self.sign_in_as("driver")

    def test_restart(self):
        setup(self.path)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM users").fetchone()[0],4)
            self.assertEqual(db.execute("SELECT count(*) FROM trips").fetchone()[0],6)


    def test_mobile_pairing_gate(self):
        self.server.pair_key = "a"*16
        for path in ("/", "/login", "/admin", "/print?id=1", "/connect"):
            body = self.request(path)[1]
            self.assertIn('action="/pair"', body)
            self.assertNotIn("reis-demo", body)
        self.assertEqual(self.request("/login", {"username":"admin","password":"reis-demo"})[0],403)
        self.assertIn("Код не подошёл",self.request("/pair",{"key":"wrong"})[1])
        self.assertIn("standalone",self.request("/manifest.webmanifest")[1])

    def test_stale_trip_form(self):
        token = self.login()
        form = self.request("/trips/edit?id=1")[1]
        version = re.search('name="version" value="([^"]+)"',form).group(1)
        with connect(self.path) as db:
            db.execute("UPDATE trips SET status='done' WHERE id=1")
        self.assertEqual(self.request("/trips/save",example(id="1",csrf=token,version=version))[0],409)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT status FROM trips WHERE id=1").fetchone()[0],"done")


    def make_request(self):
        token = self.sign_in_as("client")
        self.request("/request", example(csrf=token, departure="2099-12-20T08:30"))
        return {"id":"1","csrf":token,"expected":"0","confirm":"yes"}

    def test_cancel_pending(self):
        data = self.make_request()
        self.assertIn("Отменена клиентом", self.request("/request/close",data)[1])
        self.assertEqual(self.request("/request/close",data)[0],409)
        token = self.sign_in_as("dispatcher")
        self.assertEqual(self.request("/assign?id=1")[0],409)
        self.assertEqual(self.request("/trips/save",example(csrf=token,request_id="1"))[0],409)

    def test_dispatcher_reject(self):
        data = self.make_request()
        data["csrf"] = self.sign_in_as("driver")
        self.assertEqual(self.request("/request/close",data)[0],403)
        data["csrf"] = self.sign_in_as("dispatcher")
        self.assertEqual(self.request("/request/close",data)[0],422)
        self.assertIn("Отклонена",self.request("/request/close",dict(data,reason="Нет <машин>"))[1])
        self.sign_in_as("client")
        self.assertIn("Нет &lt;машин&gt;",self.request("/requests")[1])

    def test_cancel_assigned(self):
        data = self.make_request()
        with connect(self.path) as db:
            db.execute("UPDATE requests SET client_id=2")
        self.assertEqual(self.request("/request/close",data)[0],403)
        with connect(self.path) as db:
            db.execute("UPDATE requests SET client_id=1,trip_id=1")
        self.assertEqual(self.request("/request/close",data)[0],409)
        data["expected"]="1"
        self.assertEqual(self.request("/request/close",data)[0],409)
        with connect(self.path) as db:
            db.execute("UPDATE trips SET status='planned' WHERE id=1")
        self.assertEqual(self.request("/request/close",data)[0],200)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT status FROM trips WHERE id=1").fetchone()[0],"cancelled")
        token=self.sign_in_as("dispatcher")
        self.assertEqual(self.request("/trips/save",example(csrf=token,id="1"))[0],409)


    def test_two_login_tabs(self):
        token = self.token(self.request("/login")[1])
        self.request("/login")
        params = {"csrf": token, "username": DEMO_USER, "password": DEMO_PASSWORD}
        self.assertEqual(self.request("/login", params)[0], 200)
        self.assertEqual(self.request("/trips")[2], self.host + "/trips")

    def test_login_gate_wrong_password_correct_login_logout(self):
        _, body, url = self.request("/trips")
        self.assertTrue(url.endswith("/login"))
        status, body, _ = self.request(
            "/login",
            {"csrf": self.token(body), "username": DEMO_USER, "password": "wrong"},
        )
        self.assertEqual(status, 401)
        self.assertIn("Неверный логин или пароль", body)
        csrf = self.login()
        self.assertIn("Диспетчерская доска", self.request("/")[1])
        self.assertTrue(self.request("/logout", {"csrf": csrf})[2].endswith("/login"))
        self.assertTrue(self.request("/print?id=1")[2].endswith("/login"))

    def test_quick_login_and_dashboard_links(self):
        body = self.request("/login")[1]
        self.assertNotIn(DEMO_PASSWORD, body)
        code, home, _ = self.request("/login", {"csrf": self.token(body), "username": DEMO_USER, "quick": "1"})
        self.assertEqual(code, 200)
        self.assertIn("/trips?status=planned", home)
        self.assertNotIn("вымышлены", home)
        for query in ("Р-0001", "учеб-101", "москва"):
            page = self.request("/trips?q=" + quote(query))[1]
            self.assertIn("Р-0001", page)

    def test_trip_create_search_edit_print_delete(self):
        csrf = self.login()
        trip = example(csrf=csrf)
        code, body, _ = self.request("/trips/save", trip)
        self.assertEqual(code, 200)
        self.assertIn("Рейс сохранён.", body)
        self.assertIn(
            "Казань",
            self.request("/trips?" + urlencode({"q": "Казань", "status": "planned"}))[
                1
            ],
        )
        with connect(self.path) as db:
            tid = db.execute(
                "SELECT id FROM trips WHERE destination=?", ("Казань",)
            ).fetchone()["id"]
        trip.update(id=tid, distance_km="830")
        self.assertEqual(self.request("/trips/save", trip)[0], 200)
        _, sheet, _ = self.request(f"/print?id={tid}")
        for term in (
            "Маршрутный лист",
            "Казань",
            "830 км",
            "Кирилл Орлов",
            "ГАЗель Next",
        ):
            self.assertIn(term, sheet)
        self.assertEqual(
            self.request("/trips/delete", {"csrf": csrf, "id": tid})[0], 422
        )
        self.assertIn(
            "Рейс удалён",
            self.request("/trips/delete", {"csrf": csrf, "id": tid, "confirm": "on"})[
                1
            ],
        )
        self.assertEqual(self.request(f"/print?id={tid}")[0], 404)

    def test_validation_retains_fields_and_csrf_blocks_write(self):
        csrf = self.login()
        code, body, _ = self.request("/trips/save", example(csrf=csrf, cargo_kg="2500"))
        self.assertEqual(code, 422)
        self.assertIn("превышает грузоподъёмность", body)
        self.assertIn('value="2500"', body)
        self.assertEqual(self.request("/trips/save", example(csrf="нет"))[0], 403)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM trips").fetchone()[0], 6)

    def test_directory_crud_and_restrict(self):
        csrf = self.login()
        for kind, values, rename in (
            (
                "clients",
                {"name": "Тест-клиент", "phone": "+7 (000) 555-23-23"},
                {"name": "Тест-клиент 2"},
            ),
            (
                "drivers",
                {
                    "name": "Тест-водитель",
                    "phone": "+7 (000) 555-23-24",
                    "license": "TEST-569",
                },
                {"name": "Тест-водитель 2"},
            ),
            (
                "vehicles",
                {"plate": "TEST-101", "model": "Тест-авто", "capacity_kg": "555"},
                {"model": "Тест-авто 2"},
            ),
        ):
            with self.subTest(kind=kind):
                params = {"kind": kind, "csrf": csrf, **values}
                self.assertIn(
                    "Запись сохранена", self.request("/cards/save", params)[1]
                )
                with connect(self.path) as db:
                    idx = db.execute(f"SELECT MAX(id) FROM {kind}").fetchone()[0]
                self.assertIn(
                    next(iter(rename.values())),
                    self.request("/cards/save", {**params, **rename, "id": idx})[1],
                )
                self.assertIn(
                    "Запись удалена",
                    self.request(
                        "/cards/delete",
                        {"csrf": csrf, "kind": kind, "id": idx, "confirm": "on"},
                    )[1],
                )
        code, body, _ = self.request(
            "/cards/delete", {"csrf": csrf, "kind": "drivers", "id": 1, "confirm": "on"}
        )
        self.assertEqual(code, 409)
        self.assertIn("Запись используется в рейсе", body)

    def test_invalid_ids_do_not_create_or_edit_records(self):
        csrf = self.login()
        for bad_id in ("oops", "-1", "9223372036854775808", "999"):
            with self.subTest(id=bad_id):
                self.assertEqual(
                    self.request("/cards?kind=vehicles&id=" + bad_id)[0], 404
                )
                self.assertEqual(
                    self.request("/trips/save", example(csrf=csrf, id=bad_id))[0], 404
                )
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM trips").fetchone()[0], 6)

    def test_edited_weight_prints_from_saved_record(self):
        csrf = self.login()
        trip = example(
            csrf=csrf,
            id="1",
            origin="Москва",
            destination="Тверь",
            departure="2026-12-09T08:30",
            arrival="2026-12-09T12:15",
            distance_km="178",
            cargo_kg="2500",
            status="active",
        )
        status, body, _ = self.request("/trips/save", trip)
        self.assertEqual(status, 422)
        self.assertIn('value="2500"', body)
        self.assertIn("превышает грузоподъёмность", body)
        trip["cargo_kg"] = "1200"
        self.assertEqual(self.request("/trips/save", trip)[0], 200)
        with connect(self.path) as db:
            self.assertEqual(
                db.execute("SELECT cargo_kg FROM trips WHERE id = 1").fetchone()[0],
                1200,
            )
        status, sheet, _ = self.request("/print?id=1")
        self.assertEqual(status, 200)
        self.assertIn("1 200 кг", sheet)
        self.assertIn("Маршрутный лист № Р-0001", sheet)
        self.assertIn("Не заменяет обязательные транспортные документы", sheet)
        self.assertIn("window.print()", sheet)

    def test_user_content_is_escaped_in_form_and_sheet(self):
        csrf = self.login()
        note = '<script>alert("test")</script>'
        self.assertEqual(
            self.request("/trips/save", example(csrf=csrf, notes=note))[0], 200
        )
        with connect(self.path) as db:
            trip = db.execute(
                "SELECT id, notes FROM trips WHERE notes = ?", (note,)
            ).fetchone()
        self.assertEqual(trip["notes"], note)
        for path in (f"/trips/edit?id={trip['id']}", f"/print?id={trip['id']}"):
            status, body, _ = self.request(path)
            self.assertEqual(status, 200)
            self.assertNotIn(note, body)
            self.assertIn("&lt;script&gt;", body)


if __name__ == "__main__":
    unittest.main()
