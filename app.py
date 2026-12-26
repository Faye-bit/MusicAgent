"""macOS 桌面入口。只向前端暴露任务操作，不向前端返回已保存的密钥或文件路径。"""

import json
import os
import re
import shutil
import threading
from copy import copy
from pathlib import Path

import webview
from dotenv import dotenv_values
from keyring.backends.macOS import Keyring

from core.agent import Planner, process, service_base
from core.approval import Approval
from core.contracts import Artifact, inspect_audio, uid
from core.plugins import ROOT, Registry
from core.preferences import Preferences
from core.store import Store, Task

DATA = Path.home() / "Library/Application Support/MusicAgent"


# 用服务地址区分密钥，避免切换模型服务后误用原来的钥匙串条目。
SERVICE = "MusicAgent LLM"


class Desktop:
    def __init__(self, base=DATA, *, vault=None, config=None, profile_dir=None):
        self._db = Store(base)

        if config is None:
            config = {**dotenv_values(ROOT / ".env"), **os.environ}
        self._planner = Planner(config)
        self._profile = (profile_dir or base) / "model.json"
        # 环境中的密钥只属于原来的地址。界面选了别的服务时，即使钥匙串
        # 暂时不可用，也不能拿旧服务的密钥去请求新服务。
        try:
            self._planner.base = service_base(self._planner.base)
        except ValueError:
            self._planner.base, self._planner.key = "", None
        try:
            profile = json.loads(self._profile.read_text(encoding="utf-8"))
            endpoint = service_base(profile["base"])
            model = profile["model"].strip()
            if not model:
                raise ValueError
            if endpoint != self._planner.base:
                self._planner.key = None
            self._planner.base, self._planner.model = endpoint, model
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, AttributeError, TypeError):
            # 损坏的配置需要重新填写，避免静默改用另一家服务。
            self._planner.base, self._planner.model, self._planner.key = "", "", None
        self._vault = vault if vault is not None else Keyring()
        self._preferences = Preferences(base / "plugins", self._vault)
        self._registry = Registry(self._db.enabled(), preferences=self._preferences)
        self._approval = Approval()
        # 一个能力可以有多个实现。播放引擎与界面分别选择，旧版本的偏好仍然有效。
        self._selection_files = {
            "playback": base / "player.txt",
            "player_ui": base / "player-ui.txt",
        }
        self._selection = {}
        for kind, path in self._selection_files.items():
            choice = path.read_text().strip() if path.is_file() else ""
            self._selection[kind] = self._registry.resolve(kind, choice)
        self._key_source = "环境配置" if self._planner.key else "未配置"
        try:
            saved = self._planner.base and self._vault.get_password(SERVICE, self._planner.base)
        except Exception:
            # 钥匙串锁定时仍能打开应用、查看历史或重新输入临时密钥。
            saved = None
            if not self._planner.key:
                self._key_source = "无法读取钥匙串"
        if saved:
            self._planner.key = saved
            self._key_source = "macOS 钥匙串"
        self._lock = threading.Lock()
        self._active = ""
        self._stop = threading.Event()
        self._audio_lock = threading.Lock()
        self._player = None
        self._playing = ""
        self._draft = {}

    def save_model(self, address, model, value):
        """地址和模型名写入本地配置，密钥按完整基础地址单独保管。"""
        try:
            endpoint = service_base(address)
        except ValueError as exc:
            return {"error": str(exc)}
        model = model.strip()
        if not model or not model.isprintable():
            return {"error": "请输入模型名称"}
        with self._lock:
            same = endpoint == self._planner.base
            if not same and not value.strip():
                return {"error": "服务地址已更改，请填写该服务的 API Key"}
            key = self._planner.key if value == "" and same else value.strip()
            if not key or not re.fullmatch(r"[!-~]{1,1024}", key):
                return {"error": "请输入有效的 API Key，不能包含空格或换行。"}
            # 临时文件写完再替换，保存中断时保留上次的完整配置。
            temp = self._profile.with_suffix(".tmp")
            try:
                temp.write_text(json.dumps({"base": endpoint, "model": model}), encoding="utf-8")
                temp.replace(self._profile)
            except OSError:
                return {"error": "无法保存模型配置，请检查本地目录权限"}
            try:
                if value or self._key_source != "macOS 钥匙串":
                    self._vault.set_password(SERVICE, endpoint, key)
                persisted = True
            except Exception:
                persisted = False
            self._planner.base, self._planner.model, self._planner.key = endpoint, model, key
            self._key_source = "macOS 钥匙串" if persisted else "仅本次运行"
            return {"persisted": persisted}

    def info(self):
        return dict(
            model=self._planner.model,
            keySource=self._key_source,
            base=self._planner.base,
            configured=bool(self._planner.key),
            plugins=self._registry.entries,
            selection=dict(self._selection),
            playerHtml=self._registry.providers("player_ui").get(self._selection["player_ui"], ""),
            extendedImports=len(self._registry.imports()) > 3,
            settings=self._db.enabled(),
            sessions=self._db.sessions(),
        )

    def state(self, session):
        return dict(
            tasks=[t.model_dump() for t in self._db.history(session)],
            active=self._active,
            approval=self._approval.current,
        )

    def _folder(self, session):
        if not re.fullmatch("[a-f0-9]{16}", session):
            raise ValueError("会话编号不正确")
        folder = self._db.base / session
        folder.mkdir(exist_ok=True)
        return folder

    def decide(self, token, allow):
        self._approval.decide(token, allow)

    def plugin_page(self, key):
        # 不接受页面传入文件名；只从已启用插件的固定位置读取。
        meta = self._registry.manifests[key]
        html = self._registry.providers("settings")[key]
        return dict(
            fields=[f.model_dump() for f in meta.settings],
            values=self._preferences.page(meta),
            html=html,
        )

    def save_plugin(self, key, values):
        if key not in self._registry.providers("settings"):
            return {"error": "插件没有设置能力"}
        try:
            temporary = self._preferences.save(self._registry.manifests[key], values)
            return {"temporary": temporary}
        except ValueError as exc:
            return {"error": str(exc)}
        except Exception:
            return {"error": "未能保存插件设置"}

    def select_provider(self, kind, key):
        if kind not in self._selection_files or key not in self._registry.providers(kind):
            return "所选能力不可用"
        with self._audio_lock:
            if self._selection[kind] == key:
                return ""
            # 切换外观无需重启正在播放的引擎。
            if kind == "playback":
                self._stop_audio()
            self._selection_files[kind].write_text(key)
            self._selection[kind] = key
        return ""

    def toggle(self, key, enabled):
        if any(row["id"] == key for row in self._registry.entries):
            self._db.toggle(key, bool(enabled))

    def choose(self, session):
        formats = self._registry.imports()
        pattern = ";".join("*." + ext for ext in formats)
        selection = self._window.create_file_dialog(
            webview.FileDialog.OPEN,
            allow_multiple=True,
            file_types=(f"素材文件 ({pattern})",),
        )
        items = []
        folder = self._folder(session)
        for name in selection or []:
            source = Path(name)
            dest = folder / (uid() + source.suffix.lower())
            try:
                shutil.copyfile(source, dest)
                fmt = dest.suffix[1:]
                kind = formats[fmt]
                if kind == "audio":
                    artifact = inspect_audio(dest, source.name)
                else:
                    artifact = Artifact(
                        id=dest.stem, name=source.name, type=kind, format=fmt, file_id=dest.name
                    )
                self._draft[artifact.id] = (session, artifact)
                items.append(artifact.model_dump())
            except Exception:
                dest.unlink(missing_ok=True)
                return dict(items=items, error="无法读取部分素材，请检查文件格式")
        return dict(items=items)

    def discard(self, key):
        item = self._draft.pop(key, None)
        if item:
            (self._folder(item[0]) / item[1].file_id).unlink(missing_ok=True)

    def submit(self, session, prompt, ids):
        # 同一时间只执行一个任务，避免两次发送同时改写会话。
        with self._lock:
            if self._active:
                return "请等待当前任务完成"
            if not prompt.strip() or len(prompt) > 2000:
                return "请输入 1 至 2000 字的要求"
            folder = self._folder(session)
            history = self._db.history(session)
            known = {a.id for t in history for a in t.files}
            files = [
                self._draft[k][1] for k in ids if k in self._draft and self._draft[k][0] == session
            ]
            if set(ids) - known - {a.id for a in files}:
                return "找不到所选文件"
            task = Task(prompt=prompt.strip(), selected=ids, files=files)
            self._db.save(session, task)
            for a in files:
                self._draft.pop(a.id, None)
            # 当前任务及其可能的重新规划共用提交时的配置，之后的修改从下一次任务生效。
            planner = copy(self._planner)
            self._active = session
            self._stop.clear()

        def worker():
            try:
                process(
                    self._registry,
                    planner,
                    folder,
                    history + [task],
                    task,
                    lambda: self._db.save(session, task),
                    self._stop,
                    self._approval,
                    playback=lambda key, seconds: self.play(session, key, seconds),
                )
            finally:
                with self._lock:
                    self._active = ""

        threading.Thread(target=worker, daemon=True).start()
        return ""

    def cancel(self):
        self._stop.set()

    def _find(self, session, key):
        # 界面只能取回这个会话内已登记的文件，不能传任意本地路径。
        for t in self._db.history(session):
            for item in t.files:
                if item.id == key and item.file_id:
                    path = self._folder(session) / item.file_id
                    if path.is_file():
                        return path, item.name
        raise ValueError("音频已移除")

    def _stop_audio(self):
        if self._player:
            try:
                self._player.stop()
            finally:
                self._player = None
                self._playing = ""

    def playback(self):
        with self._audio_lock:
            if self._player:
                seconds = self._player.position()
                if seconds is not None:
                    return dict(id=self._playing, seconds=seconds)
                self._stop_audio()
            return dict(id="", seconds=0)

    def play(self, session, key, seconds=0):
        # 桌面只知道播放器协议。换播放器不需要改动播放按钮或进度条。
        with self._audio_lock:
            if (
                key
                and key == self._playing
                and self._player
                and self._player.position() is not None
            ):
                self._player.seek(seconds)
                return
            self._stop_audio()
            if key:
                if not self._selection["player_ui"]:
                    raise ValueError("请先启用播放界面")
                path, _ = self._find(session, key)
                provider = self._registry.loaded.get(self._selection["playback"])
                if provider is None:
                    raise ValueError("请先启用播放引擎")
                try:
                    settings = self._preferences.snapshot(provider.manifest)
                    self._player = provider.capabilities["playback"](settings)
                    self._player.start(path, seconds)
                    self._playing = key
                except Exception:
                    self._stop_audio()
                    raise ValueError("播放器启动失败，请检查设置或切换播放引擎") from None

    def export(self, session, key):
        path, name = self._find(session, key)
        choice = self._window.create_file_dialog(webview.FileDialog.SAVE, save_filename=name)
        if choice:
            dest = Path(choice if isinstance(choice, str) else choice[0])
            if dest.suffix.lower() != path.suffix:
                return "请保留文件扩展名 " + path.suffix
            if dest.resolve().is_relative_to(self._db.base.resolve()):
                return "请选择工作空间以外的位置"
            shutil.copyfile(path, dest)
            return "已保存到 " + dest.name
        return ""

    def _close(self):
        self.cancel()
        self.play("", "")
        for key in list(self._draft):
            self.discard(key)


def create(api):
    page = ROOT / "ui/dist/index.html"
    if not page.exists():
        raise SystemExit("请先运行 npm --prefix ui run build")
    window = webview.create_window(
        "MusicAgent",
        html=page.read_text(),
        js_api=api,
        width=1160,
        height=780,
        min_size=(900, 640),
        text_select=True,
        background_color="#FAFAFC",
    )
    api._window = window
    window.events.closed += api._close
    return window


if __name__ == "__main__":
    create(Desktop())
    webview.start()
