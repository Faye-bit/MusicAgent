"""统一发现工具、设置页与播放器。未启用的插件只读取清单。"""

import importlib.util
import json
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from .approval import Declined, Uncertain
from .contracts import ToolResult, ToolSpec, inspect_audio
from .preferences import Manifest, Preferences, SettingsRequired

ROOT = Path(__file__).resolve().parents[1]


@dataclass
class Plugin:
    """插件编号是唯一身份。所有能力一起加载、一起停用，共享一份配置。"""

    manifest: Manifest
    capabilities: dict


class Registry:
    def __init__(self, enabled, directory=ROOT / "plugins", preferences=None):
        self.loaded = {}
        self.entries = []
        self.directory = directory
        self.preferences = preferences or Preferences()
        # 默认启用名单由发行包维护，不能让新插件自行声明为受信任。
        defaults = (
            json.loads((ROOT / "plugins/defaults.json").read_text())
            if directory == ROOT / "plugins"
            else {}
        )
        self.preferred = defaults.get("preferred", {})
        for manifest in sorted(directory.glob("*/plugin.json")):
            key = manifest.parent.name
            active = enabled.get(key, key in defaults.get("enabled", []))
            row = dict(
                id=key, name=key, enabled=active, version="—", error="", tools=[], capabilities=[]
            )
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
                    capabilities=meta.capabilities,
                )
                if not active:
                    continue
                plugin = self._load(meta, manifest.parent)
                row["capabilities"] = list(plugin.capabilities)
                row["tools"] = [
                    item[0].title for item in plugin.capabilities.get("tools", {}).values()
                ]
                self.loaded[key] = plugin
            except ImportError as exc:
                row["error"] = f"缺少依赖 {exc.name}"
            except Exception as exc:
                row["error"] = str(exc) if type(exc) is ValueError else "清单或插件入口无效"
        # 工具调用使用按名称构建的索引，启停与设置仍只认插件编号。
        self.tools = {
            name: item for group in self.providers("tools").values() for name, item in group.items()
        }

    @staticmethod
    def _load(meta, folder):
        caps = {}
        if "tools" in meta.capabilities or "playback" in meta.capabilities:
            spec = importlib.util.spec_from_file_location(meta.id, folder / "main.py")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            # 旧版允许播放器顺便提供工具。显式声明时只接受列出的能力。
            legacy = "capabilities" not in meta.model_fields_set
            if "tools" in meta.capabilities or (legacy and getattr(module, "TOOLS", None)):
                tools = {}
                for tool in getattr(module, "TOOLS", []):
                    if (
                        not isinstance(tool, ToolSpec)
                        or not tool.name.startswith(meta.id + ".")
                        or tool.name in tools
                        or not callable(getattr(module, "run", None))
                    ):
                        raise ValueError("工具声明冲突或缺少入口")
                    tools[tool.name] = (tool, module.run, meta.version)
                if not tools:
                    raise ValueError("没有声明可用工具")
                caps["tools"] = tools
            if "playback" in meta.capabilities:
                if not callable(getattr(module, "create_player", None)):
                    raise ValueError("缺少播放器入口")
                caps["playback"] = module.create_player
        # 纯界面插件无需 Python 入口，页面内容只从插件目录的固定文件读取。
        for kind, filename in [("settings", "settings.html"), ("player_ui", "player.html")]:
            if kind not in meta.capabilities:
                continue
            if kind == "settings" and not meta.custom:
                caps[kind] = ""
                continue
            path = folder / filename
            if not path.is_file() or path.is_symlink() or not (html := path.read_text().strip()):
                raise ValueError("缺少有效的 " + filename)
            caps[kind] = html
        return Plugin(meta, caps)

    @property
    def manifests(self):
        return {key: p.manifest for key, p in self.loaded.items()}

    def providers(self, kind):
        return {
            key: p.capabilities[kind] for key, p in self.loaded.items() if kind in p.capabilities
        }

    def resolve(self, kind, requested):
        """先尊重用户选择，再找发行包推荐项，最后按目录顺序取首个可用项。"""
        candidates = self.providers(kind)
        for key in (requested, self.preferred.get(kind)):
            if key in candidates:
                return key
        return next(iter(candidates), "")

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

    def execute(self, call, refs, folder, stop, authorize=None, playback=None):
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
            # 只有同时声明播放和工具能力的本地插件，才可请求桌面执行播放动作。
            command = result.playback
            if command:
                if "playback" not in meta.capabilities or not playback:
                    raise ValueError("当前环境不支持控制播放")
                if stop.is_set():
                    raise InterruptedError
                key = ""
                if command.action == "play":
                    if len(inputs) != 1 or inputs[0].type != "audio":
                        raise ValueError("请指定一份音频")
                    key = inputs[0].id
                playback(key, command.seconds)
            return result
        except Exception as exc:
            if meta.paid:
                raise Uncertain from None
            if isinstance(exc, InterruptedError):
                raise
            if meta.network or meta.settings and any(f.type == "password" for f in meta.settings):
                raise ValueError("插件执行失败，请检查插件配置和服务状态") from None
            raise
