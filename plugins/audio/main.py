"""工具只操作工作副本。命令中的选项由本文件确定，不执行模型生成的命令行。"""

import subprocess
from typing import Literal

from imageio_ffmpeg import get_ffmpeg_exe
from pydantic import Field

from core.contracts import Record, ToolResult, ToolSpec, inspect_audio, uid

FFMPEG = get_ffmpeg_exe()


class Clip(Record):
    start: float = Field(ge=0)
    end: float = Field(gt=0)


class Fade(Record):
    fade_in: float = Field(default=0, ge=0)
    fade_out: float = Field(default=0, ge=0)


class Gain(Record):
    db: float = Field(ge=-80, le=24)


class Convert(Record):
    format: Literal["wav", "mp3", "flac"]


def spec(name, title, description, params=Record, many=False):
    return ToolSpec(
        name="audio." + name,
        title=title,
        description=description,
        params=params,
        auto_targets=["wav", "flac"] if name == "convert" else [],
        minimum=2 if many else 1,
        maximum=12 if many else 1,
    )


TOOLS = [
    spec("clip", "裁剪", "截取起止秒数之间的片段，输出 WAV", Clip),
    spec("fade", "淡入淡出", "开头淡入和结尾淡出的持续秒数，输出 WAV", Fade),
    spec("gain", "调整音量", "按分贝调整音量，负值降低，输出 WAV", Gain),
    spec("concat", "拼接", "按输入顺序首尾连接，输出 WAV", many=True),
    spec("mix", "混合", "从头同时叠加，保留最长时长，输出 WAV", many=True),
    spec("convert", "转换格式", "导出指定格式，放在编辑结束后", Convert),
]


def run(tool, inputs, p, folder, stop):
    seconds = inputs[0].metadata["duration_seconds"]
    args = [FFMPEG, "-nostdin", "-loglevel", "error", "-n"]
    for item in inputs:
        args += ["-protocol_whitelist", "file", "-i", str(folder / item.file_id)]
    fmt = "wav"
    if tool == "audio.clip":
        if not p.start < p.end <= seconds + 0.001:
            raise ValueError(f"裁剪范围应在 0 到 {seconds} 秒之间")
        args += ["-ss", str(p.start), "-t", str(p.end - p.start)]
    elif tool == "audio.fade":
        if not 0 < p.fade_in + p.fade_out <= seconds:
            raise ValueError(f"淡入和淡出总时长应大于零且不超过 {seconds} 秒")
        filters = []
        if p.fade_in:
            filters.append(f"afade=t=in:d={p.fade_in}")
        if p.fade_out:
            filters.append(f"afade=t=out:st={seconds - p.fade_out}:d={p.fade_out}")
        args += ["-af", ",".join(filters)]
    elif tool == "audio.gain":
        args += ["-af", f"volume={p.db}dB"]
    elif tool == "audio.convert":
        fmt = p.format
    else:
        # 拼接前让所有片段的时间从零开始。混合时 FFmpeg 默认归一化音量。
        n = len(inputs)
        chain = "".join(f"[{i}:a]asetpts=PTS-STARTPTS[a{i}];" for i in range(n))
        chain += "".join(f"[a{i}]" for i in range(n))
        chain += f"concat=n={n}:v=0:a=1" if tool == "audio.concat" else f"amix=inputs={n}"
        args += ["-filter_complex", chain]
    dest = folder / (uid() + "." + fmt)
    # FFmpeg 依靠最后的扩展名选择格式。写完后去掉临时标记，中断时可安全识别残片。
    temp = dest.with_suffix(".tmp." + fmt)
    codec = {"mp3": "libmp3lame", "flac": "flac", "wav": "pcm_s16le"}[fmt]
    # 解码或无损转码时保留原始精度，避免把 24 位录音截成 16 位。
    if tool == "audio.convert" and fmt != "mp3":
        import soundfile as sf

        subtype = sf.info(folder / inputs[0].file_id).subtype
        if fmt == "wav":
            codec = {
                "PCM_24": "pcm_s24le",
                "PCM_32": "pcm_s32le",
                "MPEG_LAYER_III": "pcm_s32le",
            }.get(subtype, codec)
        elif subtype == "PCM_24":
            args += ["-sample_fmt", "s32"]
    args += ["-vn", "-map_metadata", "-1", "-c:a", codec, str(temp)]
    try:
        with subprocess.Popen(args, stderr=subprocess.DEVNULL) as job:
            while job.poll() is None:
                if stop.wait(0.1):
                    job.kill()
                    raise InterruptedError
            if job.returncode:
                raise ValueError("FFmpeg 处理失败，请检查音频文件")
        temp.replace(dest)
        label = next(s.title for s in TOOLS if s.name == tool)
        name = inputs[0].name.rsplit(".", 1)[0][:55] + "-" + label + "." + fmt
        out = inspect_audio(dest, name, [a.id for a in inputs])
        if len(inputs) == 1:
            out.role = inputs[0].role
        return ToolResult(outputs={"audio": out}, message=f"{label}完成")
    except Exception:
        temp.unlink(missing_ok=True)
        dest.unlink(missing_ok=True)
        raise
