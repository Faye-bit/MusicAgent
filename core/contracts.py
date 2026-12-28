"""规划器和插件共用的约定。模型只能选择编号，磁盘路径由本地程序保管。"""

from contextvars import ContextVar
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
    id: str = Field(default_factory=uid, pattern=r"^[a-zA-Z0-9_-]+$")
    type: str = Field(pattern=r"^[a-z][a-z0-9_.-]*$")
    format: str = Field(pattern=r"^[a-zA-Z0-9_-]+$")
    name: str
    file_id: str | None = None
    content: dict | list | str | None = None
    role: str | None = None
    metadata: dict = {}
    source: list[str] = []

    @model_validator(mode="after")
    def check_storage(self):
        # 文件只能按编号寻址，小型文本和结构化结果可以直接随任务保存。
        if (self.file_id is None) == (self.content is None):
            raise ValueError("文件和内容必须二选一")
        if self.file_id is not None and self.file_id != self.id + "." + self.format:
            raise ValueError("文件编号与格式不匹配")
        if self.type == "audio" and (not self.file_id or self.format not in FORMATS):
            raise ValueError("音频需要使用支持的本地文件")
        if self.type == "text" and self.content is not None and not isinstance(self.content, str):
            raise ValueError("文本内容应为字符串")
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


class MusicPrompt(Record):
    """规划器只能描述听感，不负责选择服务地址、凭据或购买数量。"""

    prompt: str = Field(min_length=1, max_length=1024, pattern=r"\S")


class MusicModel(Record):
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    aliases: list[str] = []


class ToolSpec(Record):
    music: MusicModel | None = None
    name: str
    title: str
    description: str
    params: type[Record]
    minimum: int = 1
    maximum: int = 1
    # 旧工具继续使用 output；多输出工具为每份结果指定名称和类型。
    output: str = "audio"
    outputs: dict[str, str] | None = None
    accepts: list[str] = ["audio"]
    formats: list[str] = []
    # 只有作者明确承诺可重复调用，执行器才会处理临时错误。
    retry_safe: bool = False
    auto_targets: list[Literal["wav", "flac"]] = []

    @property
    def named(self):
        return self.outputs if self.outputs is not None else {self.output: self.output}

    @model_validator(mode="after")
    def validate_spec(self):
        if self.music and (
            self.minimum
            or self.maximum
            or self.accepts
            or self.named != {"audio": "audio"}
            or self.params is not MusicPrompt
            or self.retry_safe
            or self.auto_targets
        ):
            raise ValueError("纯音乐工具须仅接收文字描述，返回一份音频且禁止重发")
        if not 0 <= self.minimum <= self.maximum <= 12:
            raise ValueError("输入数量范围无效")
        if not all(k.isidentifier() for k in self.named):
            raise ValueError("输出名称无效")
        return self

    def declaration(self):
        """插件作者可直接导出这一份清单，避免手写两遍参数约束。"""
        return dict(
            self.describe(),
            title=self.title,
            retry_safe=self.retry_safe,
            auto_targets=self.auto_targets,
        )

    def describe(self):
        return dict(
            tool=self.name,
            usage=self.description,
            **({"music": self.music.model_dump()} if self.music else {}),
            inputs=[self.minimum, self.maximum],
            types=self.accepts,
            formats=self.formats,
            outputs=self.named,
            params=self.params.model_json_schema(),
        )


def instrumental(tool: str, model: str, name: str, aliases=()):
    """每个模型对应一个普通工具，仍由统一插件接口执行和校验。"""
    return ToolSpec(
        name=tool,
        title="生成纯音乐 · " + name,
        description="按 prompt 生成一首无人声纯音乐",
        params=MusicPrompt,
        minimum=0,
        maximum=0,
        accepts=[],
        music=MusicModel(id=model, name=name, aliases=list(aliases)),
    )


class ToolCall(Record):
    tool: str
    inputs: list[str] = Field(default_factory=list, max_length=12)
    params: dict = {}


class PlaybackCommand(Record):
    """工具只能控制本步骤已校验的音频。禁止让模型或工具指定任意本机路径。"""

    action: Literal["play", "stop"]
    seconds: float = Field(default=0, ge=0)


class ToolResult(Record):
    status: Literal["success", "error", "temporary", "unknown", "save_failed"] = "success"
    error: str = ""
    metadata: dict = {}
    request_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.:-]{1,160}$")
    playback: PlaybackCommand | None = None
    outputs: dict[str, Artifact] = {}
    message: str = ""

    @model_validator(mode="after")
    def check_result(self):
        if self.status == "success":
            if self.error:
                raise ValueError("成功结果不应包含错误")
        elif not self.error or self.outputs or self.playback:
            raise ValueError("失败时需要说明原因，不能同时返回成果或播放指令")
        return self


# 同步生成插件可在下载前先交回编号。回调只在当前调用期间有效，不修改旧插件入口。
generated = ContextVar("generated", default=None)


class StepError(ValueError):
    """只使用主程序提供的公开描述，插件抛出的原始异常不进入任务记录。"""

    def __init__(self, category, message):
        super().__init__(message)
        self.category = category


class TemporaryFailure(Exception):
    """插件确认操作未产生结果，可在满足安全条件时再试一次。"""


class Plan(Record):
    clarify: bool | None = None
    steps: list[ToolCall] = Field(default_factory=list, max_length=10)
    reply: str = Field(default="", max_length=1200)
