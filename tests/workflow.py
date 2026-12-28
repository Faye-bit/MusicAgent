"""使用临时目录和模拟规划器检查任务恢复、数据交接与重试，不联网。"""

import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock

from app import Desktop
from core.agent import process
from core.contracts import Artifact, Plan, Record, ToolCall, ToolResult, ToolSpec, uid
from core.plugins import Registry
from core.store import Store, Task
from tests.smoke import sample


class Workflow(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.reg = Registry({})

    def execute(self, spec, run, files):
        self.reg.tools[spec.name] = (spec, run, "test")
        task = Task(prompt="测试", files=files)
        plan = Plan(steps=[ToolCall(tool=spec.name, inputs=[a.id for a in files])])
        process(self.reg, lambda ctx: plan, self.root, [task], task, lambda: None, Event())
        return task

    def test_conversion(self):
        audio = sample(self.root)
        audio.role = "vocals"
        spec = ToolSpec(
            name="tempo.read",
            title="读取",
            description="只读无损文件",
            params=Record,
            formats=["flac"],
            outputs={},
        )
        run = Mock(return_value=ToolResult(message="通过"))
        task = self.execute(spec, run, [audio])
        self.assertEqual(task.status, "完成")
        self.assertTrue(task.logs[0]["automatic"])
        self.assertEqual([row["step"] for row in task.logs], [1, 2])
        self.assertEqual(task.logs[0]["version"], self.reg.tools[task.logs[0]["tool"]][2])
        self.assertEqual(task.logs[0]["outputs"]["audio"], task.logs[1]["inputs"][0])
        converted = run.call_args.args[1][0]
        self.assertEqual((converted.format, converted.role), ("flac", "vocals"))
        self.assertEqual(converted.metadata, audio.metadata)
        self.assertEqual(task.logs[1]["inputs"], [converted.id])
        spec.formats = ["mp3"]
        self.assertIsNone(self.reg.conversion(audio, spec, self.root))
        spec.formats = ["wav"]
        self.assertIsNone(self.reg.conversion(audio, spec, self.root))

    def test_retry_limit(self):
        spec = ToolSpec(
            name="tempo.read",
            title="读取",
            description="读取",
            params=Record,
            minimum=0,
            maximum=0,
            outputs={},
            retry_safe=True,
        )
        failure = ToolResult(status="temporary", error="临时不可用")
        run = Mock(side_effect=[failure, ToolResult(message="完成", metadata={"ms": 7})])
        task = self.execute(spec, run, [])
        self.assertEqual(task.logs[0]["metadata"], {"ms": 7})
        self.assertEqual((task.logs[0]["retries"], task.replans), (1, 0))
        run = Mock(return_value=failure)
        task = self.execute(spec, run, [])
        self.assertEqual((run.call_count, task.replans), (2, 2))
        self.assertEqual(task.status, "未完成")

    def test_unsafe_failure(self):
        spec = ToolSpec(
            name="tempo.write",
            title="写入",
            description="不可重复",
            params=Record,
            minimum=0,
            maximum=0,
            outputs={},
        )
        run = Mock(return_value=ToolResult(status="temporary", error="未成功"))
        task = self.execute(spec, run, [])
        self.assertEqual((run.call_count, task.retries), (1, []))

    def test_resume_budget(self):
        task = Task(prompt="继续", replans=1)
        planner = Mock(return_value=Plan(steps=[ToolCall(tool="unknown")]))
        process(self.reg, planner, self.root, [task], task, lambda: None, Event())
        self.assertEqual((planner.call_count, task.replans), (2, 2))

    def test_schema(self):
        # 消费者目录排在提供者之前，启动顺序不应影响注册结果。
        for key, kind in [("reader", "maker.vector"), ("maker", "audio")]:
            folder = self.root / key
            folder.mkdir()
            manifest = dict(id=key, name=key, api=2, version="1", network=False, paid=False)
            if key == "maker":
                manifest["extensions"] = [
                    dict(
                        name="maker.vector",
                        description="数值列表",
                        structure={"type": "array", "items": {"type": "number"}},
                    )
                ]
            (folder / "plugin.json").write_text(json.dumps(manifest))
            (folder / "main.py").write_text(f"""
from core.contracts import Record, ToolSpec, ToolResult, Artifact
TOOLS=[ToolSpec(name="{key}.read", title="读取", description="测试", params=Record,
                accepts=["{kind}"], outputs={{"data":"maker.vector"}})]
def run(*args):
    return ToolResult(outputs={{"data": Artifact(type="maker.vector", name="错误",
                      format="json", content=["x"])}})
""")
        reg = Registry({"maker": True, "reader": True}, self.root)
        self.assertEqual(len(reg.tools), 2)
        item = Artifact(type="maker.vector", name="测试", format="json", content=[1])
        reg.check_type(item)
        call = ToolCall(tool="reader.read", inputs=[item.id])
        with self.assertRaisesRegex(ValueError, "扩展数据"):
            reg.execute(call, {item.id: item}, self.root, Event())
        item.content = ["x"]
        with self.assertRaisesRegex(ValueError, "扩展数据"):
            reg.check_type(item)
        self.assertFalse(Registry({"reader": True}, self.root).tools)
        manifest["tools"] = []
        (folder / "plugin.json").write_text(json.dumps(manifest))
        broken = Registry({"reader": True, "maker": True}, self.root)
        self.assertFalse(broken.types or broken.tools)

    def test_resume_after_restart(self):
        session = uid()

        def start():
            return Desktop(self.root, config={}, vault=Mock(get_password=Mock(return_value=None)))

        def send(prompt, ids, planner):
            app._planner = planner
            self.assertFalse(app.submit(session, prompt, ids))
            deadline = time.monotonic() + 5
            while app._active and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertFalse(app._active)
            return app._db.history(session)

        app = start()
        folder = app._folder(session)
        audio = sample(folder)
        app._draft[audio.id] = (session, audio)

        def first(ctx):
            if ctx["problem"]:
                return Plan(reply="需要什么格式？", clarify=True)
            return Plan(
                steps=[
                    ToolCall(tool="audio.clip", inputs=[audio.id], params={"start": 0, "end": 1}),
                    ToolCall(tool="unknown"),
                ]
            )

        (pending,) = send("裁剪并转换", [audio.id], first)
        self.assertEqual(pending.status, "待补充")
        clip = pending.files[-1]
        app = start()

        def resume(ctx):
            return Plan(
                steps=[
                    ToolCall(
                        tool="audio.convert",
                        inputs=[clip.id],
                        params={"format": ctx["clarifications"][-1]["answer"]},
                    )
                ]
            )

        (done,) = send("flac", [], resume)
        self.assertEqual((done.id, done.replans, done.status), (pending.id, 1, "完成"))
        self.assertEqual(len(done.logs), 3)
        output = done.files[-1]
        path = app._find(session, output.id)[0]
        self.assertEqual(path.parent, folder / done.id)
        # 模拟旧版文件布局，验证复用时只在新任务目录写入副本。
        path.rename(folder / output.file_id)
        app = start()
        self.assertIn(output.id, app._db.history(session)[0].missing)
        with self.assertRaises(ValueError):
            app._find(session, output.id)
        app._window = Mock()
        app._window.create_file_dialog.return_value = [str(folder / output.file_id)]
        self.assertEqual(app.relink(session, output.id), "已重新关联")
        _, other = send(
            "调低",
            [output.id],
            lambda ctx: Plan(
                steps=[ToolCall(tool="audio.gain", inputs=[output.id], params={"db": -2})]
            ),
        )
        self.assertEqual(other.status, "完成")
        self.assertFalse((folder / other.id / output.file_id).exists())
        self.assertTrue(app._find(session, other.files[-1].id)[0].is_file())
        self.assertTrue((folder / output.file_id).exists())

    def test_workspace_cleanup(self):
        db = Store(self.root)
        session = uid()
        folder = self.root / session
        task = Task(prompt="测试", status="待补充")
        work = folder / task.id
        work.mkdir(parents=True)
        audio = sample(work)
        task.files.append(audio)
        # 模拟跨任务借用、原件遗失、下载中断和用户自行放入的文件。
        owner = uid()
        (folder / owner).mkdir()
        borrowed, lost = uid() + ".wav", uid() + ".wav"
        task.borrowed = {borrowed: owner, lost: owner}
        original = folder / owner / borrowed
        original.write_bytes(b"source")
        (work / borrowed).write_bytes(b"source")
        (work / lost).write_bytes(b"lost")
        scratch = [work / (uid() + ext) for ext in (".tmp", ".part", ".tmp.wav")]
        for path in scratch:
            path.touch()
        link = work / (uid() + ".tmp")
        link.symlink_to(original)
        unknown = work / "notes.tmp"
        unknown.touch()
        db.cleanup(session, task)
        self.assertTrue(all(path.exists() for path in scratch))
        self.assertTrue((work / borrowed).exists())
        task.status = "执行中"
        db.save(session, task)
        self.assertEqual(Store(self.root).history(session)[0].status, "已中断")
        self.assertFalse(any(path.exists() for path in scratch))
        self.assertFalse((work / borrowed).exists())
        for path in (original, work / lost, work / audio.file_id, link, unknown):
            self.assertTrue(path.exists())
        for status in ("已取消", "未完成", "结果待核实"):
            task.status = status
            scratch[0].touch()
            db.cleanup(session, task)
            self.assertFalse(scratch[0].exists())
            self.assertTrue((work / audio.file_id).is_file())
