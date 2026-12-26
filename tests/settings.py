"""使用独立的假钥匙串，检查首次保存、配置迁移和系统拒绝写入的分支。"""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from app import Desktop


class SettingsTest(unittest.TestCase):
    def test_key_lifecycle(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            vault = Mock()
            vault.get_password.return_value = None
            desktop = Desktop(folder, vault=vault, config={})
            self.assertFalse(desktop.info()["configured"])
            self.assertIn("error", desktop.save_api_key(" "))
            self.assertIn("error", desktop.save_api_key("abc\ndef"))
            vault.set_password.assert_not_called()
            self.assertTrue(desktop.save_api_key("test-only-key")["persisted"])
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
            self.assertFalse(reopened.save_api_key("temporary-only")["persisted"])
            self.assertEqual(reopened.info()["keySource"], "仅本次运行")
            self.assertEqual(reopened._planner.key, "temporary-only")
            self.assertNotIn(b"temporary-only", desktop._db.path.read_bytes())

    def test_import_previous_key(self):
        with TemporaryDirectory() as tmp:
            vault = Mock()
            vault.get_password.return_value = None
            desktop = Desktop(Path(tmp), vault=vault, config={"DEEPSEEK_API_KEY": "legacy-key"})
            self.assertEqual(desktop.info()["keySource"], "环境配置")
            self.assertTrue(desktop.save_api_key("")["persisted"])
            self.assertEqual(vault.set_password.call_args.args[-1], "legacy-key")


if __name__ == "__main__":
    unittest.main()
