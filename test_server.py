import os
import sqlite3
import tempfile
import unittest

os.environ.setdefault("DB_PATH", os.path.join(tempfile.mkdtemp(), "test.db"))

import server


class PinRateLimitTest(unittest.TestCase):
    def setUp(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        os.unlink(path)
        os.environ["DB_PATH"] = path
        server._DB_READY.clear()
        server.ensure_db()
        self.client = server.app.test_client()

    def login_and_change_pin(self):
        self.assertEqual(self.client.post("/api/login", json={"pin": "0000"}).status_code, 200)
        resp = self.client.post(
            "/api/pin/change", json={"current_pin": "0000", "new_pin": "1234"}
        )
        self.assertEqual(resp.status_code, 200)

    def test_change_pin_failures_are_rate_limited_by_scope(self):
        self.login_and_change_pin()
        for _ in range(server.LOGIN_MAX_FAILS):
            resp = self.client.post(
                "/api/pin/change", json={"current_pin": "9999", "new_pin": "5678"}
            )
            self.assertEqual(resp.status_code, 401)
        resp = self.client.post(
            "/api/pin/change", json={"current_pin": "1234", "new_pin": "5678"}
        )
        self.assertEqual(resp.status_code, 429)
        # 로그인 scope는 별도라 막히지 않는다.
        self.client.post("/api/logout")
        self.assertEqual(self.client.post("/api/login", json={"pin": "1234"}).status_code, 200)

    def test_delete_profile_failures_are_rate_limited(self):
        self.login_and_change_pin()
        profile = self.client.post("/api/profiles", json={"name": "아이"}).get_json()["profile"]
        for _ in range(server.LOGIN_MAX_FAILS):
            resp = self.client.delete(f"/api/profiles/{profile['id']}", json={"pin": "9999"})
            self.assertEqual(resp.status_code, 401)
        resp = self.client.delete(f"/api/profiles/{profile['id']}", json={"pin": "1234"})
        self.assertEqual(resp.status_code, 429)

    def test_existing_login_failures_table_gets_scope_column(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        conn = sqlite3.connect(path)
        conn.execute(
            "CREATE TABLE login_failures (id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "ip TEXT NOT NULL, failed_at REAL NOT NULL)"
        )
        conn.execute("INSERT INTO login_failures(ip, failed_at) VALUES('1.2.3.4', 0)")
        conn.commit()
        conn.close()
        os.environ["DB_PATH"] = path
        server._DB_READY.clear()
        server.init_db()
        conn = sqlite3.connect(path)
        self.assertEqual(
            conn.execute("SELECT scope FROM login_failures").fetchone()[0], "login"
        )
        conn.close()


if __name__ == "__main__":
    unittest.main()
