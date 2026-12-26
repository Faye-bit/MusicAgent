"""统一发现工具、设置页与播放器。未启用的插件只读取清单。"""

import importlib.util
import json
from pathlib import Path

from pydantic import ValidationError

from .approval import Declined, Uncertain
from .contracts import ToolResult, ToolSpec, inspect_audio
from .preferences import Manifest, Preferences, SettingsRequired

ROOT = Path(__file__).resolve().parents[1]
BUILTINS = {"audio", "tempo", "player", "loop_player"}


class Registry:
    def __init__(self, enabled, directory=ROOT / "plugins", preferences=None):
        self.tools = {}
        self.players = {}
        self.entries = []
        self.manifests = {}
        self.directory = directory
        self.preferences = preferences or Preferences()
        for manifest in sorted(directory.glob("*/plugin.json")):
            key = manifest.parent.name
            active = key == "player" or enabled.get(key, key in BUILTINS)
            row = dict(id=key, name=key, enabled=active, version="—", error="", tools=[])
            self.entries.append(row)
            try:
                meta = Manifest.model_validate_json(manifest.read_text())
                if meta.id != key:
                    raise ValueError("插件编号必须和目录一致")
                row.update(
                    name=meta.name,
                    version=meta.version,
                    network=meta.network,
                    paid=meta.paid,
                    player=meta.player,
                    configurable=bool(meta.settings or meta.custom),
                )
                if not active:
                    continue
                if meta.custom and not manifest.with_name("settings.html").is_file():
                    raise ValueError("找不到设置页面")
                spec = importlib.util.spec_from_file_location(key, manifest.with_name("main.py"))
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                pending = {}
                for tool in getattr(module, "TOOLS", []):
                    if (
                        not isinstance(tool, ToolSpec)
                        or not tool.name.startswith(key + ".")
                        or tool.name in pending
                        or not callable(module.run)
                    ):
                        raise ValueError("工具声明冲突或缺少入口")
                    pending[tool.name] = (tool, module.run, meta.version)
                if meta.player:
                    if not callable(getattr(module, "create_player", None)):
                        raise ValueError("缺少播放器入口")
                    self.players[key] = module.create_player
                elif not pending:
                    raise ValueError("没有声明可用工具")
                # 检查全部通过后才登记，避免加载失败时留下半个插件。
                self.manifests[key] = meta
                row["tools"] = [item[0].title for item in pending.values()]
                self.tools.update(pending)
            except ImportError as exc:
                row["error"] = f"缺少依赖 {exc.name}"
            except Exception as exc:
                row["error"] = str(exc) if type(exc) is ValueError else "清单或插件入口无效"

    def imports(self):
        # 用户只能选择已启用工具能接收的格式。自定义类型声明扩展名后也能导入。
        formats = {"wav": "audio", "mp3": "audio", "flac": "audio"}
        common = {
            "text": ["txt"],
            "midi": ["mid", "midi"],
            "score": ["musicxml", "mxl", "abc"],
            "document": ["pdf"],
            "image": ["png", "jpg", "jpeg"],
            "analysis": ["json"],
        }
        for spec, _, _ in self.tools.values():
            for kind in spec.accepts:
                if kind == "audio":
                    continue
                for ext in spec.formats or common.get(kind, []):
                    if ext.isascii() and ext.isalnum() and len(ext) <= 20:
                        formats.setdefault(ext, kind)
        return formats

    def describe(self):
        result = []
        for spec, _, _ in self.tools.values():
            meta = self.manifests[spec.name.split(".")[0]]
            result.append(dict(spec.describe(), network=meta.network, paid=meta.paid))
        return result

    def execute(self, call, refs, folder, stop, authorize=None):
        if call.tool not in self.tools:
            raise ValueError("所选工具不可用")
        spec, run, _ = self.tools[call.tool]
        meta = self.manifests[call.tool.split(".")[0]]
        if not spec.minimum <= len(call.inputs) <= spec.maximum:
            raise ValueError("输入文件数量不符合工具要求")
        inputs = [refs.get(key) for key in call.inputs]
        for item in inputs:
            if not item or item.type not in spec.accepts:
                raise ValueError("输入不存在或类型不匹配")
            if spec.formats and item.format not in spec.formats:
                raise ValueError("需要先转换为以下格式：" + ", ".join(spec.formats))
            if item.file_id and not (folder / item.file_id).is_file():
                raise ValueError("找不到对应文件")
        try:
            params = spec.params.model_validate(call.params)
        except ValidationError as exc:
            raise ValueError("请检查参数：" + str(exc.errors()[0]["loc"])) from None
        try:
            settings = self.preferences.snapshot(meta)
        except (ValueError, OSError):
            raise SettingsRequired(
                f"请到「插件管理」中打开「{meta.name}」的设置，检查必填项。"
            ) from None
        # 弹窗只展示本次输入和非秘密参数。密钥不交给规划器、不写入步骤日志。
        if meta.network or meta.paid:
            details = dict(
                plugin=meta.name,
                tool=call.tool,
                provider=meta.provider,
                endpoints=[settings[f.key] for f in meta.settings if f.type == "url"],
                network=meta.network,
                paid=meta.paid,
                cost=meta.cost if meta.paid else "免费",
                inputs=[{"name": a.name, "id": a.id, "type": a.type} for a in inputs],
                params=params.model_dump(mode="json"),
                options={
                    f.label: settings[f.key]
                    for f in meta.settings
                    if f.type not in ("url", "password")
                },
            )
            if authorize is None or not authorize(details):
                raise Declined
        if stop.is_set():
            raise InterruptedError
        try:
            # 保留第一版五参数入口；第二版增加独立配置快照。
            args = (call.tool, inputs, params, folder, stop)
            raw = run(*args, settings) if meta.api == 2 else run(*args)
            result = ToolResult.model_validate(raw)
            # 防止服务将密钥原样回显到摘要、元数据或结构化输出。
            secrets = [
                settings[f.key] for f in meta.settings if f.type == "password" and settings[f.key]
            ]
            if secrets:
                encoded = result.model_dump_json()
                if any(
                    json.dumps(secret, ensure_ascii=False) in encoded
                    or (
                        len(secret) >= 6 and json.dumps(secret, ensure_ascii=False)[1:-1] in encoded
                    )
                    for secret in secrets
                ):
                    raise ValueError("返回内容包含敏感配置")
            if set(result.outputs) != set(spec.named):
                raise ValueError("输出名称与工具声明不一致")
            used = {a.id for a in refs.values()}
            for name, a in result.outputs.items():
                if a.type != spec.named[name] or a.id in used:
                    raise ValueError("输出类型不匹配或编号重复")
                used.add(a.id)
                if a.file_id:
                    path = folder / a.file_id
                    if not path.is_file() or path.is_symlink():
                        raise ValueError("输出文件无效")
                    if a.type == "audio":
                        a.metadata.update(inspect_audio(path, a.name).metadata)
            return result
        except Exception as exc:
            if meta.paid:
                raise Uncertain from None
            if isinstance(exc, InterruptedError):
                raise
            if meta.network or meta.settings and any(f.type == "password" for f in meta.settings):
                raise ValueError("插件执行失败，请检查插件配置和服务状态") from None
            raise
