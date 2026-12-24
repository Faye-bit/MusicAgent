"""规划器和插件共用的约定。模型只能选择编号，磁盘路径由本地程序保管。"""

from pathlib import Path
from typing import Literal
from uuid import uuid4

import soundfile as sf
from pydantic import BaseModel, ConfigDict, Field, model_validator


def uid():
    return uuid4().hex[:16]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Artifact(Record):
    id: str = Field(default_factory=uid)
    type: Literal["audio", "analysis"]
    format: str
    name: str
    file_id: str | None = None
    content: dict | None = None
    metadata: dict = {}
    source: list[str] = []

    @model_validator(mode="after")
    def check_storage(self):
        if self.type == "audio":
            if self.file_id != self.id + "." + self.format or self.content is not None:
                raise ValueError("音频需要用本地文件编号引用")
        elif self.file_id or self.content is None:
            raise ValueError("分析结果需要直接提供内容")
        return self


FORMATS = {"wav": "WAV", "mp3": "MP3", "flac": "FLAC"}


def inspect_audio(path: Path, name: str, sources=None):
    """导入与插件输出都读取真实文件头，避免仅凭扩展名判断格式。"""
    fmt = path.suffix[1:].lower()
    info = sf.info(path)
    if (
        info.format != FORMATS.get(fmt)
        or info.frames <= 0
        or (fmt == "wav" and not info.subtype.startswith("PCM"))
    ):
        raise ValueError("请选择有效的 PCM WAV、MP3 或 FLAC 文件")
    return Artifact(
        id=path.stem,
        name=name,
        type="audio",
        format=fmt,
        file_id=path.name,
        source=sources or [],
        metadata={"duration_seconds": round(info.duration, 4), "sample_rate_hz": info.samplerate},
    )


class ToolSpec(Record):
    name: str
    title: str
    description: str
    params: type[Record]
    minimum: int = 1
    maximum: int = 1
    output: Literal["audio", "analysis"] = "audio"

    def describe(self):
        return dict(
            tool=self.name,
            usage=self.description,
            inputs=[self.minimum, self.maximum],
            output=self.output,
            params=self.params.model_json_schema(),
        )


class ToolCall(Record):
    tool: str
    inputs: list[str] = Field(min_length=1, max_length=12)
    params: dict = {}


class ToolResult(Record):
    outputs: dict[str, Artifact]
    message: str


class Plan(Record):
    steps: list[ToolCall] = Field(default_factory=list, max_length=10)
    reply: str = Field(default="", max_length=1200)
