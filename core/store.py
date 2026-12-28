"""SQLite 只保存小型任务记录，录音和输出按会话和任务分目录存放。"""

import filecmp
import hashlib
import json
import re
import sqlite3
from contextlib import closing

from pydantic import Field

from .contracts import Artifact, Record, ToolCall, uid


class Task(Record):
    id: str = Field(default_factory=uid, pattern=r"^[a-zA-Z0-9_-]+$")
    prompt: str
    clarifications: list[dict[str, str]] = []
    replans: int = 0
    retries: list[str] = []
    status: str = "排队中"
    reply: str = ""
    selected: list[str] = Field(default_factory=list)
    files: list[Artifact] = Field(default_factory=list)
    # 只登记为运行工具借来的副本。值是原任务编号，旧版会话目录用空串表示。
    borrowed: dict[str, str] = Field(default_factory=dict)
    plan: list[str] = Field(default_factory=list)
    logs: list[dict] = Field(default_factory=list)

    # 剩余步骤只保存在本机。已经完成的步骤引用会换成真实成果编号。
    remaining: list[ToolCall] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)
    unregistered: list[str] = Field(default_factory=list)

    def summary(self):
        return dict(
            request=self.prompt,
            clarifications=self.clarifications,
            reply=self.reply,
            selected=self.selected,
            completed=[
                {k: log[k] for k in ("tool", "params", "inputs", "outputs", "message") if k in log}
                for log in self.logs
                if log["state"] == "完成"
            ],
        )


