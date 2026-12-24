"""macOS 桌面入口。只向前端暴露任务操作，密钥与真实路径留在 Python 侧。"""

import os
import re
import shutil
import subprocess
import threading
from pathlib import Path

import webview
from dotenv import dotenv_values

from core.agent import Planner, process
from core.contracts import inspect_audio, uid
from core.plugins import ROOT, Registry
from core.store import Store, Task

DATA = Path.home() / "Library/Application Support/MusicAgent"


class Desktop:
    def __init__(self, base=DATA):
        self._db = Store(base)
        self._registry = Registry(self._db.enabled())
        self._planner = Planner({**dotenv_values(ROOT / ".env"), **os.environ})
        self._lock = threading.Lock()
        self._active = ""
        self._stop = threading.Event()
        self._player = None
        self._playing = ""
        self._draft = {}

    def info(self):
        return dict(
            model=self._planner.model,
            configured=bool(self._planner.key),
            plugins=self._registry.entries,
            settings=self._db.enabled(),
            sessions=self._db.sessions(),
        )

    def state(self, session):
        playing = self._playing if self._player and self._player.poll() is None else ""
        return dict(
            tasks=[t.model_dump() for t in self._db.history(session)],
            active=self._active,
            playing=playing,
        )

    def _folder(self, session):
        if not re.fullmatch("[a-f0-9]{16}", session):
            raise ValueError("会话编号不正确")
        folder = self._db.base / session
        folder.mkdir(exist_ok=True)
        return folder

    def toggle(self, key, enabled):
        if key in [p["id"] for p in self._registry.entries]:
            self._db.toggle(key, bool(enabled))

    def choose(self, session):
        selection = self._window.create_file_dialog(
            webview.FileDialog.OPEN,
            allow_multiple=True,
            file_types=("音频文件 (*.wav;*.mp3;*.flac)",),
        )
        items = []
        folder = self._folder(session)
        for name in selection or []:
            source = Path(name)
            dest = folder / (uid() + source.suffix.lower())
            try:
                shutil.copyfile(source, dest)
                artifact = inspect_audio(dest, source.name)
                self._draft[artifact.id] = (session, artifact)
                items.append(artifact.model_dump())
            except Exception:
                dest.unlink(missing_ok=True)
                return dict(items=items, error="无法读取部分文件，请选择 PCM WAV、MP3 或 FLAC")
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
            known = {a.id for t in history for a in t.files if a.type == "audio"}
            files = [
                self._draft[k][1] for k in ids if k in self._draft and self._draft[k][0] == session
            ]
            if set(ids) - known - {a.id for a in files}:
                return "找不到所选文件"
            task = Task(prompt=prompt.strip(), selected=ids, files=files)
            self._db.save(session, task)
            for a in files:
                self._draft.pop(a.id, None)
            self._active = session
            self._stop.clear()

        def worker():
            try:
                process(
                    self._registry,
                    self._planner,
                    folder,
                    history + [task],
                    task,
                    lambda: self._db.save(session, task),
                    self._stop,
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

    def play(self, session, key):
        if self._player and self._player.poll() is None:
            self._player.terminate()
        self._playing = key
        if key:
            path, _ = self._find(session, key)
            self._player = subprocess.Popen(["/usr/bin/afplay", str(path)])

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
