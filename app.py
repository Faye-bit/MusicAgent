"""macOS 桌面入口。只向前端暴露任务操作，不向前端返回已保存的密钥或文件路径。"""

import json
import os
import re
import shutil
import sqlite3
import threading
from collections import deque
from copy import copy
from pathlib import Path
from tempfile import NamedTemporaryFile

import AppKit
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
        self._registry = Registry(
            self._db.enabled(),
            preferences=self._preferences,
            trusted=dict(self._db.query("SELECT plugin,version FROM trusted")),
        )
        for row in self._registry._entries:
            if row.get("needsTrust") and self._db.enabled().get(row["id"]):
                self._db.toggle(row["id"], False)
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
        # 付费服务不能像播放器一样自动换一家。保存的选项失效时等待用户重新选择。
        self._music_file = base / "music-model.txt"
        chosen = (
            self._music_file.read_text().strip()
            if self._music_file.exists()
            else self._registry.preferred.get("music", "")
        )
        self._music = chosen if chosen in self._registry.music_models else ""
        # 兼容旧版本中已关闭、但仍保留为默认的音乐服务。
        if chosen and not self._music:
            self._music_file.write_text("")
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
        self._lock = threading.RLock()
        self._active = ""
        self._active_id = ""
        self._queue = deque()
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

    def _available(self):
        # 关闭立即影响新操作，打开未加载的插件仍需重启。这里不导入或卸载任何代码。
        switches = self._db.enabled()
        return {key for key in self._registry.loaded if switches.get(key, True)}

    def info(self):
        available = self._available()
        return dict(
            model=self._planner.model,
            keySource=self._key_source,
            base=self._planner.base,
            configured=bool(self._planner.key),
            plugins=self._registry.entries,
            selection=dict(self._selection),
            musicDefault=self._music,
            musicModels=[
                dict(
                    key=key,
                    name=model.name,
                    provider=self._registry.manifests[key.split(".")[0]].name,
                )
                for key, model in self._registry.music_models.items()
                if key.split(".")[0] in available
            ],
            playerHtml=self._registry.providers("player_ui").get(self._selection["player_ui"], ""),
            extendedImports=len(self._registry.imports()) > 3,
            settings=self._db.enabled(),
            sessions=self._db.sessions(),
        )

    def state(self, session):
        return dict(
            tasks=[t.model_dump() for t in self._db.history(session)],
            active=self._active,
            activeId=self._active_id,
            approval=self._approval.current,
        )

    def _folder(self, session):
        if not re.fullmatch("[a-f0-9]{16}", session):
            raise ValueError("会话编号不正确")
        folder = self._db.base / session
        if folder.is_symlink():
            raise OSError
        folder.mkdir(exist_ok=True)
        return folder

    def decide(self, token, allow):
        self._approval.decide(token, allow)

    def _players(self, kind, exclude=None):
        available = self._available()
        return [
            key for key in self._registry.providers(kind) if key in available and key != exclude
        ]

    def _models(self, key):
        return {
            tool: model.name
            for tool, model in self._registry.music_models.items()
            if tool.startswith(key + ".")
        }

    def _model_file(self, key):
        # 即使该服务不是全局默认，也记住用户在它内部选中的型号。
        return self._db.base / ("music-" + key + ".choice")

    def plugin_page(self, key):
        if key not in self._available():
            raise ValueError("插件尚未启用")
        meta = self._registry.manifests[key]
        defaults = {
            kind: selected == key
            for kind, selected in self._selection.items()
            if key in self._registry.providers(kind)
        }
        # 没有替代者时保留当前播放器。关闭插件本身仍可停用该能力。
        fixed = [
            kind for kind, active in defaults.items() if active and not self._players(kind, key)
        ]
        models = self._models(key)
        model = ""
        if models:
            defaults["music"] = self._music in models
            path = self._model_file(key)
            previous = path.read_text() if path.exists() else ""
            model = self._music if defaults["music"] else previous
            if model not in models:
                model = next(iter(models))
        return dict(
            fields=[f.model_dump() for f in meta.settings],
            values=self._preferences.page(meta),
            html=self._registry.providers("settings").get(key, ""),
            defaults=defaults,
            fixed=fixed,
            models=models,
            model=model,
        )

    def save_plugin(self, key, values, defaults=None, model=""):
        # 默认项只由主程序处理，不交给插件自定义页面，也不混入插件的密钥配置。
        with self._lock:
            if key not in self._available():
                return {"error": "插件尚未启用"}
            try:
                page = self.plugin_page(key)
                if defaults is None:
                    defaults, model = page["defaults"], page["model"]
                if (
                    defaults.keys() != page["defaults"].keys()
                    or any(type(v) is not bool for v in defaults.values())
                    or any(not defaults[k] for k in page["fixed"])
                    or ("music" in defaults and model not in page["models"])
                ):
                    return {"error": "默认选项已变更，请重新打开设置"}
                temporary = False
                if key in self._registry.providers("settings"):
                    # 尚未配置凭据时也允许取消默认服务。编辑字段或启用默认服务仍需完整校验。
                    changed = any(
                        v != page["values"].get(k) for k, v in values.items() if v is not None
                    )
                    if changed or defaults.get("music") or "music" not in defaults:
                        temporary = self._preferences.save(self._registry.manifests[key], values)
                elif not defaults:
                    return {"error": "插件没有设置能力"}
                for kind, active in defaults.items():
                    if kind == "music":
                        self._model_file(key).write_text(model)
                        if active or page["defaults"][kind]:
                            self.select_provider(kind, model if active else "")
                    elif active != page["defaults"][kind]:
                        self.select_provider(kind, key if active else self._players(kind, key)[0])
                return {"temporary": temporary}
            except ValueError as exc:
                return {"error": str(exc)}
            except Exception:
                return {"error": "未能保存插件设置"}

    def select_provider(self, kind, key):
        with self._lock:
            if kind == "music":
                if key and (
                    key not in self._registry.music_models
                    or key.split(".")[0] not in self._available()
                ):
                    return "所选音乐模型不可用"
                self._music_file.write_text(key)
                self._music = key
                return ""
            if kind not in self._selection_files or (key and key not in self._players(kind)):
                return "所选能力不可用"
            with self._audio_lock:
                if self._selection[kind] == key:
                    return ""
                # 切换界面保留播放进度，切换引擎或不再有界面时停止播放。
                if kind == "playback" or not key:
                    self._stop_audio()
                self._selection_files[kind].write_text(key)
                self._selection[kind] = key
            return ""

    def toggle(self, key, enabled, trust_version=None):
        with self._lock:
            row = next((r for r in self._registry._entries if r["id"] == key), None)
            if not row:
                return "插件不存在"
            if enabled and row.get("needsTrust"):
                if trust_version != row["version"]:
                    return "请先确认信任该版本的插件"
                self._db.query("INSERT OR REPLACE INTO trusted VALUES(?,?)", (key, trust_version))
                row["needsTrust"] = False
            self._db.toggle(key, bool(enabled))
            if self._music.startswith(key + ".") and not enabled:
                self.select_provider("music", "")
            for kind, current in self._selection.items():
                players = self._players(kind)
                if current not in players:
                    self.select_provider(kind, next(iter(players), ""))

    def choose(self, session):
        formats = self._registry.imports()
        pattern = ";".join("*." + ext for ext in formats)
        selection = self._window.create_file_dialog(
            webview.FileDialog.OPEN,
            allow_multiple=True,
            file_types=(f"素材文件 ({pattern})",),
        )
        items = []
        try:
            folder = self._folder(session)
        except OSError:
            return dict(items=[], error="无法写入工作空间，请检查权限和剩余空间")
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
                self._db.protect(source)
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

    def submit(self, session, prompt, ids, reply_to=None):
        try:
            return self._enqueue(session, prompt, ids, reply_to)
        except (OSError, sqlite3.Error):
            return "无法写入工作空间，请检查目录权限和剩余磁盘空间"

    @staticmethod
    def _probe(workspace):
        # 真实创建并写入一个临时文件，比只查看目录权限更能发现磁盘已满等问题。
        if workspace.is_symlink() or workspace.parent.is_symlink():
            raise OSError
        workspace.mkdir(exist_ok=True)
        with NamedTemporaryFile(dir=workspace) as probe:
            probe.write(b"1")
            probe.flush()
            os.fsync(probe.fileno())

    def _enqueue(self, session, prompt, ids, reply_to):
        with self._lock:
            if not prompt.strip() or len(prompt) > 2000:
                return "请输入 1 至 2000 字的要求"
            folder = self._folder(session)
            history = self._db.history(session)
            known = {a.id for t in history for a in t.files if a.id not in t.missing}
            files = [
                self._draft[k][1] for k in ids if k in self._draft and self._draft[k][0] == session
            ]
            if set(ids) - known - {a.id for a in files}:
                return "找不到所选文件"
            # “待补充”是暂停状态。保留原始请求、成功记录和计数，继续同一个任务。
            # 同一会话的后续排队项可能已经完成，界面可以指定要回答的较早追问。
            if reply_to is None and history and history[-1].status == "待补充":
                reply_to = history[-1].id
            if reply_to:
                task = next((t for t in history if t.id == reply_to and t.status == "待补充"), None)
                if task is None:
                    return "该追问已处理，请刷新后重试"
                task.clarifications.append({"question": task.reply, "answer": prompt.strip()})
                task.selected = list(dict.fromkeys(task.selected + ids))
                task.files.extend(files)
                task.status, task.reply, task.plan = "排队中", "", []
            else:
                task = Task(prompt=prompt.strip(), selected=ids, files=files)
            workspace = folder / task.id
            self._probe(workspace)
            # 先复制后登记。保存失败时草稿仍在，用户可以重新提交。
            for a in files:
                shutil.copyfile(folder / a.file_id, workspace / a.file_id)
            self._db.save(session, task)
            for a in files:
                self._draft.pop(a.id, None)
                try:
                    (folder / a.file_id).unlink(missing_ok=True)
                except OSError:
                    pass  # 登记已经成功，不能因草稿清理失败引导用户重复提交。
            # 当前任务及其可能的重新规划共用提交时的配置，之后的修改从下一次任务生效。
            planner = copy(self._planner)
            music_default = self._music
            # 运行中的任务沿用原清单。新任务不能调用用户刚刚关闭的工具。
            available = self._available()
            registry = copy(self._registry)
            registry.tools = {
                name: entry
                for name, entry in self._registry.tools.items()
                if name.split(".")[0] in available
            }
            self._queue.append((session, task, registry, planner, music_default))
            if not self._active:
                self._active, self._active_id = session, task.id
                self._stop = threading.Event()
                threading.Thread(target=self._worker, daemon=True).start()
        return ""

    def _worker(self):
        # 只有一个消费者。出队时再读取历史，能看到前项刚刚完成的成果，不会看到后项。
        while True:
            with self._lock:
                if not self._queue:
                    self._active = self._active_id = ""
                    return
                job = self._queue.popleft()
                session, task = job[:2]
                if self._active_id != task.id:
                    self._stop = threading.Event()
                self._active, self._active_id = session, task.id
            try:
                self._run(*job)
            except Exception:
                # 数据库持续不可写时保留最后一次成功的检查点，启动时按该记录恢复。
                try:
                    if any(l["state"] == "付费提交中" for l in task.logs):
                        task.status, task.reply = "结果待核实", "请核对服务商记录，不会自动重发"
                    elif task.status not in ("完成", "保存失败", "结果待核实"):
                        task.status, task.reply = "未完成", "请检查工作空间权限和剩余磁盘空间"
                    self._db.save(session, task)
                except sqlite3.Error:
                    pass

    def _run(self, session, task, registry, planner, music_default):
        folder = self._folder(session)
        workspace = folder / task.id
        self._probe(workspace)
        history = self._db.history(session)
        before = next(i for i, t in enumerate(history) if t.id == task.id)
        # 回答旧追问时允许使用后续任务里由用户明确选取的成果。
        history = history[:before] + [
            t for t in history[before + 1 :] if any(a.id in task.selected for a in t.files)
        ]

        def prepare(item):
            dest = workspace / item.file_id
            if dest.is_symlink():
                raise ValueError("不能使用链接文件")
            if any(a.id == item.id for a in task.files):
                if not dest.is_file():
                    raise ValueError("任务文件已移除")
                return
            # 未登记的同名文件不能代替历史成果，也不能被复制操作覆盖。
            if dest.exists() and item.file_id not in task.borrowed:
                raise ValueError("工作空间存在未登记的同名文件")
            if not dest.exists():
                source, _ = self._find(session, item.id)
                # 先记下副本的来源，重启恢复时也能确认原件还在，再删除多余的副本。
                task.borrowed[item.file_id] = "" if source.parent == folder else source.parent.name
                self._db.save(session, task)
                # 未复制完整的文件不能被下一次执行误认为有效输入。
                temp = workspace / (uid() + ".tmp")
                try:
                    shutil.copyfile(source, temp)
                    temp.replace(dest)
                finally:
                    temp.unlink(missing_ok=True)

        process(
            registry,
            planner,
            workspace,
            history + [task],
            task,
            lambda: self._db.save(session, task),
            self._stop,
            self._approval,
            prepare=prepare,
            music_default=music_default,
            dispatch=lambda current: self._db.dispatch(session, current),
            playback=lambda key, seconds: self.play(session, key, seconds),
        )
        self._db.cleanup(session, task)

    def cancel(self, task_id=None):
        with self._lock:
            if self._active_id and (task_id is None or task_id == self._active_id):
                try:
                    self._db.cancel(self._active_id)
                finally:
                    self._stop.set()
            elif task_id:
                for job in self._queue:
                    session, task = job[:2]
                    if task.id == task_id:
                        task.status, task.reply = "已取消", "已从队列移除"
                        self._db.save(session, task)
                        self._queue.remove(job)
                        break

    def relink(self, session, key):
        """用户明确选定替代文件后，按原编号复制到工作区。已有文件绝不覆盖。"""
        task = next((t for t in self._db.history(session) if key in t.missing), None)
        if not task:
            return "未找到缺失记录"
        item = next(a for a in task.files if a.id == key)
        choice = self._window.create_file_dialog(
            webview.FileDialog.OPEN, file_types=(f"重新关联 {item.format} (*.{item.format})",)
        )
        if not choice:
            return ""
        source = Path(choice[0])
        if source.suffix.lower() != "." + item.format:
            return "请选择相同格式的文件"
        with self._lock:
            if self._active:
                return "请等待队列完成后重新关联"
            task = next((t for t in self._db.history(session) if key in t.missing), None)
            if not task:
                return "该文件已重新关联"
            item = next(a for a in task.files if a.id == key)
            try:
                folder = self._folder(session) / task.id
                self._probe(folder)
                dest = folder / item.file_id
                temp = folder / (uid() + "." + item.format)
                try:
                    shutil.copyfile(source, temp)
                    if item.type == "audio":
                        item.metadata.update(inspect_audio(temp, item.name).metadata)
                    self._db.protect(source)
                    if dest.is_symlink():
                        return "请选择普通文件"
                    if dest.exists():
                        if not source.samefile(dest):
                            return "原位置已有文件，请移开后再关联"
                    else:
                        os.link(temp, dest)
                finally:
                    temp.unlink(missing_ok=True)
                task.missing.remove(key)
                self._db.reconcile(session, task)
                self._db.save(session, task)
                return "已重新关联"
            except Exception:
                return "无法关联，请检查格式、文件占用和工作空间权限"

    def _find(self, session, key):
        # 界面只能取回这个会话内已登记的文件，不能传任意本地路径。
        for t in self._db.history(session):
            for item in t.files:
                if item.id == key and item.file_id:
                    folder = self._folder(session)
                    path = folder / t.id / item.file_id
                    if (
                        key not in t.missing
                        and not path.parent.is_symlink()
                        and not path.is_symlink()
                        and path.is_file()
                    ):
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
            if self._db.protected(dest):
                return "不能覆盖导入原件，请选择其他位置"
            # 先写同目录临时文件，再替换目标，避免通过链接修改原件内容。
            with NamedTemporaryFile(dir=dest.parent, delete=False) as output:
                temp = Path(output.name)
            try:
                shutil.copyfile(path, temp)
                temp.replace(dest)
            finally:
                temp.unlink(missing_ok=True)
            return "已保存到 " + dest.name
        return ""

    def _close(self):
        with self._lock:
            self._queue.clear()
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
        # 让网页背景延伸到标题栏。只允许从系统标题栏拖动，避免与选中文字冲突。
        frameless=True,
        easy_drag=False,
        text_select=True,
        background_color="#FAFAFC",
    )

    def show_window_buttons():
        # pywebview 在透明标题栏模式下会隐藏三个系统按钮，显示前恢复它们。
        for button in (
            AppKit.NSWindowCloseButton,
            AppKit.NSWindowMiniaturizeButton,
            AppKit.NSWindowZoomButton,
        ):
            window.native.standardWindowButton_(button).setHidden_(False)

    window.events.before_show += show_window_buttons
    api._window = window
    window.events.closed += api._close
    return window


if __name__ == "__main__":
    create(Desktop())
    webview.start()
