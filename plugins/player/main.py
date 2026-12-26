"""标准播放策略。共享实现不依赖其他插件是否启用。"""

from pydantic import Field

from core.contracts import PlaybackCommand, Record, ToolResult, ToolSpec
from plugins._shared.sound import Player


def create_player(settings):
    return Player()


# 通过工具请求播放，不需要持有桌面窗口或读取其他会话。
class Start(Record):
    seconds: float = Field(default=0, ge=0)


TOOLS = [
    ToolSpec(
        name="player.listen",
        title="试听音频",
        description="仅在用户明确要求试听时播放一份音频，可指定起始秒数。不会生成文件。",
        params=Start,
        outputs={},
    ),
    ToolSpec(
        name="player.stop",
        title="停止试听",
        description="用户要求停止当前试听，不需要文件。",
        params=Record,
        minimum=0,
        maximum=0,
        accepts=[],
        outputs={},
    ),
]


def run(tool, inputs, params, folder, stop, settings):
    if tool == "player.stop":
        return ToolResult(outputs={}, playback=PlaybackCommand(action="stop"), message="已停止试听")
    if params.seconds >= inputs[0].metadata["duration_seconds"]:
        raise ValueError("起始时间应小于音频时长")
    return ToolResult(
        outputs={},
        playback=PlaybackCommand(action="play", seconds=params.seconds),
        message="已开始试听",
    )
