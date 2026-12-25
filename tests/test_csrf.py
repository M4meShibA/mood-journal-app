"""CSRF対策のテスト。一時的なDBを使うので、本物の記録には触れない。"""
import os
import re
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_tmp = tempfile.TemporaryDirectory()
# app.py は読み込んだ時点でDBを開くので、必ず import より前に切り替える
os.environ["MOOD_DB_PATH"] = os.path.join(_tmp.name, "test.db")
sys.path.insert(0, str(ROOT))

import app as journal  # noqa: E402


def tearDownModule():
    _tmp.cleanup()


def rows(sql, params=()):
    conn = sqlite3.connect(journal.DB_NAME)
    try:
        result = conn.execute(sql, params).fetchall()
        conn.commit()
        return result
    finally:
        conn.close()


class CsrfTest(unittest.TestCase):
    def setUp(self):
        self.assertTrue(journal.DB_NAME.startswith(_tmp.name), "本物のDBを開こうとしている")
        for table in ("logs", "medications", "users"):
            rows(f"DELETE FROM {table}")
        self.client = journal.app.test_client()

    def token(self, path):
        html = self.client.get(path).get_data(as_text=True)
        found = re.search(r'name="csrf_token" value="([^"]+)"', html)
        self.assertIsNotNone(found, f"{path} にトークンがない")
        return found.group(1)

    def post(self, path, page, **data):
        """page を開いて得たトークンを付けて、path に送信する。"""
        return self.client.post(path, data={**data, "csrf_token": self.token(page)})

    def login(self):
        account = {"username": "tester", "password": "test-password"}
        self.post("/signup", "/signup", **account)
        self.post("/login", "/login", **account)
        with self.client.session_transaction() as session:
            self.assertIn("user_id", session)

    def add_log_and_med(self):
        self.post("/save", "/", date="2026-01-02", condition="3", memo="元のメモ", sleep_hours="7", rating="4")
        self.post("/meds/add", "/meds", name="薬A", dose="5mg", status="服用中")
        return (rows("SELECT id FROM logs")[0][0], rows("SELECT id FROM medications")[0][0])

    def snapshot(self):
        return [rows(f"SELECT * FROM {t} ORDER BY id") for t in ("users", "logs", "medications")]

    def test_every_post_route_rejects_missing_or_wrong_token(self):
        self.login()
        log_id, med_id = self.add_log_and_med()
        before = self.snapshot()
        data = {
            "username": "intruder", "password": "test-password",
            "date": "2026-09-09", "condition": "1", "memo": "書き換え",
            "name": "薬B", "dose": "99mg", "status": "中止",
        }
        ids = {"log_id": log_id, "med_id": med_id}
        # ルートの一覧から作るので、あとで増えたPOSTも自動で対象になる
        routes = [r for r in journal.app.url_map.iter_rules() if "POST" in r.methods]
        self.assertGreaterEqual(len(routes), 9)

        for rule in routes:
            with journal.app.test_request_context():
                path = journal.url_for(rule.endpoint, **{a: ids[a] for a in rule.arguments})
            for label, extra in (("なし", {}), ("でたらめ", {"csrf_token": "wrong"})):
                with self.subTest(path=path, token=label):
                    response = self.client.post(path, data={**data, **extra})
                    self.assertEqual(response.status_code, 400)
                    self.assertIn("送信できませんでした", response.get_data(as_text=True))
                    self.assertEqual(self.snapshot(), before)
        with self.client.session_transaction() as session:
            self.assertEqual(session.get("username"), "tester")

    def test_token_of_another_session_is_rejected(self):
        self.login()
        attacker = journal.app.test_client()
        html = attacker.get("/login").get_data(as_text=True)
        stolen = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)

        response = self.client.post("/save", data={"date": "2026-01-02", "condition": "1", "csrf_token": stolen})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(rows("SELECT * FROM logs"), [])

    def test_all_features_work_with_token(self):
        self.login()
        log_id, med_id = self.add_log_and_med()

        self.post(f"/update/{log_id}", f"/edit/{log_id}", date="2026-01-03", condition="5",
                  memo="直したメモ", sleep_hours="8", rating="5")
        self.assertEqual(rows("SELECT date, condition, memo, sleep_hours, rating FROM logs"),
                         [("2026-01-03", 5, "直したメモ", 8.0, 5)])

        self.post(f"/meds/update/{med_id}", "/meds", dose="2.5mg", status="減薬中", note="")
        self.assertEqual(rows("SELECT dose, status FROM medications"), [("2.5mg", "減薬中")])

        self.post(f"/delete/{log_id}", "/")
        self.post(f"/meds/delete/{med_id}", "/meds")
        self.assertEqual(rows("SELECT * FROM logs"), [])
        self.assertEqual(rows("SELECT * FROM medications"), [])

    def test_logout_only_by_post(self):
        self.login()
        self.assertEqual(self.client.get("/logout").status_code, 405)
        with self.client.session_transaction() as session:
            self.assertIn("user_id", session)

        self.post("/logout", "/")
        with self.client.session_transaction() as session:
            self.assertNotIn("user_id", session)

    def test_every_post_form_has_token(self):
        for path in (ROOT / "templates").glob("*.html"):
            html = path.read_text(encoding="utf-8")
            for form in re.findall(r'<form\b[^>]*method="POST".*?</form>', html, re.S | re.I):
                with self.subTest(template=path.name, form=form.splitlines()[0]):
                    self.assertIn('name="csrf_token" value="{{ csrf_token() }}"', form)


if __name__ == "__main__":
    unittest.main()
