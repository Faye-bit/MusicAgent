"""最小分析插件。只返回数据，不改动输入音频。"""

import math

import librosa

from core.contracts import Artifact, Record, ToolResult, ToolSpec, TemporaryFailure

TOOLS = [
    ToolSpec(
        name="tempo.estimate",
        title="估算速度",
        description="估计音频 BPM，按设置分析开头片段",
        params=Record,
        retry_safe=True,
        output="analysis",
    )
]


def run(tool, inputs, params, folder, stop, settings):
    item = inputs[0]
    try:
        samples, rate = librosa.load(folder / item.file_id, duration=settings["seconds"])
    except BlockingIOError:
        # 文件暂时被占用，读取尚未产生任何结果。由执行器统一决定能否再试。
        raise TemporaryFailure from None
    if stop.is_set():
        raise InterruptedError
    bpm, _ = librosa.beat.beat_track(y=samples, sr=rate)
    value = float(bpm.item() if hasattr(bpm, "item") else bpm)
    estimate = round(value, 1) if math.isfinite(value) and value > 0 else None
    message = f"估算速度约为 {estimate} BPM" if estimate else "未检测到稳定节拍"
    data = Artifact(
        type="analysis",
        format="json",
        name="速度估算",
        content={"tempo_bpm": estimate},
        source=[item.id],
    )
    return ToolResult(outputs={"analysis": data}, message=message)
