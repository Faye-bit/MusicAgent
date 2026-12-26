"""默认关闭的教学插件。只发送已确认的文字，不传音频，不自动重发。"""

import httpx
from pydantic import Field

from core.contracts import Artifact, Record, ToolResult, ToolSpec


class Request(Record):
    text: str = Field(min_length=1, max_length=1000)


TOOLS = [
    ToolSpec(
        name="remote_demo.analyze",
        title="远程文本分析",
        description="仅在用户明确要求远程文本分析时使用，把需分析的文字放在 text 参数中",
        params=Request,
        minimum=0,
        maximum=0,
        accepts=[],
        outputs={"summary": "text", "details": "analysis"},
    )
]


def run(tool, inputs, params, folder, stop, settings):
    # 不将密钥塞进模型参数或 URL。只接受一次响应，网络异常交由主程序标为待核实。
    response = httpx.post(
        settings["endpoint"],
        json={"text": params.text, "mode": settings["mode"]},
        headers={"Authorization": "Bearer " + settings["token"]},
        timeout=15,
        follow_redirects=False,
    )
    response.raise_for_status()
    data = response.json()
    return ToolResult(
        outputs={
            "summary": Artifact(type="text", format="txt", name="摘要", content=data["summary"]),
            "details": Artifact(
                type="analysis", format="json", name="分析结果", content=data["details"]
            ),
        },
        message="远程文本分析完成",
    )
