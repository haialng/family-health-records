"""Exercise the admin workflow without changing family accounts or devices."""
from contextlib import closing
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
import unittest

from werkzeug.security import check_password_hash, generate_password_hash

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import create_app, open_db
import remote_access as remote


ORIGIN = "https://localhost"
PANEL = "/family/admin"
PASSWORD = "Example-only-passphrase"


class FamilyAdminTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.app = create_app(directory.name, secure=True, family_remote=True, run_background=False)
        self.db = self.app.config["DB_PATH"]
        password_hash = generate_password_hash(PASSWORD)
        with closing(open_db(self.db)) as db, db:
            db.executemany("INSERT INTO members(id, name) VALUES (?,?)", [(1, "测试管理员"), (2, "测试家人"), (3, "待开通家人")])
            db.executemany("INSERT INTO accounts(id, member_id, username, password_hash, admin) VALUES (?,?,?,?,?)", [
                (1, 1, "example-admin", password_hash, 1), (2, 2, "example-family", password_hash, 0)
            ])
            self.admin_code = remote.new_invite(db, "管理员浏览器")
            self.family_code = remote.new_invite(db, "家人浏览器")
        self.admin = self.app.test_client()
        self.assertEqual(self.pair(self.admin, self.admin_code).status_code, 303)
        self.assertEqual(self.login(self.admin, "example-admin").status_code, 302)

    def get(self, client, path):
        return client.get(path, base_url=ORIGIN)

    def post(self, client, path, **data):
        with client.session_transaction(base_url=ORIGIN) as session:
            data["csrf"] = session["csrf"]
        return client.post(path, base_url=ORIGIN, data=data)

    def pair(self, client, code):
        self.get(client, "/remote-access")
        return self.post(client, "/remote-access", code=code)

    def login(self, client, name, password=PASSWORD):
        self.get(client, "/login")
        return self.post(client, "/login", username=name, password=password)

    def invite(self, label="新手机"):
        result = self.post(self.admin, PANEL, action="invite", label=label)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.headers["Cache-Control"], "no-store")
        result_html = result.get_data(as_text=True)
        return re.search(r'id="device-invite-code" value="([0-9A-F-]+)"', result_html).group(1)

    def device_id(self, label):
        with closing(open_db(self.db)) as db:
            return db.execute("SELECT id FROM remote_devices WHERE label=?", (label,)).fetchone()["id"]

    def test_requires_pairing_login_admin_and_csrf(self):
        browser = self.app.test_client()
        self.assertEqual(self.get(browser, PANEL).location, "/remote-access")
        self.assertEqual(self.pair(browser, self.family_code).location, "/login")
        self.assertEqual(self.get(browser, PANEL).location, "/login")
        self.assertEqual(self.login(browser, "example-family").status_code, 302)
        self.assertEqual(self.get(browser, PANEL).status_code, 403)
        self.assertEqual(self.post(browser, PANEL, action="invite", label="禁止创建").status_code, 403)
        self.assertFalse("/family/admin" in self.get(browser, "/family").get_data(as_text=True))
        self.assertIn('/family/admin', self.get(self.admin, "/family").get_data(as_text=True))
        invalid = self.admin.post(PANEL, base_url=ORIGIN, data={"action": "invite", "label": "无验证"})
        self.assertEqual(invalid.status_code, 400)

    def test_invite_can_be_used_once_and_revoked(self):
        code = self.invite()
        self.assertNotIn(code, self.get(self.admin, PANEL).get_data(as_text=True))
        with closing(open_db(self.db)) as db:
            row = db.execute("SELECT invite_hash FROM remote_devices WHERE label='新手机'").fetchone()
            self.assertEqual(row["invite_hash"], remote.digest(code.replace("-", "")))
        phone = self.app.test_client()
        self.assertEqual(self.pair(phone, code).location, "/login")
        self.assertEqual(self.pair(self.app.test_client(), code).status_code, 403)
        self.login(phone, "example-family")
        self.assertEqual(self.get(phone, "/archive").status_code, 200)
        self.assertEqual(self.post(self.admin, PANEL, action="revoke", device_id=self.device_id("新手机")).status_code, 303)
        self.assertEqual(self.get(phone, "/archive").location, "/remote-access")

    def test_pending_invite_can_be_cancelled_and_current_device_stays(self):
        code = self.invite("待配对设备")
        self.assertEqual(self.post(self.admin, PANEL, action="revoke", device_id=self.device_id("待配对设备")).status_code, 303)
        self.assertEqual(self.pair(self.app.test_client(), code).status_code, 403)
        self.assertEqual(self.post(self.admin, PANEL, action="revoke", device_id=self.device_id("管理员浏览器")).status_code, 400)
        self.assertEqual(self.get(self.admin, PANEL).status_code, 200)

    def test_account_create_then_rename_and_reset(self):
        result = self.post(self.admin, PANEL, action="account", member=3, username="example-new", password=PASSWORD)
        self.assertEqual(result.status_code, 303)
        with closing(open_db(self.db)) as db:
            account = db.execute("SELECT password_hash,admin FROM accounts WHERE member_id=3").fetchone()
            self.assertTrue(check_password_hash(account["password_hash"], PASSWORD))
            self.assertEqual(account["admin"], 0)
        family = self.app.test_client()
        self.pair(family, self.family_code)
        self.assertEqual(self.login(family, "example-new").status_code, 302)
        self.assertEqual(self.post(self.admin, PANEL, action="reset", member=3, username="example-renamed").status_code, 303)
        self.assertEqual(self.get(family, "/archive").location, "/login")
        self.assertEqual(self.login(family, "example-new").status_code, 200)
        self.assertEqual(self.login(family, "example-renamed").status_code, 302)
        self.assertEqual(self.post(self.admin, PANEL, action="reset", member=3, password="Example-new-secret").status_code, 303)
        self.assertEqual(self.get(family, "/archive").location, "/login")
        self.assertEqual(self.login(family, "example-renamed").status_code, 200)
        self.assertEqual(self.login(family, "example-renamed", "Example-new-secret").status_code, 302)

    def test_invalid_input_and_current_account_password_change(self):
        self.assertEqual(self.post(self.admin, PANEL, action="reset", member=2).status_code, 400)
        self.assertEqual(self.post(self.admin, PANEL, action="account", member=3, username="x", password="short").status_code, 400)
        self.assertEqual(self.post(self.admin, PANEL, action="account", member=3, username="example-family", password=PASSWORD).status_code, 409)
        changed = self.post(self.admin, PANEL, action="reset", member=1, password="Example-admin-new-password")
        self.assertEqual(changed.location, "/login")
        self.assertEqual(self.get(self.admin, PANEL).location, "/login")
        self.assertEqual(self.login(self.admin, "example-admin", "Example-admin-new-password").status_code, 302)

    def test_rename_display_name_preserves_account_and_session(self):
        panel = self.get(self.admin, PANEL).get_data(as_text=True)
        self.assertIn('修改姓名或称呼', panel)
        self.assertEqual(self.post(self.admin, PANEL, action="rename_member", member=1, name="测试家人").status_code, 409)
        self.assertEqual(self.post(self.admin, PANEL, action="rename_member", member=1, name=" ").status_code, 400)
        self.assertEqual(self.post(self.admin, PANEL, action="rename_member", member=1, name="新显示姓名").status_code, 303)
        refreshed = self.get(self.admin, PANEL)
        self.assertEqual(refreshed.status_code, 200)
        self.assertIn("新显示姓名", refreshed.get_data(as_text=True))
        with closing(open_db(self.db)) as db:
            row = db.execute("SELECT username, password_hash, auth_version FROM accounts WHERE member_id=1").fetchone()
            self.assertEqual(row["username"], "example-admin")
            self.assertEqual(row["auth_version"], 0)
            self.assertTrue(check_password_hash(row["password_hash"], PASSWORD))
        family = self.app.test_client()
        self.pair(family, self.family_code)
        self.login(family, "example-family")
        denied = self.post(family, PANEL, action="rename_member", member=2, name="非管理员修改")
        self.assertEqual(denied.status_code, 403)


if __name__ == "__main__":
    unittest.main(verbosity=2)
