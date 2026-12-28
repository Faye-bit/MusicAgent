"""在临时工作区验证真实注册、授权、结果交接与重启保护，不访问外部服务。"""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, patch

import httpx

from core.agent import process
from core.approval import Approval
from core.contracts import Artifact, Plan, Record, ToolCall, ToolResult, ToolSpec
from core.plugins import Registry
from core.preferences import Preferences
from core.store import Store, Task


class PluginTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.db = Store(self.folder)
        self.secrets = {}
        self.vault = Mock()
        self.vault.set_password.side_effect = lambda service, user, value: self.secrets.update(
            {(service, user): value}
        )
        self.vault.get_password.side_effect = lambda service, user: self.secrets.get(
            (service, user)
        )
        self.settings = Preferences(self.folder / "settings", self.vault)
        self.reg = Registry({"remote_demo": True}, preferences=self.settings)
        self.meta = self.reg.manifests["remote_demo"]
        self.settings.save(self.meta, {"token": "demo", "mode": "详细"})
        self.call = ToolCall(tool="remote_demo.analyze", params={"text": "四个汉字"})

    def task(self, approve, post):
        task = Task(prompt="演示")
        auth = Mock()
        auth.ask.return_value = approve
        with patch("httpx.post", post):
            process(
                self.reg,
                lambda ctx: Plan(steps=[self.call]),
                self.folder,
                [task],
                task,
                lambda: self.db.save("sample", task),
                Event(),
                auth,
                dispatch=lambda current: self.db.dispatch("sample", current),
            )
        auth.ask.assert_called_once()
        self.assertNotIn("Bearer", str(auth.ask.call_args))
        return task

    def test_one_decision(self):
        # 迟到的旧确认以及连续点击都不能批准另一次请求。
        auth = Approval()
        auth.current = {"id": "new"}
        auth.decide("old", True)
        self.assertIsNone(auth.answer)
        auth.decide("new", False)
        auth.decide("new", True)
        self.assertFalse(auth.answer)

    def test_secret_echo(self):
        responder = Mock()
        responder.return_value.json.return_value = {"summary": "demo", "details": {}}
        task = self.task(True, responder)
        self.assertEqual(task.status, "结果待核实")
        self.assertFalse(task.files)
        responder.assert_called_once()

    def test_missing_config_stops_before_approval(self):
        self.secrets.clear()
        task = Task(prompt="演示")
        planner = Mock(return_value=Plan(steps=[self.call]))
        auth = Mock()
        process(self.reg, planner, self.folder, [task], task, lambda: None, Event(), auth)
        planner.assert_called_once()
        auth.ask.assert_not_called()
        self.assertIn("插件管理", task.reply)

    def test_secret_scope(self):
        self.assertNotIn("token", self.settings.page(self.meta))
        self.assertNotIn("demo", (self.folder / "settings/remote_demo.json").read_text())
        with self.assertRaises(ValueError):
            self.settings.save(self.meta, {"endpoint": "https://example.invalid"})
        self.assertEqual(self.settings.snapshot(self.meta)["token"], "demo")
        self.vault.set_password.side_effect = RuntimeError
        self.assertTrue(self.settings.save(self.meta, {"token": "in-memory"}))
        self.assertEqual(self.settings.snapshot(self.meta)["token"], "in-memory")

    def test_decline_and_uncertain(self):
        post = Mock(side_effect=httpx.ReadTimeout("timeout"))
        task = self.task(False, post)
        self.assertEqual(task.status, "已取消")
        post.assert_not_called()
        task = self.task(True, post)
        self.assertEqual(task.status, "结果待核实")
        post.assert_called_once()
        self.assertEqual(Store(self.folder).history("sample")[-1].status, "结果待核实")
        # 模拟应用在付费服务尚未回复时退出。
        task.status = "执行中"
        task.logs[-1]["state"] = "付费提交中"
        self.db.save("sample", task)
        self.assertEqual(Store(self.folder).history("sample")[-1].status, "结果待核实")
        post.assert_called_once()

    def test_remote_result(self):
        def submit(url, **kwargs):
            self.assertEqual(kwargs["headers"]["Authorization"], "Bearer demo")
            self.assertEqual(kwargs["json"], {"text": "四个汉字", "mode": "详细"})
            self.assertEqual(self.db.history("sample")[-1].logs[-1]["state"], "付费提交中")
            return httpx.Response(
                200,
                request=httpx.Request("POST", url),
                headers={"X-Request-ID": "test-42"},
                json={"summary": "四个字", "details": {"length": 4}},
            )

        task = self.task(True, submit)
        self.assertEqual(task.status, "完成")
        self.assertEqual(self.db.history("sample")[-1].logs[-1]["request_id"], "test-42")
        self.assertNotIn("test-42", str(task.summary()))
        self.assertEqual([a.type for a in task.files], ["text", "analysis"])
        self.assertEqual(set(task.logs[-1]["outputs"]), {"details", "summary"})

    def test_unknown_receipt(self):
        post = Mock(
            return_value=httpx.Response(502, headers={"X-Request-ID": "id-123"}, text="bad")
        )
        task = self.task(True, post)
        self.assertEqual(task.status, "结果待核实")
        self.assertEqual(self.db.history("sample")[-1].logs[-1]["request_id"], "id-123")
        post.assert_called_once()

    def test_named_input(self):
        # 模拟第二个工具消费第一步的文本和分析输出，不依赖音频文件。
        def run(tool, inputs, params, folder, stop, settings):
            self.assertEqual(inputs[0].content, "四个字")
            self.assertEqual(inputs[1].content["length"], 4)
            return ToolResult(
                outputs={"text": Artifact(type="text", name="确认", format="txt", content="通过")},
                message="通过",
            )

        spec = ToolSpec(
            name="tempo.echo",
            title="确认",
            description="测试",
            params=Record,
            accepts=["text", "analysis"],
            minimum=2,
            maximum=2,
            output="text",
        )
        self.reg.tools[spec.name] = (spec, run, "test")
        auth = Mock()
        auth.ask.return_value = True
        task = Task(prompt="演示")
        second = ToolCall(tool=spec.name, inputs=["step_1.summary", "step_1.details"])
        with patch("httpx.post") as post:
            post.return_value.json.return_value = {"summary": "四个字", "details": {"length": 4}}
            process(
                self.reg,
                lambda ctx: Plan(steps=[self.call, second]),
                self.folder,
                [task],
                task,
                lambda: self.db.save("sample", task),
                Event(),
                auth,
                dispatch=lambda current: self.db.dispatch("sample", current),
            )
        self.assertEqual(task.reply, "通过")


if __name__ == "__main__":
    unittest.main()
