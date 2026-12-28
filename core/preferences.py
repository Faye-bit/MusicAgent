"""插件各自拥有独立配置。普通字段写入本地文件，密码只交给系统钥匙串。"""

import json
import math
import re
from threading import RLock
from typing import Literal

import httpx
from pydantic import Field, model_validator

from .contracts import Record
from .typespec import Extension


class SettingsRequired(Exception):
    """配置需要用户在设置页补充，不能通过对话或重新规划获取。"""


class Option(Record):
    key: str = Field(pattern="^[a-z][a-z0-9_]*$")
    label: str
    type: Literal["text", "password", "select", "number", "boolean", "url"]
    default: str | float | bool | None = None
    options: list[str] = []
    min: float | None = None
    max: float | None = None
    required: bool = False
    # 仅在指定选项下显示并校验字段。隐藏的密码不会交给插件。
    when: dict[str, str] = {}
    public_urls: dict[str, str] = {}
    free_options: list[str] = []

    def active(self, values):
        return all(values.get(k) == v for k, v in self.when.items())

    def check(self, value):
        if value is None or value == "":
            if self.required:
                raise ValueError("请填写" + self.label)
            return value
        if self.type == "number":
            if (
                type(value) not in (float, int)
                or not math.isfinite(value)
                or (
                    self.min is not None
                    and value < self.min
                    or self.max is not None
                    and value > self.max
                )
            ):
                raise ValueError(self.label + "超出范围")
        elif self.type == "boolean":
            if type(value) is not bool:
                raise ValueError("开关值无效")
        elif not isinstance(value, str) or len(value) > 4096 or not value.strip():
            raise ValueError(self.label + "无效")
        elif self.type == "select" and value not in self.options:
            raise ValueError("请选择" + self.label)
        elif self.type == "url":
            try:
                url = httpx.URL(value)
                local = url.host in ("localhost", "127.0.0.1", "::1")
                if (
                    not url.host
                    or not (url.scheme == "https" or local and url.scheme == "http")
                    or re.search(r"[?#@\\\s]", value)
                ):
                    raise ValueError
            except (ValueError, httpx.InvalidURL):
                raise ValueError("请填写 HTTPS 地址，本机回环地址可使用 HTTP") from None
        return value


class Manifest(Record):
    id: str = Field(pattern="^[a-z][a-z0-9_]*$")
    name: str
    version: str
    api: Literal[1, 2]
    network: bool
    paid: bool
    tools: list[dict] | None = None
    extensions: list[Extension] = []
    provider: str = ""
    upload: str = Field(default="", max_length=200)
    cost: str = "费用未知"
    settings: list[Option] = []
    custom: bool = False
    capabilities: list[Literal["tools", "settings", "playback", "player_ui"]] = []
    # 兼容旧清单。新插件应显式列出提供的能力。
    player: bool = False

    def billing(self, values):
        """只按生效的选项判断。公开地址也可能收费，必须在清单中明确标为免费。"""
        fields = [f for f in self.settings if f.active(values)]
        public = None
        paid = self.paid
        for field in fields:
            if field.public_urls:
                choice = values.get(field.key)
                if isinstance(choice, str):
                    public = field.public_urls.get(choice)
                    if public and choice in field.free_options:
                        paid = False
                break
        provider = "公开服务" if public else self.provider
        cost = self.cost if paid else "免费"
        # 更换音乐服务地址后，原厂报价不再适用。只传费用说明，不能把地址交给模型。
        if any(t.get("music") for t in self.tools or []) and any(
            f.type == "url" and values.get(f.key) != f.default for f in fields
        ):
            provider, cost, paid = "自定义音乐服务", "费用未知，请核对所填服务的价格", True
        return public, dict(provider=provider, paid=paid, cost=cost)

    @model_validator(mode="after")
    def validate_fields(self):
        if "capabilities" not in self.model_fields_set:
            self.capabilities = ["playback" if self.player else "tools"]
            if self.custom or self.settings:
                self.capabilities.append("settings")
        if not self.capabilities or len(set(self.capabilities)) != len(self.capabilities):
            raise ValueError("能力列表为空或重复")
        if (self.custom or self.settings) and "settings" not in self.capabilities:
            raise ValueError("配置字段需要声明设置能力")
        if self.upload and not self.network:
            raise ValueError("上传文件需要声明联网能力")
        if (self.network or self.paid) and (
            not self.provider.strip()
            or "playback" in self.capabilities
            or "tools" not in self.capabilities
        ):
            raise ValueError("联网或付费能力须声明服务商，仅用于工具")
        if len({o.key for o in self.settings}) != len(self.settings):
            raise ValueError("配置字段重复")
        for option in self.settings:
            if not set(option.free_options).issubset(option.public_urls):
                raise ValueError("免费选项必须对应清单中的公开服务")
            if option.public_urls and (
                not self.network
                or option.type != "select"
                or set(option.options) != set(option.public_urls)
                or any(not url.startswith("https://") for url in option.public_urls.values())
            ):
                raise ValueError("公开服务列表必须为联网插件的 HTTPS 地址选项")
            if option.type == "password" and option.default is not None:
                raise ValueError("密钥不能写入清单")
            if option.default is not None:
                option.check(option.default)
        return self


