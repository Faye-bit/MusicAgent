"""统一发现工具、设置页与播放器。未启用的插件只读取清单。"""

import importlib.util
import json
import re
from dataclasses import dataclass
from pathlib import Path

import httpx
import soundfile as sf
from pydantic import ValidationError

from .approval import Declined, PaidFailure, SaveFailed, Uncertain
from .contracts import (
    MusicModel,
    StepError,
    TemporaryFailure,
    ToolCall,
    ToolResult,
    ToolSpec,
    generated,
    inspect_audio,
)
from .preferences import Manifest, Preferences, SettingsRequired
from .typespec import BUILTINS

ROOT = Path(__file__).resolve().parents[1]


@dataclass
class Plugin:
    """插件编号是唯一身份。所有能力一起加载、一起停用，共享一份配置。"""

    manifest: Manifest
    capabilities: dict


class Registry:
    def __init__(self, enabled, directory=ROOT / "plugins", preferences=None, trusted=None):
        self.loaded = {}
        self.types = {}
        self.music_catalog = {}
        self._entries = []
        self._catalog = {}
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
            self._entries.append(row)
            try:
                meta = Manifest.model_validate_json(manifest.read_text())
                if meta.id != key:
                    raise ValueError("插件编号必须和目录一致")
                self._catalog[key] = meta
                row.update(
                    name=meta.name,
                    version=meta.version,
                    network=meta.network,
                    paid=meta.paid,
                    capabilities=meta.capabilities,
                )
                # 信任由应用记录，插件不能在自己的清单中绕过确认。旧开关不代表已确认。
                external = key not in defaults.get("enabled", [])
                needs = external and trusted is not None and trusted.get(key) != meta.version
                row.update(
                    needsTrust=needs,
                    upload=meta.upload,
                    permissions=[f.label for f in meta.settings if f.type == "password"],
                )
                if needs:
                    row["enabled"] = active = False
                # 保留已停用模型的公开名称。用户点名它时不能改用默认付费服务。
                for entry in meta.tools or []:
                    if entry.get("music") and str(entry.get("tool", "")).startswith(key + "."):
                        self.music_catalog[entry["tool"]] = MusicModel.model_validate(
                            entry["music"]
                        )
                if not active:
                    continue
                plugin = self._load(meta, manifest.parent)
                row["capabilities"] = list(plugin.capabilities)
                row["tools"] = [
                    item[0].title for item in plugin.capabilities.get("tools", {}).values()
                ]
                # 先全部检查，再一起登记，防止坏清单留下半个可用插件。
                schemas = {}
                for ext in meta.extensions:
                    if ext.name in schemas:
                        raise ValueError("扩展类型编号重复")
                    schemas[ext.name] = ext.compile(key)
                self.types.update(schemas)
                self.loaded[key] = plugin
            except ImportError as exc:
                row["error"] = f"缺少依赖 {exc.name}"
            except Exception as exc:
                row["error"] = str(exc) if type(exc) is ValueError else "清单或插件入口无效"
        # 等所有目录扫描完再检查跨插件依赖。撤销一个提供方后再次检查消费者。
        while True:
            for key, plugin in list(self.loaded.items()):
                specs = plugin.capabilities.get("tools", {}).values()
                required = {
                    k for spec, _, _ in specs for k in [*spec.accepts, *spec.named.values()]
                }
                missing = required - BUILTINS - self.types.keys()
                if missing:
                    for ext in plugin.manifest.extensions:
                        del self.types[ext.name]
                    del self.loaded[key]
                    next(r for r in self._entries if r["id"] == key)["error"] = (
                        "缺少扩展类型：" + ", ".join(sorted(missing))
                    )
                    break
            else:
                break
        # 工具调用使用按名称构建的索引，启停与设置仍只认插件编号。
        self.tools = {
            name: item for group in self.providers("tools").values() for name, item in group.items()
        }

    @property
    def music_models(self):
        # 用完整工具名区分不同服务商提供的同名模型。
        return {key: spec.music for key, (spec, _, _) in self.tools.items() if spec.music}

    def choose_music(self, default, messages):
        """较晚的补充回答优先。名称冲突或已停用时，宁可追问也不代用户换服务。"""
        for text in reversed(messages):
            matches = []
            for key, model in self.music_catalog.items():
                for alias in (model.name, model.id, key, *model.aliases):
                    if not alias:
                        continue
                    name = re.escape(alias).replace(r"\ ", r"\s*")
                    for hit in re.finditer(
                        r"(?<![a-z0-9])" + name + r"(?![a-z0-9]|[.]\d)", text, re.I
                    ):
                        # 完整型号优先于系列名，避免把未接入的版本当成默认版本。
                        suffix = text[hit.end() :]
                        unknown = re.match(r"\s*[- ]?v?\d", suffix, re.I)
                        matches.append((hit.start(), hit.end(), "" if unknown else key))
            if matches:
                exact = {
                    key
                    for start, end, key in matches
                    if not any(
                        a <= start and end <= b and b - a > end - start for a, b, _ in matches
                    )
                }
                if len(exact) == 1:
                    key = exact.pop()
                    return key if key in self.music_models else ""
                return ""
        return default if default in self.music_models else ""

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
        if any(s.music for s, _, _ in caps.get("tools", {}).values()):
            if not meta.tools or not meta.network:
                raise ValueError("远程音乐生成必须在清单声明模型和联网行为")
        if meta.tools is not None:
            actual = [s.declaration() for s, _, _ in caps.get("tools", {}).values()]
            if meta.tools != actual:
                raise ValueError("清单中的工具、参数或输入输出与入口不一致")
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

    def _billing(self, meta):
        # 列表和规划阶段不读钥匙串。配置文件损坏也不能让其他插件无法使用。
        try:
            values = self.preferences.page(meta) if meta.settings else {}
            return meta.billing(values)[1]
        except (OSError, ValueError, AttributeError):
            return dict(provider=meta.provider, paid=meta.paid, cost="费用未知")

    @property
    def entries(self):
        # 停用的插件只读清单和普通选项，不加载插件代码。
        return [
            dict(row, **self._billing(self._catalog[row["id"]]))
            if row["id"] in self._catalog
            else row.copy()
            for row in self._entries
        ]

    def describe(self):
        result = []
        fees = {}
        for spec, _, _ in self.tools.values():
            meta = self.manifests[spec.name.split(".")[0]]
            if meta.id not in fees:
                fees[meta.id] = self._billing(meta)
            result.append(dict(spec.describe(), network=meta.network, **fees[meta.id]))
        return result

    def check_type(self, item):
        if item.type in BUILTINS:
            return
        validator = self.types.get(item.type)
        # 文件型扩展校验随文件传递的元数据，内容型扩展校验实际内容。
        value = item.metadata if item.file_id else item.content
        if validator is None or not validator.is_valid(value):
            raise ValueError("扩展数据不符合声明：" + item.type)

    def conversion(self, item, target, folder):
        """仅放行已知可保持精度的本地一步转换。没有合适工具时沿用原校验错误。"""
        if (
            item.type != "audio"
            or item.type not in target.accepts
            or not target.formats
            or item.format in target.formats
            or target.auto_targets
        ):
            return None
        info = sf.info(folder / item.file_id)
        for fmt in ("wav", "flac"):
            if fmt not in target.formats:
                continue
            if fmt == "flac" and info.subtype not in ("PCM_16", "PCM_24"):
                continue
            for spec, _, _ in self.tools.values():
                meta = self.manifests[spec.name.split(".")[0]]
                if (
                    fmt in spec.auto_targets
                    and not meta.network
                    and not meta.paid
                    and "audio" in spec.accepts
                    and spec.named == {"audio": "audio"}
                    and (not spec.formats or item.format in spec.formats)
                ):
                    return ToolCall(tool=spec.name, inputs=[item.id], params={"format": fmt})
        return None

    @staticmethod
    def check_conversion(folder, original, converted, expected):
        """检查真实文件属性，不能只相信插件给出的扩展名。"""
        before = sf.info(folder / original.file_id)
        after = sf.info(folder / converted.file_id)
        bits = {"PCM_U8": 8, "PCM_S8": 8, "PCM_16": 16, "PCM_24": 24, "PCM_32": 32}
        if (
            converted.format != expected
            or before.samplerate != after.samplerate
            or before.channels != after.channels
            or (original.format != "mp3" and before.frames != after.frames)
            or bits.get(after.subtype, 0) < bits.get(before.subtype, 32)
        ):
            raise ValueError("自动转换未保留音频格式要求、声道、采样率或精度")

    def validate_inputs(self, call, refs, folder):
        if call.tool not in self.tools:
            raise ValueError("所选工具不可用")
        spec = self.tools[call.tool][0]
        if not spec.minimum <= len(call.inputs) <= spec.maximum:
            raise ValueError("输入文件数量不符合工具要求")
        inputs = [refs.get(key) for key in call.inputs]
        for item in inputs:
            if not item or item.type not in spec.accepts:
                raise ValueError("输入不存在或类型不匹配")
            self.check_type(item)
            if spec.formats and item.format not in spec.formats:
                raise ValueError("需要先转换为以下格式：" + ", ".join(spec.formats))
            if item.file_id and not (folder / item.file_id).is_file():
                raise ValueError("找不到对应文件")
        try:
            params = spec.params.model_validate(call.params)
        except ValidationError as exc:
            raise ValueError("请检查参数：" + str(exc.errors()[0]["loc"])) from None
        return inputs, params

    def execute(self, call, refs, folder, stop, authorize=None, playback=None, receipt=None):
        inputs, params = self.validate_inputs(call, refs, folder)
        spec, run, _ = self.tools[call.tool]
        meta = self.manifests[call.tool.split(".")[0]]
        try:
            settings = self.preferences.snapshot(meta)
        except (ValueError, OSError):
            raise SettingsRequired(
                f"请到「插件管理」中打开「{meta.name}」的设置，检查必填项。"
            ) from None
        # 弹窗只展示本次输入和非秘密参数。密钥不交给规划器、不写入步骤日志。
        # 同一插件可选匿名公共服务或用户自己的计费端点。弹窗必须对应本次实际目的地。
        fields = [f for f in meta.settings if f.key in settings]
        public, fee = meta.billing(settings)
        paid = fee["paid"]
        if meta.network or paid:
            details = dict(
                plugin=meta.name,
                tool=call.tool,
                **fee,
                upload=meta.upload,
                endpoints=[public]
                if public
                else [settings[f.key] for f in fields if f.type == "url"],
                network=meta.network,
                inputs=[{"name": a.name, "id": a.id, "type": a.type} for a in inputs],
                params=params.model_dump(mode="json"),
                options={
                    f.label: settings[f.key] for f in fields if f.type not in ("url", "password")
                },
            )
            if spec.music:
                details["options"].update(
                    {"模型": spec.music.name, "模型编号": spec.music.id, "生成数量": 1}
                )
            if authorize is None or not authorize(details):
                raise Declined
        if stop.is_set():
            raise InterruptedError
        phase = "插件执行异常"
        secrets = [settings[f.key] for f in fields if f.type == "password" and settings[f.key]]

        def report(key):
            if receipt and spec.music:
                # 下载前只登记安全的短编号，不存下载链接或服务响应正文。
                valid = isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", key)
                receipt(key if valid and not any(v in key for v in secrets) else None, True)

        try:
            # 保留第一版五参数入口；第二版增加独立配置快照。
            args = (call.tool, inputs, params, folder, stop)
            if public:
                settings["public_url"] = public
            token = generated.set(report)
            try:
                raw = run(*args, settings) if meta.api == 2 else run(*args)
            finally:
                generated.reset(token)
            phase = "输出不合规"
            result = ToolResult.model_validate(raw)
            # 防止服务将密钥原样回显到摘要、元数据或结构化输出。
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
            # 先登记已知的服务商编号，后续输出校验失败时仍能核对账单。
            if receipt and result.request_id:
                receipt(result.request_id)
            if result.status == "save_failed" and spec.music:
                raise SaveFailed
            if paid and result.status == "error":
                raise PaidFailure("请求失败，请检查服务地址、密钥、模型开通状态和额度")
            if result.status != "success":
                if result.status == "temporary" and spec.retry_safe and not paid:
                    raise TemporaryFailure
                phase = (
                    "网络故障" if result.status == "unknown" and meta.network else "插件执行异常"
                )
                raise ValueError(result.error)
            if set(result.outputs) != set(spec.named):
                raise ValueError("输出名称与工具声明不一致")
            used = {a.id for a in refs.values()}
            for name, a in result.outputs.items():
                if a.type != spec.named[name] or a.id in used:
                    raise ValueError("输出类型不匹配或编号重复")
                self.check_type(a)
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
            if isinstance(exc, SaveFailed) and spec.music:
                raise
            if isinstance(exc, PaidFailure):
                raise PaidFailure("请求失败，请检查服务地址、密钥、模型开通状态和额度") from None
            if isinstance(exc, (httpx.HTTPError, ConnectionError, TimeoutError)):
                phase = "网络故障"
            if paid:
                raise Uncertain(phase) from None
            if isinstance(exc, TemporaryFailure) and spec.retry_safe:
                raise TemporaryFailure from None
            if isinstance(exc, InterruptedError) and stop.is_set():
                raise
            reasons = {
                "输出不合规": "插件输出或扩展数据不符合声明",
                "插件执行异常": "插件执行失败，请检查输入和插件配置",
                "网络故障": "无法连接服务或请求超时",
            }
            raise StepError(phase, reasons[phase]) from None
