"""零费用验收：保留桌面任务和插件，替换规划器、钥匙串和 HTTP 传输。"""

import io
import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import httpx
import numpy as np
import soundfile as sf

from app import Desktop
from core.contracts import Plan, ToolCall, uid

API = "https://tokenhub.tencentmaas.com/v1/wand/mureka-music/instrumental-generation"
FILE = "https://download.invalid/audio?signature=offline-only"
PROMPT = "生成一首适合阅读的纯音乐"
EDIT = "截取刚才音频的前30秒，最后3秒淡出，保存为MP3"


def fixed_plan(context):
    """固定两个验收用例，不向规划模型发送消息。第二轮只能引用历史中的音频。"""
    if context["request"] == PROMPT and not context["problem"]:
        return Plan(steps=[ToolCall(tool=context["music_selected"], params={"prompt": PROMPT})])
    if context["request"] == EDIT and not context["problem"]:
        audio = context["artifacts"][-1]["id"]
        return Plan(
            steps=[
                ToolCall(tool="audio.clip", inputs=[audio], params={"start": 0, "end": 30}),
                ToolCall(tool="audio.fade", inputs=["step_1.audio"], params={"fade_out": 3}),
                ToolCall(tool="audio.convert", inputs=["step_2.audio"], params={"format": "mp3"}),
            ]
        )
    return Plan(clarify=False, reply="模拟计划无法继续")


class MockMusic(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.session = uid()
        self.calls = []
        self.case = "success"
        self.vault = Mock()
        self.vault.get_password.return_value = None
        self.app = self.open_app()
        self.assertNotIn("error", self.app.save_plugin("mureka", {"token": "fake-local-key"}))
        self.vault.get_password.return_value = "fake-local-key"
        # HTTPX 仍负责组装请求和解析响应。拦截传输层，并额外禁止真实套接字连接。
        for guard in (
            patch("socket.socket.connect", side_effect=AssertionError("禁止网络连接")),
            patch.object(
                httpx.HTTPTransport,
                "handle_request",
                httpx.MockTransport(self.service).handle_request,
            ),
        ):
            guard.start()
            self.addCleanup(guard.stop)

    def open_app(self):
        app = Desktop(self.root / "data", vault=self.vault, config={})
        app._planner = fixed_plan
        return app

    def service(self, request):
        """只识别生成与下载两个接口。返回固定测试信号，便于测量末尾是否真的淡出。"""
        self.calls.append(request)
        if request.method == "POST" and str(request.url) == API:
            if self.case == "timeout":
                raise httpx.ReadTimeout("模拟提交后超时", request=request)
            if self.case == "unauthorized":
                return httpx.Response(401, json={"request_id": "mock-rejected"})
            return httpx.Response(
                200,
                json={
                    "status": "succeeded",
                    "request_id": "mock-order-1",
                    "choices": [{"url": FILE}],
                },
            )
        if request.method == "GET" and str(request.url) == FILE:
            if self.case == "broken":
                return httpx.Response(200, content=b"invalid audio")
            # 低电平单频测试信号，不读取任何已有录音，也不模拟作曲质量。
            rate = 24000
            signal = 0.04 * np.sin(2 * np.pi * 440 * np.arange(32 * rate) / rate)
            wav = io.BytesIO()
            sf.write(wav, signal, rate, format="WAV", subtype="PCM_16")
            return httpx.Response(200, content=wav.getvalue())
        raise AssertionError("未声明的请求")

    def submit(self, prompt=PROMPT, allow=True):
        """通过桌面桥提交，等待后台线程发起授权，检查此时没有提前发送请求。"""
        self.assertFalse(self.app.submit(self.session, prompt, []))
        deadline = time.monotonic() + 15
        answered = set()
        while self.app._active:
            if time.monotonic() > deadline:
                self.app.cancel()
                self.fail("任务超时")
            approval = self.app.state(self.session)["approval"]
            if approval and approval["id"] not in answered:
                self.assertFalse(self.calls)
                self.assertTrue(approval["paid"])
                self.assertEqual(approval["options"]["生成数量"], 1)
                self.assertEqual(approval["options"]["模型编号"], "mureka-music-v9")
                self.assertNotIn("fake-local-key", str(approval))
                answered.add(approval["id"])
                self.app.decide(approval["id"], allow)
            time.sleep(0.01)
        self.assertEqual(len(answered), int(prompt == PROMPT))
        return self.app._db.history(self.session)[-1]

    def test_generate_reopen_edit_export(self):
        task = self.submit()
        self.assertEqual(task.status, "完成")
        self.assertEqual(task.logs[0]["request_id"], "mock-order-1")
        self.assertNotIn("fake-local-key", task.model_dump_json())
        self.assertNotIn("signature", task.model_dump_json())
        post, download = self.calls
        self.assertEqual(post.headers["Authorization"], "Bearer fake-local-key")
        self.assertEqual(
            json.loads(post.content), {"model": "mureka-music-v9", "prompt": PROMPT, "n": 1}
        )
        self.assertNotIn("Authorization", download.headers)
        self.app = self.open_app()
        edited = self.submit(EDIT)
        self.assertEqual(edited.status, "完成")
        self.assertEqual(edited.logs[0]["inputs"], [task.files[0].id])
        self.assertEqual(len(self.calls), 2)
        # 保存位置由测试提供，实际另存仍走桌面程序的文件复制逻辑。
        dest = self.root / "result.mp3"
        self.app._window = Mock()
        self.app._window.create_file_dialog.return_value = str(dest)
        self.app.export(self.session, edited.files[-1].id)
        self.assertEqual(sf.info(dest).format, "MP3")
        samples, rate = sf.read(dest)
        self.assertAlmostEqual(len(samples) / rate, 30, delta=0.05)
        before = np.abs(samples[26 * rate : 27 * rate]).mean()
        self.assertGreater(before, 0.01)
        self.assertLess(np.abs(samples[-rate // 2 :]).mean(), 0.15 * before)

    def test_decline(self):
        self.assertEqual(self.submit(allow=False).status, "已取消")
        self.assertEqual(self.calls, [])

    def test_timeout(self):
        task = self.failure("timeout", "结果待核实", 1)
        self.assertEqual(task.replans, 0)
        self.assertEqual(self.open_app()._db.history(self.session)[-1].status, "结果待核实")

    def test_rejected(self):
        task = self.failure("unauthorized", "未完成", 1)
        self.assertEqual(task.logs[0]["request_id"], "mock-rejected")

    def test_download_failure(self):
        task = self.failure("broken", "保存失败", 2)
        self.assertEqual(task.logs[0]["request_id"], "mock-order-1")
        self.assertFalse(list(self.root.rglob("*.part")))

    def failure(self, case, status, count):
        self.case = case
        task = self.submit()
        self.assertEqual(task.status, status)
        self.assertFalse(task.files)
        self.assertEqual(len(self.calls), count)
        self.assertEqual(sum(r.method == "POST" for r in self.calls), 1)
        return task


if __name__ == "__main__":
    unittest.main(verbosity=2)