class Preferences:
    def __init__(self, base=None, vault=None):
        self.base = base
        self.vault = vault
        self.transient = {}
        self.lock = RLock()

    def _read(self, meta):
        path = self.base / (meta.id + ".json") if self.base else None
        raw = json.loads(path.read_text()) if path and path.exists() else {}
        # 兼容新增模式选择之前已经保存的端点，避免更新后意外切换上传对象。
        for f in meta.settings:
            if f.type == "url" and raw.get(f.key):
                for name, value in f.when.items():
                    raw.setdefault(name, value)
        return {f.key: raw.get(f.key, f.default) for f in meta.settings if f.type != "password"}

    def page(self, meta):
        with self.lock:
            return self._read(meta)

    def _account(self, meta, field, values):
        # 即使插件编号相同，改变服务地址也不能沿用旧地址的密码。
        endpoints = [values[f.key] for f in meta.settings if f.type == "url"]
        return ("MusicAgent Plugin " + meta.id, json.dumps([field.key, meta.provider, *endpoints]))

    def _secret(self, account):
        if account in self.transient:
            return self.transient[account]
        try:
            return self.vault.get_password(*account)
        except Exception:
            return None

    def snapshot(self, meta):
        """一次调用只读取一次配置，确认之后即使用户改了设置，本次请求也不会改变。"""
        with self.lock:
            values = self._read(meta)
            active = [f for f in meta.settings if f.active(values)]
            for f in active:
                if f.type == "password":
                    values[f.key] = self._secret(self._account(meta, f, values))
                f.check(values[f.key])
            return {f.key: values[f.key] for f in active}

    def save(self, meta, changes):
        with self.lock:
            current = self._read(meta)
            values = {k: changes.get(k, v) for k, v in current.items()}
            pending = {}
            for f in meta.settings:
                if not f.active(values):
                    if f.type != "password":
                        values[f.key] = current[f.key]
                    continue
                if f.type != "password":
                    f.check(values[f.key])
                    continue
                account = self._account(meta, f, values)
                secret = changes.get(f.key)
                if secret:
                    pending[account] = f.check(secret)
                elif f.required and not self._secret(account):
                    raise ValueError("请填写" + f.label)
            self.base.mkdir(exist_ok=True)
            path = self.base / (meta.id + ".json")
            temp = path.with_suffix(".tmp")
            temp.write_text(json.dumps(values, ensure_ascii=False))
            temp.replace(path)
            temporary = False
            for account, secret in pending.items():
                try:
                    self.vault.set_password(*account, secret)
                    self.transient.pop(account, None)
                except Exception:
                    self.transient[account] = secret
                    temporary = True
            return temporary