class Store:
    def __init__(self, base):
        base.mkdir(exist_ok=True, parents=True)
        self.base = base
        self.path = base / "musicagent.sqlite3"
        self.query("CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, session TEXT, data TEXT)")
        self.query("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)")
        self.query("CREATE TABLE IF NOT EXISTS cancelled(task TEXT PRIMARY KEY)")
        self.query(
            "CREATE TABLE IF NOT EXISTS originals(path_hash TEXT PRIMARY KEY, device INTEGER, inode TEXT)"
        )
        self.query("CREATE TABLE IF NOT EXISTS trusted(plugin TEXT PRIMARY KEY, version TEXT)")
        for session, raw in self.query("SELECT session,data FROM tasks"):
            task = Task.model_validate_json(raw)
            if task.logs and task.logs[-1]["state"] == "远程已成功":
                task.status = "保存失败"
                task.reply = "远程生成成功，本地保存中断，请凭请求编号核对。"
                task.logs[-1].update(state=task.status, local="保存中断", error_type="本地保存失败")
            elif any(log["state"] == "付费提交中" for log in task.logs):
                task.status, task.reply = (
                    "结果待核实",
                    "上次退出前已准备提交付费请求，请先核对服务商记录。",
                )
                for log in task.logs:
                    if log["state"] == "付费提交中":
                        log["state"] = task.status
            elif task.status in ("排队中", "规划中", "重新规划", "执行中", "等待授权"):
                task.status, task.reply = "已中断", "上次退出时任务尚未结束"
                for log in task.logs:
                    if log["state"] in ("运行中", "等待授权"):
                        log["state"] = "已中断"
            self.cleanup(session, task)
            self.reconcile(session, task)
            if task.model_dump_json() != raw:
                self.save(session, task)

    def reconcile(self, session, task):
        """只认数据库登记的任务目录。未登记的文件保留在原地，不猜测它属于哪个成果。"""
        if not re.fullmatch("[a-f0-9]{16}", session):
            return
        folder = self.base / session / task.id
        known = {a.file_id: a.id for a in task.files if a.file_id}
        if folder.parent.is_symlink() or folder.is_symlink():
            task.missing = list(known.values())
            return
        try:
            present = {p.name for p in folder.iterdir() if not p.is_symlink() and p.is_file()}
        except OSError:
            present = set()
        # 已报失的文件即使再次出现，也须用户亲自选择后才可使用。
        task.missing = [
            key for name, key in known.items() if name not in present or key in task.missing
        ]
        task.unregistered = sorted(present - known.keys())

    @staticmethod
    def identity(path):
        # 路径摘要保护原位置，设备号与文件号还能识别改名后的原件及硬链接。
        digest = hashlib.sha256(str(path.resolve()).encode()).hexdigest()
        try:
            stat = path.stat()
            return digest, stat.st_dev, str(stat.st_ino)
        except FileNotFoundError:
            return digest, None, None

    def protect(self, source):
        self.query("INSERT OR REPLACE INTO originals VALUES(?,?,?)", self.identity(source))

    def protected(self, dest):
        return bool(
            self.query(
                "SELECT 1 FROM originals WHERE path_hash=? OR (device=? AND inode=?)",
                self.identity(dest),
            )
        )

    def cancel(self, task_id):
        # 取消标志单独存放，后续写入日志时不会被工作线程中的旧副本覆盖。
        self.query("INSERT OR IGNORE INTO cancelled VALUES(?)", (task_id,))

    def dispatch(self, session, task):
        """先取得写锁再核对授权。只有提交成功的调用者能进入插件。"""
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT data FROM tasks WHERE id=? AND session=? AND NOT EXISTS "
                "(SELECT 1 FROM cancelled WHERE task=tasks.id)",
                (task.id, session),
            ).fetchone()
            if not row:
                return False
            saved = Task.model_validate_json(row[0])
            if saved.id != task.id or saved.status != "等待授权" or not saved.logs or not task.logs:
                return False
            previous, current = saved.logs[-1], task.logs[-1]
            if task.status != "执行中" or current.get("state") != (
                "付费提交中" if previous.get("paid") else "运行中"
            ):
                return False
            if previous.get("step") != len(saved.logs) or len(task.logs) != len(saved.logs):
                return False
            if previous.get("state") != "等待授权" or not previous.get("authorization"):
                return False
            if any(
                previous.get(k) != current.get(k)
                for k in (
                    "step",
                    "authorization",
                    "tool",
                    "version",
                    "params",
                    "inputs",
                    "provider",
                    "paid",
                    "cost",
                )
            ):
                return False
            db.execute("UPDATE tasks SET data=? WHERE id=?", (task.model_dump_json(), task.id))
        return True

    def cleanup(self, session, task):
        """任务已保存后再清理。暂停中的任务还可能用到这些文件。"""
        if task.status not in ("完成", "保存失败", "未完成", "已取消", "已中断", "结果待核实"):
            return
        if not re.fullmatch("[a-f0-9]{16}", session):
            return
        folder = self.base / session
        workspace = folder / task.id
        keep = {a.file_id for a in task.files if a.file_id}
        try:
            if folder.is_symlink() or workspace.is_symlink():
                return
            paths = list(workspace.iterdir())
        except OSError:
            return
        for path in paths:
            try:
                if path.name in keep or path.is_symlink() or not path.is_file():
                    continue
                # 文件名必须符合程序约定。不能仅凭未登记就删除未知文件或其他插件的目录。
                if path.name in task.borrowed:
                    owner = task.borrowed[path.name]
                    if owner and not re.fullmatch("[a-zA-Z0-9_-]+", owner):
                        continue
                    source = folder / owner / path.name
                    if (
                        owner == task.id
                        or source.parent.is_symlink()
                        or source.is_symlink()
                        or not source.is_file()
                        or not filecmp.cmp(source, path, shallow=False)
                    ):
                        continue
                elif not re.fullmatch(
                    r"[a-f0-9]{16}\.(?:tmp|part|tmp\.(?:wav|mp3|flac))", path.name
                ):
                    continue
                path.unlink()
            except OSError:
                # 被占用或没有权限时留下文件，不让清理失败覆盖已经保存的任务结果。
                continue

    def query(self, sql, params=()):
        # 桌面桥会在不同线程调用接口，短连接可以避免线程之间共享游标。
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(sql, params).fetchall()

    def save(self, session, task):
        self.query(
            "INSERT INTO tasks VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data",
            (task.id, session, task.model_dump_json()),
        )

    def history(self, session):
        return [
            Task.model_validate_json(row[0])
            for row in self.query(
                "SELECT data FROM tasks WHERE session=? ORDER BY rowid", (session,)
            )
        ]

    def sessions(self):
        # 按最近一次活动排序，但保留第一轮提问作为标题。
        rows = self.query("""SELECT t.session, t.data FROM tasks t JOIN
            (SELECT min(rowid) first_id, max(rowid) last_id FROM tasks GROUP BY session) s
            ON t.rowid=s.first_id ORDER BY s.last_id DESC""")
        return [{"id": key, "title": json.loads(data)["prompt"][:32]} for key, data in rows]

    def enabled(self):
        return {k: v == "1" for k, v in self.query("SELECT key,value FROM settings")}

    def toggle(self, key, value):
        self.query("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, str(int(value))))
