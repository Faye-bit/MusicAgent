"""使用独立的假钥匙串，检查首次保存、配置迁移和系统拒绝写入的分支。"""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from app import Desktop


class SettingsTest(unittest.TestCase):
    def test_key_lifecycle(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            vault = Mock()
            vault.get_password.return_value = None
            desktop = Desktop(folder, vault=vault, config={})
            self.assertFalse(desktop.info()["configured"])
            self.assertIn(
                "error", desktop.save_model("https://api.deepseek.com", "deepseek-flash", " ")
            )
            self.assertIn(
                "error",
                desktop.save_model("https://api.deepseek.com", "deepseek-flash", "abc\ndef"),
            )
            vault.set_password.assert_not_called()
            self.assertTrue(
                desktop.save_model("https://api.deepseek.com", "deepseek-flash", "test-only-key")[
                    "persisted"
                ]
            )
            self.assertEqual(desktop._planner.key, "test-only-key")
            self.assertNotIn("test-only-key", json.dumps(desktop.info()))
            self.assertNotIn(b"test-only-key", desktop._db.path.read_bytes())

            # 模拟重启，旧的 .env 仍在时应优先使用用户刚保存的新值。
            vault.get_password.return_value = vault.set_password.call_args.args[-1]
            old = {"DEEPSEEK_API_KEY": "old-config"}
            reopened = Desktop(folder, vault=vault, config=old)
            self.assertEqual(reopened._planner.key, "test-only-key")
            self.assertEqual(reopened.info()["keySource"], "macOS 钥匙串")

            vault.set_password.side_effect = RuntimeError("locked")
            self.assertFalse(
                reopened.save_model("https://api.deepseek.com", "deepseek-flash", "temporary-only")[
                    "persisted"
                ]
            )
            self.assertEqual(reopened.info()["keySource"], "仅本次运行")
            self.assertEqual(reopened._planner.key, "temporary-only")
            self.assertNotIn(b"temporary-only", desktop._db.path.read_bytes())

    def test_change_provider(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            vault = Mock()
            vault.get_password.return_value = None
            old = {"DEEPSEEK_API_KEY": "original"}
            app = Desktop(folder, vault=vault, config=old)
            base = "https://example.invalid/v1"
            for url in [
                "http://example.invalid",
                "https://user:pw@example.invalid",
                base + "?key=1",
                "invalid",
            ]:
                self.assertIn("error", app.save_model(url, "example", "new-key"))
            self.assertIn("error", app.save_model(base, "example", ""))
            self.assertEqual(app._planner.key, "original")
            self.assertTrue(
                app.save_model(base + "/chat/completions/", "example", "new-key")["persisted"]
            )
            self.assertTrue(app.save_model(base, "example-2", "")["persisted"])
            vault.set_password.assert_called_once_with("MusicAgent LLM", base, "new-key")
            self.assertEqual(
                json.loads((folder / "model.json").read_text()),
                {"base": base, "model": "example-2"},
            )
            # 钥匙串为空时，不能使用原先 .env 中另一家服务的密钥。
            reopened = Desktop(folder, vault=vault, config=old)
            self.assertFalse(reopened.info()["configured"])
            vault.get_password.return_value = "new-key"
            reopened = Desktop(folder, vault=vault, config=old)
            with patch("core.agent.httpx.post") as post:
                post.return_value.json.return_value = {
                    "choices": [{"message": {"content": '{"reply":"ok"}'}}]
                }
                self.assertEqual(reopened._planner({}).reply, "ok")
                self.assertEqual(post.call_args.args[0], base + "/chat/completions")
                args = post.call_args.kwargs
                self.assertEqual(args["headers"]["Authorization"], "Bearer new-key")
                self.assertEqual(args["json"]["model"], "example-2")
                self.assertNotIn("thinking", args["json"])

    def test_import_previous_key(self):
        with TemporaryDirectory() as tmp:
            vault = Mock()
            vault.get_password.return_value = None
            desktop = Desktop(Path(tmp), vault=vault, config={"DEEPSEEK_API_KEY": "legacy-key"})
            self.assertEqual(desktop.info()["keySource"], "环境配置")
            self.assertTrue(
                desktop.save_model("https://api.deepseek.com", "deepseek-flash", "")["persisted"]
            )
            self.assertEqual(vault.set_password.call_args.args[-1], "legacy-key")


if __name__ == "__main__":
    unittest.main()
