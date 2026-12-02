"""Run from project directory: python -m unittest discover -s tests -v"""
import os
import re
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

def setUpModule():
    global sentiment
    bootstrap_dir = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(bootstrap_dir.cleanup)
    # Importing the Flask app initializes its database and signing key.
    with patch.dict(os.environ, {
        "SENTIMENT_DB_PATH": str(Path(bootstrap_dir.name) / "bootstrap.db"),
        "FLASK_SECRET_KEY": "isolated-test-key",
    }):
        import app as sentiment


class AccountTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.old_db = sentiment.DB
        sentiment.DB = Path(self.tmp.name) / "history.db"
        self.addCleanup(setattr, sentiment, "DB", self.old_db)
        sentiment.init_db()
        sentiment.app.config.update(TESTING=True)
        self.client = sentiment.app.test_client()
        self.mock_model = patch.object(sentiment, "analyze", return_value=("Положительная", 0.9, "Тестовая модель"))
        self.mock_model.start()
        self.addCleanup(self.mock_model.stop)

    @staticmethod
    def token(client, path="/login"):
        content = client.get(path).get_data(as_text=True)
        match = re.search(r'<meta name="csrf-token" content="([^"]+)"', content)
        assert match, "CSRF meta tag not found"
        return match.group(1)

    def register(self, client, username, password="securepassword12"):
        csrf = self.token(client)
        response = client.post("/api/auth/register", json={
            "username": username, "password": password, "confirm": password,
            "first_name": "Анна", "last_name": "Иванова", "birth_year": "1998",
        }, headers={"X-CSRF-Token": csrf})
        self.assertEqual(response.status_code, 201, response.get_json())
        return self.token(client, "/")

    def post_analysis(self, client, csrf, text):
        return client.post("/api/analyze", json={"text": text},
                           headers={"X-CSRF-Token": csrf})

    def test_login_required_for_main_page_and_api(self):
        self.assertEqual(self.client.get("/").status_code, 302)
        self.assertEqual(self.client.get("/api/history").status_code, 401)
        self.assertEqual(self.client.get("/api/status").status_code, 401)

    def test_invalid_csrf_and_oversized_json_receive_api_errors(self):
        self.assertEqual(self.client.get("/login").status_code, 200)
        invalid = self.client.post("/api/auth/login", json={}, headers={"X-CSRF-Token": "é"})
        self.assertEqual(invalid.status_code, 403)
        self.assertIn("error", invalid.get_json())

        csrf = self.register(self.client, "large_request")
        large = self.post_analysis(self.client, csrf, "а" * (64 * 1024))
        self.assertEqual(large.status_code, 413)
        self.assertIn("error", large.get_json())
        self.assertEqual(self.client.get("/api/history").get_json()["total"], 0)

    def test_passive_model_status_does_not_load_model(self):
        self.register(self.client, "model_status")
        with patch.object(sentiment, "_model_checked", False), patch.object(sentiment, "model") as load_model:
            response = self.client.get("/api/status?load=0")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json()["mode"], "pending")
            load_model.assert_not_called()
            self.assertEqual(self.client.get("/api/status").get_json()["mode"], "model")
            load_model.assert_called_once_with()

    def test_fallback_uses_whole_words_and_direct_negation(self):
        cases = {
            "Мне не нравится": "Отрицательная",
            "Ужасный сервис, но спасибо": "Нейтральная",
            "Неприятно": "Нейтральная",
            "Не плохо": "Положительная",
            "Нет, хорошо": "Положительная",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(sentiment.fallback(text)[0], expected)

    def test_registration_hashes_password_and_csrf_is_required(self):
        csrf = self.token(self.client)
        payload = {"username": "test_user", "password": "securepassword12", "confirm": "securepassword12",
                   "first_name": "Динара", "last_name": "Кошкарбаева", "birth_year": "1999"}
        self.assertEqual(self.client.post("/api/auth/register", json=payload).status_code, 403)
        result = self.client.post("/api/auth/register", json=payload, headers={"X-CSRF-Token": csrf})
        self.assertEqual(result.status_code, 201)
        with sentiment.db() as c:
            row = c.execute("SELECT password_hash, first_name, last_name, birth_year FROM users WHERE username=?", ("test_user",)).fetchone()
        self.assertNotIn("securepassword12", row["password_hash"])
        self.assertTrue(row["password_hash"].startswith(("scrypt:", "pbkdf2:")))
        self.assertEqual((row["first_name"], row["last_name"], row["birth_year"]),
                         ("Динара", "Кошкарбаева", 1999))
        duplicate = self.client.post("/api/auth/register", json=payload,
                                     headers={"X-CSRF-Token": self.token(self.client, "/")})
        self.assertEqual(duplicate.status_code, 409)

    def test_histories_isolated_and_survive_logout(self):
        a, b = self.client, sentiment.app.test_client()
        csrf_a = self.register(a, "alice")
        self.assertEqual(self.post_analysis(a, csrf_a, "Запись Алисы").status_code, 200)
        csrf_b = self.register(b, "bob")
        self.assertEqual(self.post_analysis(b, csrf_b, "Запись Боба").status_code, 200)
        h_a = a.get("/api/history").get_json()
        h_b = b.get("/api/history").get_json()
        self.assertEqual([item["text"] for item in h_a["items"]], ["Запись Алисы"])
        self.assertEqual([item["text"] for item in h_b["items"]], ["Запись Боба"])

        self.assertEqual(a.delete("/api/history", headers={"X-CSRF-Token": csrf_a}).status_code, 200)
        self.assertEqual(a.get("/api/history").get_json()["total"], 0)
        self.assertEqual(b.get("/api/history").get_json()["total"], 1)
        self.assertEqual(b.post("/api/auth/logout", headers={"X-CSRF-Token": csrf_b}).status_code, 200)
        self.assertEqual(b.get("/api/history").status_code, 401)

        login_csrf = self.token(b)
        login = b.post("/api/auth/login", json={"username": "BOB", "password": "securepassword12"},
                       headers={"X-CSRF-Token": login_csrf})
        self.assertEqual(login.status_code, 200)
        self.assertEqual(b.get("/api/history").get_json()["total"], 1)

    def test_time_filters_and_pagination(self):
        csrf = self.register(self.client, "reviewer")
        for i in range(25):
            self.assertEqual(self.post_analysis(self.client, csrf, f"Сообщение {i}").status_code, 200)
        with sentiment.db() as c:
            c.execute("UPDATE analyses SET created_ts=? WHERE text=?", (int(time.time()) - 20 * 86400, "Сообщение 0"))
        all_page = self.client.get("/api/history?days=all&page=1").get_json()
        self.assertEqual(all_page["total"], 25)
        self.assertEqual(len(all_page["items"]), 20)
        self.assertEqual(all_page["pages"], 2)
        next_page = self.client.get("/api/history?days=all&page=2").get_json()
        self.assertEqual(len(next_page["items"]), 5)
        last14 = self.client.get("/api/history?days=14").get_json()
        self.assertEqual(last14["total"], 24)
        self.assertEqual(self.client.get("/api/history?days=15").status_code, 400)

    def test_history_search_filters_before_pagination(self):
        csrf = self.register(self.client, "history_search")
        for i in range(21):
            self.assertEqual(self.post_analysis(self.client, csrf, f"Доставка 100%_{i}").status_code, 200)
        self.post_analysis(self.client, csrf, "Доставка 100AB_")
        old = self.post_analysis(self.client, csrf, "Доставка 100%_ вчера").get_json()["id"]
        with sentiment.db() as c:
            c.execute("UPDATE analyses SET created_ts=? WHERE id=?", (int(time.time()) - 864000, old))
        with patch.object(sentiment, "analyze", return_value=("Отрицательная", 0.9, "Тест")):
            self.post_analysis(self.client, csrf, "Доставка 100%_ задержалась")
        other = sentiment.app.test_client()
        other_csrf = self.register(other, "history_other")
        self.post_analysis(other, other_csrf, "Доставка 100%_ чужая запись")

        filters = {"q": "   ДОСТАВКА 100%_  ", "sentiment": "positive", "days": "7"}
        first = self.client.get("/api/history", query_string=filters).get_json()
        self.assertEqual((first["total"], first["pages"], len(first["items"])), (21, 2, 20))
        second = self.client.get("/api/history", query_string={**filters, "page": 2}).get_json()
        self.assertEqual([item["text"] for item in second["items"]], ["Доставка 100%_0"])
        negative = self.client.get("/api/history", query_string={**filters, "sentiment": "negative"}).get_json()
        self.assertEqual([item["text"] for item in negative["items"]], ["Доставка 100%_ задержалась"])
        self.assertEqual(self.client.get("/api/history?sentiment=invalid").status_code, 400)

    def test_legacy_database_migration_preserves_rows(self):
        # Simulate the original table before the account system was added.
        with sentiment.db() as c:
            c.execute("DROP TABLE analyses")
            c.execute("""CREATE TABLE analyses (
                id INTEGER PRIMARY KEY AUTOINCREMENT, sid TEXT NOT NULL, text TEXT NOT NULL,
                sentiment TEXT NOT NULL, confidence REAL NOT NULL, method TEXT NOT NULL, created TEXT NOT NULL)""")
            c.execute("""INSERT INTO analyses(sid, text, sentiment, confidence, method, created)
                         VALUES ('old-session', 'Старая запись', 'Нейтральная', .7, 'Тест', '15.10.2026 14:00')""")
        sentiment.init_db()
        with sentiment.db() as c:
            item = c.execute("SELECT text, user_id, created_ts FROM analyses").fetchone()
        self.assertEqual(item["text"], "Старая запись")
        self.assertIsNone(item["user_id"])
        self.assertIsInstance(item["created_ts"], int)

    def test_registration_validates_names_and_birth_year(self):
        csrf = self.token(self.client)
        payload = {"username": "person", "password": "securepassword12", "confirm": "securepassword12",
                   "first_name": "Тимур", "last_name": "Сергеев", "birth_year": "2000"}
        for changes in ({"first_name": ""}, {"last_name": "123"}, {"birth_year": "1700"},
                        {"birth_year": "2070"}, {"birth_year": "2000.5"}, {"first_name": "<img>"}):
            invalid = {**payload, **changes}
            response = self.client.post("/api/auth/register", json=invalid,
                                        headers={"X-CSRF-Token": csrf})
            self.assertEqual(response.status_code, 400, invalid)
        self.assertEqual(self.client.post("/api/auth/register", json=payload,
                                         headers={"X-CSRF-Token": csrf}).status_code, 201)

    def test_profile_edit_and_user_isolation(self):
        a, b = self.client, sentiment.app.test_client()
        csrf_a = self.register(a, "alice")
        self.register(b, "bob")
        response = a.patch("/api/profile", json={"first_name": "Ольга", "last_name": "Петрова",
                                                "birth_year": 2001}, headers={"X-CSRF-Token": csrf_a})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(a.get("/api/profile").get_json()["first_name"], "Ольга")
        self.assertEqual(b.get("/api/profile").get_json()["first_name"], "Анна")
        self.assertIn("Ольга Петрова", a.get("/").get_data(as_text=True))
        self.assertEqual(a.patch("/api/profile", json={"first_name": "Тест", "last_name": "Тест",
                                                          "birth_year": 2000}).status_code, 403)

    def test_legacy_accounts_keep_passwords_and_can_complete_profile(self):
        # Existing v2 database has users without the three new columns.
        with sentiment.db() as c:
            c.execute("DROP TABLE users")
            c.execute("""CREATE TABLE users (
                id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT NOT NULL, created_at TEXT NOT NULL)""")
            from werkzeug.security import generate_password_hash
            c.execute("INSERT INTO users(username, password_hash, created_at) VALUES(?,?,?)",
                      ("older", generate_password_hash("securepassword12"), "2026-11-19"))
        sentiment.init_db()
        csrf = self.token(self.client)
        response = self.client.post("/api/auth/login", json={"username": "older", "password": "securepassword12"},
                                    headers={"X-CSRF-Token": csrf})
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(self.client.get("/api/profile").get_json()["birth_year"])
        new_csrf = self.token(self.client, "/")
        updated = self.client.patch("/api/profile", json={"first_name": "Илья", "last_name": "Смирнов",
                                                          "birth_year": 1980}, headers={"X-CSRF-Token": new_csrf})
        self.assertEqual(updated.status_code, 200)
        self.assertIn("Илья Смирнов", self.client.get("/").get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
