"""模拟服务响应，配合真实文件与 FFmpeg 验证音乐生成，全程不联网。"""

import io
import json
import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, patch

import httpx
import soundfile as sf

from app import Desktop
from core.agent import process
from core.contracts import Plan, ToolCall, instrumental
from core.plugins import ROOT, Registry
from core.store import Task
from tests.smoke import sample

KEY = "mureka.instrumental"


class MusicTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vault = Mock()
        self.vault.get_password.return_value = None
        self.app = Desktop(self.root, vault=self.vault, config={})
        self.reg = self.app._registry
        self.app.save_plugin("mureka", {"token": "offline-key"})
        self.vault.get_password.return_value = "offline-key"
        self.auth = Mock()
        self.auth.ask.return_value = True
        self.call = ToolCall(tool=KEY, params={"prompt": "午后钢琴"})
        for method in ["post", "stream"]:
            stub = patch("httpx." + method)
            setattr(self, method, stub.start())
            self.addCleanup(stub.stop)
        self.post.return_value = httpx.Response(
            200,
            json={
                "status": "succeeded",
                "request_id": "req-42",
                "choices": [{"url": "https://download.invalid/audio?signature=private"}],
            },
        )
        self.stream.return_value.__enter__.return_value = httpx.Response(
            200, request=httpx.Request("GET", "https://download.invalid/audio"), content=b"bad"
        )

    def generate(self, *steps, prompt="生成纯音乐", default=KEY):
        task = Task(prompt=prompt)
        self.planner = Mock(return_value=Plan(steps=list(steps) or [self.call]))
        process(
            self.reg,
            self.planner,
            self.root,
            [task],
            task,
            lambda: self.app._db.save("music", task),
            Event(),
            self.auth,
            music_default=default,
            dispatch=lambda current: self.app._db.dispatch("music", current),
        )
        return self.app._db.history("music")[-1]

    def test_generate_edit(self):
        # 仅用静音数据，验证临时链接没有后缀时仍按真实文件头识别格式。
        source = sample(self.root)
        self.stream.return_value.__enter__.return_value = httpx.Response(
            200,
            request=httpx.Request("GET", "https://download.invalid/audio"),
            content=(self.root / source.file_id).read_bytes(),
        )
        task = self.generate(
            self.call,
            ToolCall(tool="audio.clip", inputs=["step_1.audio"], params={"start": 0, "end": 1}),
        )
        self.assertEqual(task.status, "完成")
        self.post.assert_called_once()
        url = self.post.call_args.args[0]
        self.assertEqual(
            url, "https://tokenhub.tencentmaas.com/v1/wand/mureka-music/instrumental-generation"
        )
        self.assertEqual(
            self.post.call_args.kwargs["json"],
            {"model": "mureka-music-v9", "prompt": "午后钢琴", "n": 1},
        )
        self.assertEqual(
            self.post.call_args.kwargs["headers"]["Authorization"], "Bearer offline-key"
        )
        self.assertNotIn("headers", self.stream.call_args.kwargs)
        self.assertEqual(task.files[-1].metadata["duration_seconds"], 1)
        self.assertEqual(task.files[0].role, "instrumental")
        self.assertEqual(task.logs[0]["request_id"], "req-42")
        self.assertNotIn("signature", task.model_dump_json())
        self.assertNotIn(
            "offline-key", str((self.auth.ask.call_args, self.planner.call_args, task))
        )
        self.assertIn("Mureka V9", str(self.auth.ask.call_args))

    def test_generation_then_genre(self):
        # 两家服务使用不同的凭据。模拟生成结果使用真实静音文件，不发送到公网。
        self.reg = Registry({"genre": True}, preferences=self.app._preferences)
        self.vault.get_password.side_effect = lambda service, account: (
            "genre-secret" if service.endswith("genre") else "offline-key"
        )
        self.app._preferences.save(
            self.reg.manifests["genre"],
            {
                "mode": "自定义推理端点",
                "endpoint": "https://genre.invalid/",
                "token": "genre-secret",
                "seconds": 3,
            },
        )
        source = sample(self.root)
        self.stream.return_value.__enter__.return_value = httpx.Response(
            200,
            request=httpx.Request("GET", "https://download.invalid/audio"),
            content=(self.root / source.file_id).read_bytes(),
        )
        generated = self.post.return_value
        classified = httpx.Response(
            200,
            headers={"x-request-id": "hf-123"},
            json=[
                {"label": "rock", "score": 0.04},
                {"label": "jazz", "score": 0.73},
                {"label": "pop", "score": 0.03},
                {"label": "blues", "score": 0.20},
            ],
        )
        self.post.side_effect = [generated, classified, generated]
        check = ToolCall(tool="genre.classify", inputs=["step_1.audio"])
        task = self.generate(self.call, check, prompt="生成配乐并分析曲风")
        self.assertEqual(task.status, "完成")
        self.assertEqual(self.auth.ask.call_count, 2)
        approval = self.auth.ask.call_args.args[0]
        self.assertIn("开头片段", approval["upload"])
        self.assertEqual(approval["options"]["上传开头片段上限（秒）"], 3)
        audio, analysis = task.files
        self.assertEqual(analysis.source, [audio.id])
        self.assertEqual(
            [x["name"] for x in analysis.content["candidates"]], ["爵士", "布鲁斯", "摇滚"]
        )
        self.assertEqual(task.logs[-1]["request_id"], "hf-123")
        request = self.post.call_args
        self.assertEqual(request.args[0], "https://genre.invalid/")
        self.assertEqual(request.kwargs["headers"]["Authorization"], "Bearer genre-secret")
        self.assertEqual(request.kwargs["headers"]["Content-Type"], "audio/x-flac")
        segment = sf.info(io.BytesIO(request.kwargs["content"]))
        self.assertEqual(
            (segment.format, segment.channels, segment.samplerate, segment.frames),
            ("FLAC", 1, 16000, 48000),
        )
        self.assertNotIn(
            "genre-secret", str((task, self.planner.call_args, self.auth.ask.call_args))
        )
        self.auth.ask.side_effect = [True, False]
        refused = self.generate(self.call, check)
        self.assertEqual(refused.status, "已取消")
        self.assertEqual(self.post.call_count, 3)
        self.assertTrue((self.root / refused.files[0].file_id).is_file())

    def test_public_space(self):
        reg = Registry({"genre": True}, preferences=self.app._preferences)
        prefs = reg.preferences
        meta = reg.manifests["genre"]

        def check_fee(paid):
            tool = next(t for t in reg.describe() if t["tool"] == "genre.classify")
            row = next(r for r in reg.entries if r["id"] == "genre")
            self.assertEqual(tool["paid"], paid)
            self.assertEqual(row["paid"], paid)
            self.assertEqual(row["cost"], tool["cost"])
            self.assertIn("未知" if paid else "免费", tool["cost"])
            self.assertNotIn("genre.invalid", str(tool))

        self.vault.get_password.reset_mock()
        self.assertEqual(prefs.page(meta)["space"], "ardneebwar")
        check_fee(False)
        # 从旧配置升级应当保留上传目的地。切到 Space 不应读取旧端点的钥匙串。
        path = prefs.base / "genre.json"
        path.write_text(json.dumps({"endpoint": "https://genre.invalid/", "seconds": 3}))
        self.assertEqual(prefs.page(meta)["mode"], "自定义推理端点")
        check_fee(True)
        self.vault.get_password.assert_not_called()
        prefs.save(meta, {"mode": "Gradio Spaces", "space": "ardneebwar"})
        check_fee(False)
        self.vault.get_password.reset_mock()
        self.assertNotIn("token", prefs.snapshot(meta))
        self.assertNotIn("endpoint", prefs.snapshot(meta))
        audio = sample(self.root)
        call = ToolCall(tool="genre.classify", inputs=[audio.id])
        with patch("httpx.Client") as factory:
            client = factory.return_value.__enter__.return_value
            client.post.return_value.json.side_effect = [["/tmp/test.wav"], {"event_id": "abc"}]
            stream = client.stream.return_value.__enter__.return_value
            stream.iter_lines.return_value = [
                "event: heartbeat",
                "data: null",
                "",
                "event: complete",
                'data: [{"confidences":[{"label":"jazz","confidence":0.8}]}, 2.0]',
            ]
            allow = Mock(return_value=True)
            result = reg.execute(call, {audio.id: audio}, self.root, Event(), allow)
            self.assertEqual(result.request_id, "abc")
            self.assertIn("爵士", result.message)
            self.assertEqual(client.post.call_count, 2)
            self.assertNotIn("headers", factory.call_args.kwargs)
            self.assertFalse(allow.call_args.args[0]["paid"])
            self.assertNotIn("genre.invalid", str(allow.call_args))
            self.vault.get_password.assert_not_called()
        prefs.save(meta, {"mode": "自定义推理端点"})
        check_fee(True)
        self.assertEqual(prefs.snapshot(meta)["endpoint"], "https://genre.invalid/")

    def test_custom_music_fee(self):
        def music():
            return next(t for t in self.reg.describe() if t["tool"] == KEY)

        self.assertIn("0.33", music()["cost"])
        self.reg.preferences.save(
            self.reg.manifests["mureka"], {"endpoint": "https://music.invalid/"}
        )
        self.assertTrue(music()["paid"])
        self.assertIn("未知", music()["cost"])
        self.assertNotIn("music.invalid", str(music()))

    def test_genre_missing_endpoint(self):
        import json

        config = self.app._preferences.base / "genre.json"
        config.write_text(json.dumps({"mode": "自定义推理端点"}))
        self.reg = Registry({"genre": True}, preferences=self.app._preferences)
        audio = sample(self.root)
        task = Task(prompt="判断曲风", files=[audio])
        process(
            self.reg,
            lambda _: Plan(steps=[ToolCall(tool="genre.classify", inputs=[audio.id])]),
            self.root,
            [task],
            task,
            lambda: None,
            Event(),
            self.auth,
        )
        self.assertIn("Hugging Face", task.reply)
        self.auth.ask.assert_not_called()
        self.post.assert_not_called()

    def test_unconfirmed(self):
        task = self.generate()
        self.assertEqual(task.status, "保存失败")
        self.assertEqual(task.logs[0]["remote"], "成功")
        self.assertEqual(task.logs[0]["local"], "失败")
        self.assertEqual(task.logs[0]["request_id"], "req-42")
        self.assertFalse(list(self.root.glob("*.part")))
        self.post.assert_called_once()
        self.post.reset_mock()
        self.post.side_effect = httpx.ReadTimeout("timeout")
        self.assertEqual(self.generate().status, "结果待核实")
        self.post.assert_called_once()

    def test_no_submission(self):
        self.assertEqual(self.generate(default="").status, "待补充")
        self.assertEqual(self.generate(prompt="用 Mureka V9.5 生成").status, "待补充")
        self.assertEqual(self.generate(self.call, self.call).status, "未完成")
        self.auth.ask.assert_not_called()
        self.auth.ask.return_value = False
        self.assertEqual(self.generate(default="", prompt="使用 Mureka V9 生成").status, "已取消")
        self.auth.ask.assert_called_once()
        self.post.assert_not_called()

    def test_rejected(self):
        self.post.return_value = httpx.Response(401, json={"request_id": "invalid-1"})
        task = self.generate()
        self.assertEqual((task.status, task.logs[0]["request_id"]), ("未完成", "invalid-1"))
        self.post.assert_called_once()
        self.stream.assert_not_called()

    def test_second_provider(self):
        # 第二家只放入测试目录，不往发行包添加任何假模型。
        plugins = self.root / "demo"
        shutil.copytree(ROOT / "plugins/mureka", plugins / "mureka")
        other = plugins / "other"
        other.mkdir()
        key = "other.compose"
        spec = instrumental(key, "test-only", "Other V1")
        (other / "plugin.json").write_text(
            json.dumps(
                dict(
                    id="other",
                    name="演示",
                    api=2,
                    version="1",
                    network=True,
                    paid=True,
                    provider="演示",
                    tools=[spec.declaration()],
                )
            )
        )
        (other / "main.py").write_text("""from core.contracts import instrumental
TOOLS=[instrumental("other.compose","test-only","Other V1")]
def run(*args):
    raise AssertionError("未授权时不可执行")
""")
        self.reg = Registry({"mureka": True, "other": True}, plugins, self.app._preferences)
        self.app._registry = self.reg
        self.assertEqual(len(self.app.info()["musicModels"]), 2)
        self.assertEqual(self.app.select_provider("music", key), "")
        self.assertEqual(self.app.info()["musicDefault"], key)
        self.auth.ask.return_value = False
        self.assertEqual(self.generate(default=key).status, "待补充")
        self.assertEqual(self.generate(default=key, prompt="用 Mureka 生成").status, "已取消")
        self.assertEqual(
            self.generate(ToolCall(tool=key, params={"prompt": "测试"}), default=key).status,
            "已取消",
        )
        self.assertEqual(self.auth.ask.call_args.args[0]["provider"], "演示")
        # 默认模型消失时不得悄悄切回腾讯云。
        reopened = Desktop(self.root, vault=self.vault, config={})
        self.assertEqual(reopened.info()["musicDefault"], "")
        self.assertEqual(reopened.select_provider("music", KEY), "")
        self.assertEqual(
            Desktop(self.root, vault=self.vault, config={}).info()["musicDefault"], KEY
        )
        self.post.assert_not_called()
