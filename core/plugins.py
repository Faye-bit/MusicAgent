"""只扫描清单。用户未信任第三方插件时，不导入其 Python 文件。"""

import importlib.util
import json
import re
from pathlib import Path

from pydantic import ValidationError

from .contracts import ToolResult, ToolSpec

ROOT = Path(__file__).resolve().parents[1]
BUILTINS = {"audio", "tempo"}


class Registry:
    def __init__(self, enabled, directory=ROOT / "plugins"):
        self.tools = {}
        self.entries = []
        for manifest in sorted(directory.glob("*/plugin.json")):
            key = manifest.parent.name
            active = enabled.get(key, key in BUILTINS)
            row = dict(id=key, name=key, enabled=active, version="—", error="", tools=[])
            self.entries.append(row)
            try:
                meta = json.loads(manifest.read_text())
                if (
                    not re.fullmatch("[a-z][a-z0-9_]*", key)
                    or meta["id"] != key
                    or meta["api"] != 1
                ):
                    raise ValueError("目录编号或接口版本不匹配")
                row.update(name=meta["name"], version=meta["version"])
                if meta["network"] or meta["paid"]:
                    raise ValueError("当前版本只允许本地免费工具")
                if not active:
                    continue
                spec = importlib.util.spec_from_file_location(key, manifest.with_name("main.py"))
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                # 所有工具检查完才一起登记，避免插件加载一半就出错。
                pending = {}
                for tool in module.TOOLS:
                    if (
                        not isinstance(tool, ToolSpec)
                        or not tool.name.startswith(key + ".")
                        or tool.name in pending
                        or not callable(module.run)
                    ):
                        raise ValueError("工具声明冲突或缺少入口")
                    pending[tool.name] = (tool, module.run, meta["version"])
                row["tools"] = [item[0].title for item in pending.values()]
                self.tools.update(pending)
            except ImportError as exc:
                row["error"] = f"缺少依赖 {exc.name}"
            except Exception as exc:
                row["error"] = str(exc) if isinstance(exc, ValueError) else "插件加载失败"

    def execute(self, call, refs, folder, stop):
        if call.tool not in self.tools:
            raise ValueError("所选工具不可用")
        spec, run, _ = self.tools[call.tool]
        if not spec.minimum <= len(call.inputs) <= spec.maximum:
            raise ValueError("输入文件数量不符合工具要求")
        inputs = [refs.get(key) for key in call.inputs]
        if any(not a or a.type != "audio" or not (folder / a.file_id).is_file() for a in inputs):
            raise ValueError("找不到对应音频，请重新添加文件")
        try:
            params = spec.params.model_validate(call.params)
        except ValidationError as exc:
            raise ValueError("请检查参数：" + str(exc.errors()[0]["loc"])) from None
        result = ToolResult.model_validate(run(call.tool, inputs, params, folder, stop))
        output = result.outputs.get(spec.output)
        if (
            not output
            or output.type != spec.output
            or len(result.outputs) != 1
            or (output.file_id and not (folder / output.file_id).is_file())
        ):
            raise ValueError("插件返回的结果与声明不一致")
        return result
