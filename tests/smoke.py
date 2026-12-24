"""只用静音 WAV 验证流程。默认不调用远程服务。"""

import sys
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

from dotenv import dotenv_values

from core.agent import Planner, process
from core.contracts import Plan, ToolCall, inspect_audio, uid
from core.plugins import ROOT, Registry
from core.store import Store, Task


def sample(folder):
    path = folder / (uid() + ".wav")
    with wave.open(str(path), "wb") as f:
        f.setparams((1, 2, 44100, 0, "NONE", ""))
        f.writeframes(bytes(44100 * 2 * 65))
    return inspect_audio(path, "示例.wav")


def smoke(live=False):
    with TemporaryDirectory(prefix="音乐 测试") as tmp:
        folder = Path(tmp)
        db = Store(folder)
        reg = Registry({})
        audio = sample(folder)
        task = Task(
            prompt="截取第30秒到第60秒，最后3秒渐弱，保存为MP3", selected=[audio.id], files=[audio]
        )

        def simulated(ctx):
            assert str(folder) not in str(ctx) and audio.name not in str(ctx)
            return Plan(
                steps=[
                    ToolCall(tool="audio.clip", inputs=[audio.id], params={"start": 30, "end": 60}),
                    ToolCall(tool="audio.fade", inputs=["step_1.audio"], params={"fade_out": 3}),
                    ToolCall(
                        tool="audio.convert", inputs=["step_2.audio"], params={"format": "mp3"}
                    ),
                ]
            )

        model = Planner(dotenv_values(ROOT / ".env")) if live else simulated
        process(reg, model, folder, [task], task, lambda: db.save("demo", task), Event())
        result = db.history("demo")[0]
        print(result.status, result.reply, result.logs)
        assert result.status == "完成" and result.files[-1].format == "mp3"
        assert abs(result.files[-1].metadata["duration_seconds"] - 30) < 0.1
        assert result.logs[1]["params"]["fade_out"] == 3
        if live:
            return
        for tool, args, n in [
            ("audio.gain", {"db": -3}, 1),
            ("audio.mix", {}, 2),
            ("audio.concat", {}, 2),
            ("audio.convert", {"format": "flac"}, 1),
            ("tempo.estimate", {}, 1),
        ]:
            call = ToolCall(tool=tool, inputs=[audio.id] * n, params=args)
            print(reg.execute(call, {audio.id: audio}, folder, Event()).message)
        bad = Task(prompt="错误参数", files=[audio])

        def invalid(ctx):
            return Plan(steps=[ToolCall(tool="audio.clip", inputs=[audio.id], params={"end": -2})])

        process(reg, invalid, folder, [bad], bad, lambda: None, Event())
        assert bad.status == "未完成" and len(bad.logs) == 3
        assert not Registry({"audio": False}).tools.get("audio.clip")
        print("基本检查通过")


if __name__ == "__main__":
    smoke("--live" in sys.argv)
