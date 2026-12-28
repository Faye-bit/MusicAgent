"""用临时工作空间和模拟回执检查授权、队列与恢复，不访问真实服务。"""

import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, patch

import httpx

from app import Desktop
from core.contracts import Plan, ToolCall, ToolResult, uid
from core.store import Store, Task
from tests.smoke import sample


class Reliability(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.session = uid()
        self.vault = Mock()
        self.vault.get_password.return_value = None
        self.app = self.start()
        self.db = self.app._db

    def start(self):
        return Desktop(self.base, vault=self.vault, config={})

    def wait(self, check):
        limit = time.monotonic() + 5
        while not check() and time.monotonic() < limit:
            time.sleep(0.01)
        self.assertTrue(check())

    def done(self):
        self.wait(lambda: not self.app._active)
        return self.db.history(self.session)

    def paid(self):
        self.app.save_plugin("mureka", {"token": "offline-key"})
        self.vault.get_password.return_value = "offline-key"
        self.app._planner = lambda _: Plan(
            steps=[
                ToolCall(tool="mureka.instrumental", params={"prompt": "纯音乐"}),
                ToolCall(tool="audio.clip", inputs=["step_1.audio"], params={"start": 0, "end": 1}),
            ]
        )
        self.assertFalse(self.app.submit(self.session, "测试", []))
        self.wait(lambda: self.app._approval.current)
        return self.app._approval.current["id"]

    def test_dispatch_once(self):
        task = Task(
            prompt="测试",
            status="等待授权",
            logs=[dict(state="等待授权", authorization=uid(), step=1, paid=True, tool="test")],
        )
        self.db.save(self.session, task)
        task.status = "执行中"
        task.logs[0]["state"] = "付费提交中"
        wrong = task.model_copy(deep=True)
        wrong.logs[0]["authorization"] = uid()
        self.assertFalse(self.db.dispatch(self.session, wrong))
        self.assertFalse(self.db.dispatch(uid(), task))
        self.assertTrue(self.db.dispatch(self.session, task))
        self.assertFalse(self.db.dispatch(self.session, task))
        self.assertEqual(Store(self.base).history(self.session)[0].status, "结果待核实")

    @patch("httpx.post")
    def test_cancel_first(self, post):
        token = self.paid()
        # 让工作线程已收到同意，单独验证数据库中的取消标志也足以挡住派发。
        self.db.cancel(self.app._active_id)
        self.app.decide(token, True)
        self.assertEqual(self.done()[0].status, "已取消")
        post.assert_not_called()

    @patch("httpx.post")
    def test_failed_commit(self, post):
        token = self.paid()
        self.db.query("""CREATE TRIGGER reject_dispatch BEFORE UPDATE ON tasks
            WHEN NEW.data LIKE '%付费提交中%' BEGIN SELECT RAISE(ABORT,'stop'); END""")
        self.app.decide(token, True)
        self.app.decide(token, True)
        self.assertIn("授权记录写入失败", self.done()[0].reply)
        post.assert_not_called()

    @patch("httpx.stream")
    @patch("httpx.post")
    def test_cancel_after_send(self, post, stream):
        def respond(*args, **kwargs):
            self.app.cancel(self.app._active_id)
            return httpx.Response(200, json={"status": "succeeded", "request_id": "one"})

        post.side_effect = respond
        token = self.paid()
        self.app.decide(token, True)
        self.app.decide(token, True)
        (task,) = self.done()
        self.assertEqual(len(task.logs), 1)
        self.assertEqual(task.logs[0]["request_id"], "one")
        self.assertEqual(task.logs[0]["remote"], "成功")
        self.assertEqual(self.start()._db.history(self.session)[0].status, "保存失败")
        post.assert_called_once()
        stream.assert_not_called()

    def test_queue(self):
        gate = Event()
        order = []

        def plan(ctx):
            order.append(ctx["request"])
            gate.wait(3)
            return Plan(reply="结束", clarify=False)

        self.app._planner = plan
        for prompt in ("甲", "乙", "丙", "丁"):
            self.assertFalse(self.app.submit(self.session, prompt, []))
        _, second, third, _ = self.db.history(self.session)
        self.assertEqual(second.status, "排队中")
        self.app.cancel(third.id)
        gate.set()
        self.assertEqual(self.done()[2].status, "已取消")
        self.assertEqual(order, ["甲", "乙", "丁"])

    def test_resume_and_protect(self):
        external = TemporaryDirectory()
        self.addCleanup(external.cleanup)
        source = sample(Path(external.name))
        path = Path(external.name) / source.file_id
        self.app._window = Mock()
        self.app._window.create_file_dialog.return_value = [str(path)]
        key = self.app.choose(self.session)["items"][0]["id"]
        contexts = []

        def plan(ctx):
            contexts.append(ctx)
            return Plan(
                clarify=True,
                reply="需要哪种格式？",
                steps=[ToolCall(tool="audio.convert", inputs=[key])],
            )

        self.app._planner = plan
        self.assertFalse(self.app.submit(self.session, f"转格式 {path}", [key]))
        self.assertEqual(self.done()[0].status, "待补充")
        self.assertNotIn(str(path), str(contexts))
        self.app = self.start()
        self.app._planner = plan
        self.assertFalse(self.app.submit(self.session, "FLAC", []))
        (task,) = self.done()
        self.assertEqual(task.status, "完成")
        self.assertEqual(len(contexts), 1)
        self.app._window = Mock()
        alias = path.with_name("alias.wav")
        alias.hardlink_to(path)
        for dest in (path, alias):
            self.app._window.create_file_dialog.return_value = [str(dest)]
            self.assertIn("原件", self.app.export(self.session, key))

    def test_answer_earlier_question(self):
        gate = Event()

        def plan(ctx):
            if ctx["request"] == "甲" and not ctx["clarifications"]:
                gate.wait(3)
                return Plan(clarify=True, reply="要继续吗？")
            return Plan(clarify=False, reply="收到")

        self.app._planner = plan
        self.assertFalse(self.app.submit(self.session, "甲", []))
        self.assertFalse(self.app.submit(self.session, "乙", []))
        gate.set()
        first, second = self.done()
        self.assertEqual(first.status, "待补充")
        self.assertFalse(self.app.submit(self.session, "继续", [], first.id))
        resumed, untouched = self.done()
        self.assertEqual(resumed.clarifications[0]["answer"], "继续")
        self.assertEqual(untouched, second)

    def test_workspace(self):
        with patch.object(self.app, "_probe", side_effect=PermissionError):
            self.assertIn("工作空间", self.app.submit(self.session, "测试", []))
        self.assertFalse(self.db.history(self.session))
        task = Task(prompt="测试", status="执行中")
        folder = self.base / self.session / task.id
        folder.mkdir(parents=True)
        valid, lost, extra = [sample(folder) for _ in range(3)]
        task.files = [valid, lost]
        (folder / lost.file_id).unlink()
        self.db.save(self.session, task)
        (restored,) = Store(self.base).history(self.session)
        self.assertEqual(restored.missing, [lost.id])
        self.assertEqual(restored.unregistered, [extra.file_id])
        self.assertTrue((folder / extra.file_id).exists())

    def test_trust(self):
        key = "remote_demo"
        row = next(p for p in self.app.info()["plugins"] if p["id"] == key)
        self.assertTrue(row["needsTrust"])
        self.assertIn("信任", self.app.toggle(key, True))
        self.assertNotIn(key, self.start()._registry.loaded)
        self.app.toggle(key, True, row["version"])
        self.assertIn(key, self.start()._registry.loaded)

    def test_errors(self):
        spec, _, version = self.app._registry.tools["audio.clip"]
        audio = sample(self.app._folder(self.session))
        self.app._draft[audio.id] = (self.session, audio)
        for category, failure in [
            ("输入错误", None),
            ("网络故障", httpx.ReadTimeout("secret")),
            ("插件执行异常", ValueError("secret")),
            ("输出不合规", ToolResult()),
        ]:
            run = Mock(
                side_effect=failure if isinstance(failure, Exception) else None,
                return_value=failure,
            )
            self.app._registry.tools[spec.name] = spec, run, version
            call = ToolCall(
                tool=spec.name,
                inputs=[audio.id],
                params={} if failure is None else {"start": 0, "end": 1},
            )
            self.app._planner = lambda ctx, call=call: (
                Plan(steps=[call]) if not ctx["problem"] else Plan(clarify=False)
            )
            self.assertFalse(self.app.submit(self.session, category, [audio.id]))
            task = self.done()[-1]
            self.assertEqual(task.logs[0]["error_type"], category)
            self.assertNotIn("secret", task.model_dump_json())
