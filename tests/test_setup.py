"""Isolated first-run and settings security checks; all identities are fictional."""
import json
import re
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ai_providers
import app as health_app


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="family-setup-test-")
        self.app = health_app.create_app(Path(self.temporary.name), run_background=False)
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()

    def tearDown(self):
        self.temporary.cleanup()

    def csrf(self, client=None):
        with (client or self.client).session_transaction() as state:
            return state.get("csrf", "")

    def post(self, url, fields=None, client=None):
        c = client or self.client
        return c.post(url, data={"csrf": self.csrf(c), **(fields or {})})

    def create_admin(self):
        self.client.get("/setup")
        result = self.post("/setup", {"name": "管理员甲", "username": "admin-sample", "password": "fictional-password-long"})
        self.assertEqual(result.status_code, 303)
        self.assertTrue(result.location.endswith("/setup/family"))

    def complete_setup(self):
        self.create_admin()
        self.post("/setup/family", {"action": "next"})
        self.post("/setup/ai", {"provider": "off", "action": "save"})
        self.post("/setup/storage")

    def test_first_run_routes_and_complete_wizard(self):
        first = self.client.get("/")
        self.assertTrue(first.location.endswith("/setup"))
        self.create_admin()
        self.assertTrue(self.client.get("/").location.endswith("/setup/family"))
        self.assertTrue(self.client.get("/setup/storage").location.endswith("/setup/family"))
        self.post("/setup/family", {"action": "add", "name": "家人乙"})
        self.post("/setup/family", {"action": "next"})
        ai_page = self.client.get("/setup/ai").get_data(as_text=True)
        self.assertIn("只有 Ollama、LM Studio 是完全在本机运行的", ai_page)
        self.post("/setup/ai", {"provider": "off", "action": "save"})
        storage = self.client.get("/setup/storage").get_data(as_text=True)
        self.assertIn(self.temporary.name, storage)
        self.assertIn("数据库本身永远不放进云盘", storage)
        self.post("/setup/storage")
        with health_app.open_db(self.app.config["DB_PATH"]) as db:
            self.assertEqual(db.execute("SELECT value FROM settings WHERE key='setup_step'").fetchone()[0], "done")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM members").fetchone()[0], 2)
            self.assertEqual(health_app.load_ai_config(db)["provider"], "off")

    def test_setup_rejects_remote_forwarding_rebinding_origin_and_missing_csrf(self):
        self.assertEqual(self.client.get("/setup", environ_overrides={"REMOTE_ADDR": "192.0.2.12"}, headers={"X-Forwarded-For": "127.0.0.1"}).status_code, 403)
        self.assertEqual(self.client.get("/setup", headers={"Host": "hostile.example"}).status_code, 403)
        self.client.get("/setup")
        fields = {"csrf": self.csrf(), "name": "管理员甲", "username": "admin-sample", "password": "fictional-password-long"}
        self.assertEqual(self.client.post("/setup", data=fields, headers={"Origin": "https://hostile.example"}).status_code, 403)
        self.assertEqual(self.client.post("/setup", data={}).status_code, 400)
        with health_app.open_db(self.app.config["DB_PATH"]) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM accounts").fetchone()[0], 0)

    def test_browser_form_origin_and_referrer_policy(self):
        # Match a real loopback browser form POST, including its nondefault port.
        base = "http://127.0.0.1:59467"
        initial = self.client.get("/setup", base_url=base)
        self.assertEqual(initial.headers["Referrer-Policy"], "same-origin")
        token = re.search(r'name="csrf" value="([^"]+)"', initial.get_data(as_text=True)).group(1)
        fields = {"csrf": token, "name": "管理员甲", "username": "admin-sample",
                  "password": "fictional-password-long"}
        headers = {"Origin": "null", "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "navigate"}
        rejected = self.client.post("/setup", base_url=base, data=fields, headers=headers)
        self.assertEqual(rejected.status_code, 403)
        headers["Origin"] = "https://hostile.example"
        self.assertEqual(self.client.post("/setup", base_url=base, data=fields, headers=headers).status_code, 403)
        headers["Origin"] = base
        accepted = self.client.post("/setup", base_url=base, data=fields, headers=headers)
        self.assertEqual(accepted.status_code, 303)
        self.assertTrue(accepted.location.endswith("/setup/family"))
        self.assertEqual(accepted.headers["Referrer-Policy"], "same-origin")

    def test_cloud_consent_required_and_connection_uses_submitted_config(self):
        self.complete_setup()
        with patch.object(ai_providers, "test_connection", return_value={"ok": True, "message": "虚构连接通过", "provider": "codex"}) as test:
            result = self.post("/settings", {"provider": "codex", "action": "test"})
            self.assertIn("请先勾选同意", result.get_data(as_text=True))
            test.assert_not_called()
            self.post("/settings", {"provider": "codex", "consent": "1", "action": "test"})
            self.assertEqual(test.call_args.args[0]["provider"], "codex")
        self.post("/settings", {"provider": "codex", "consent": "1", "action": "save"})
        with health_app.open_db(self.app.config["DB_PATH"]) as db:
            self.assertEqual(health_app.load_ai_config(db)["provider"], "codex")

    def test_secrets_only_pass_to_keychain_and_scope_follows_endpoint(self):
        self.complete_setup()
        secret = "fictional-unit-secret"
        with patch.object(ai_providers, "save_key", return_value=True) as save, patch.object(ai_providers, "has_key", return_value=True):
            result = self.post("/settings", {"provider": "deepseek", "consent": "1", "action": "save", "api_key": secret})
            self.assertNotIn(secret, result.get_data(as_text=True))
            self.assertEqual(save.call_args.args[1], secret)
            first_account = save.call_args.args[0]
            self.post("/settings", {"provider": "kimi", "consent": "1", "action": "save", "api_key": secret})
            self.assertNotEqual(first_account, save.call_args.args[0])
        with health_app.open_db(self.app.config["DB_PATH"]) as db:
            raw = json.dumps([tuple(row) for row in db.execute("SELECT * FROM settings")])
            self.assertNotIn(secret, raw)
            self.assertNotIn("api_key", raw)

    def test_settings_admin_and_csrf_required(self):
        self.complete_setup()
        self.assertEqual(self.client.post("/settings", data={"provider": "off"}).status_code, 400)
        with health_app.open_db(self.app.config["DB_PATH"]) as db:
            db.execute("UPDATE accounts SET admin=0")
        self.assertEqual(self.client.get("/settings").status_code, 403)

    def test_remote_configuration_is_inert_and_defaults_off(self):
        self.complete_setup()
        with patch("subprocess.run") as command:
            self.post("/settings", {"action": "remote", "public_url": "https://family.example", "tunnel_name": "example-tunnel",
                                    "backend_label": "org.example.backend", "tunnel_label": "org.example.tunnel", "maintenance_label": "org.example.maintenance"})
            command.assert_not_called()
        with health_app.open_db(self.app.config["DB_PATH"]) as db:
            remote = json.loads(db.execute("SELECT value FROM settings WHERE key='remote_config'").fetchone()[0])
            self.assertFalse(remote["enabled"])
            self.assertEqual(remote["local_url"], "http://127.0.0.1:8787/remote-access")

    def test_off_blocks_stale_ai_requests_and_enqueue(self):
        self.complete_setup()
        result = self.post("/document/1/retry-ai", {"version": "unused"})
        self.assertEqual(result.status_code, 400)
        result = self.post("/document/1/confirmed-ai", {"version": "unused"})
        self.assertEqual(result.status_code, 400)
        with health_app.open_db(self.app.config["DB_PATH"]) as db:
            self.assertIsNone(health_app.enqueue_ai(db, 1, "unused"))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM background_jobs").fetchone()[0], 0)

    def test_background_loads_its_database_config(self):
        self.complete_setup()
        self.post("/settings", {"provider": "codex", "consent": "1", "action": "save"})
        captured = []
        with patch.object(health_app.jobs, "start", side_effect=lambda path, handler: captured.append(handler)), patch.object(health_app.sync_runtime, "start"):
            health_app.create_app(Path(self.temporary.name), run_background=True)
        seen = []
        with patch.object(health_app, "process_upload_job", side_effect=lambda *args: seen.append(ai_providers._CONFIG.get()["provider"])):
            with ai_providers.using({"provider": "off"}):
                captured[0]({"kind": "upload"})
                self.assertEqual(ai_providers._CONFIG.get()["provider"], "off")
        self.assertEqual(seen, ["codex"])

    def test_ocr_finishes_after_consent_revoked_without_cloud_grouping(self):
        self.complete_setup()
        self.post("/settings", {"provider": "codex", "consent": "1", "action": "save"})
        path = self.app.config["DB_PATH"]
        with health_app.open_db(path) as db:
            payload = {"member_id": 1, "uploader": 1, "use_ai": True, "policy_hint": True}
            job_id, _ = health_app.jobs.enqueue(db, "upload", "fictional-ocr-revoke", payload)
            db.execute("INSERT INTO upload_items(job_id,position,filename,original) VALUES (?,0,?,?)",
                       (job_id, "sample.jpg", b"fictional-image-bytes"))

        def finish_ocr(raw, filename, corners):
            with health_app.open_db(path) as db:
                db.execute("UPDATE settings SET value=? WHERE key='ai_config'", (json.dumps({"provider": "off"}),))
            return {"filename": filename, "ext": "jpg", "sha": "sample-digest", "original": raw,
                    "preview": b"fictional-preview", "text": "虚构保险合同\n保险公司:虚构示例保险公司", "recognized": True}

        seen = []
        original_organize = health_app.batch_grouping.organize
        def organize(photos, **kwargs):
            seen.append((kwargs["use_ai"], ai_providers._CONFIG.get()["provider"]))
            return original_organize(photos, **kwargs)

        with patch.object(health_app, "process_photo", side_effect=finish_ocr), patch.object(health_app.batch_grouping, "organize", side_effect=organize), patch.object(ai_providers, "structured") as provider:
            self.assertTrue(health_app.jobs.run_once(path, lambda job: health_app.process_upload_job(path, job)))
            provider.assert_not_called()
        self.assertEqual(seen, [(False, "off")])
        with health_app.open_db(path) as db:
            self.assertEqual(db.execute("SELECT state FROM background_jobs WHERE id=?", (job_id,)).fetchone()[0], "done")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM documents").fetchone()[0], 1)

    def test_blocked_client_option_reports_reason_without_claiming_uninstalled(self):
        self.complete_setup()
        detected = [{"id": "off", "label": "关闭", "available": True, "reason": ""},
                    {"id": "antigravity", "label": "Antigravity CLI", "available": False,
                     "reason": "检测到全局扩展，已禁用", "state": "disabled", "status": "被隔离策略禁用"}]
        with patch.object(ai_providers, "detect", return_value=detected):
            page = self.client.get("/settings").get_data(as_text=True)
        self.assertIn("被隔离策略禁用", page)
        self.assertIn("检测到全局扩展，已禁用", page)
        self.assertNotIn("未安装", page)

    def test_installed_blocked_client_can_test_but_cannot_be_saved(self):
        self.complete_setup()
        reason = "检测到全局扩展，已阻止运行"
        detected = [{"id": "off", "label": "关闭", "available": True, "reason": "", "path": ""},
                    {"id": "antigravity", "label": "Antigravity CLI", "available": False,
                     "reason": reason, "path": "/fictional/bin/agy"},
                    {"id": "codebuddy", "label": "CodeBuddy CLI", "available": False, "reason": "", "path": ""}]
        with patch.object(ai_providers, "detect", return_value=detected), patch.object(ai_providers, "test_connection", return_value={"ok": False, "provider": "antigravity", "message": reason}) as test:
            page = self.client.get("/settings").get_data(as_text=True)
            option = re.search(r'<option value="antigravity"[^>]*>', page).group(0)
            self.assertNotIn("disabled", option)
            absent = re.search(r'<option value="codebuddy"[^>]*>', page).group(0)
            self.assertIn("disabled", absent)
            fields = {"provider": "antigravity", "consent": "1", "action": "test"}
            response = self.post("/settings", fields)
            self.assertIn(reason, response.get_data(as_text=True))
            test.assert_called_once()
            fields["action"] = "save"
            response = self.post("/settings", fields)
            self.assertIn(reason, response.get_data(as_text=True))
            test.assert_called_once()
        with health_app.open_db(self.app.config["DB_PATH"]) as db:
            self.assertEqual(health_app.load_ai_config(db)["provider"], "off")


if __name__ == "__main__":
    unittest.main(verbosity=2)
