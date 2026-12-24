"""SQLite 只保存小型任务记录，录音和输出按会话分目录存放。"""
import json
import sqlite3
from contextlib import closing
from pydantic import Field
from .contracts import Artifact, Record, uid


class Task(Record):
    id: str = Field(default_factory=uid)
    prompt: str
    status: str = "排队中"
    reply: str = ""
    selected: list[str] = []
    files: list[Artifact] = []
    plan: list[str] = []
    logs: list[dict] = []

    def summary(self):
        return dict(request=self.prompt, reply=self.reply, selected=self.selected,
                    completed=[log for log in self.logs if log["state"] == "完成"])


class Store:
    def __init__(self, base):
        base.mkdir(exist_ok=True, parents=True)
        self.base = base
        self.path = base / "musicagent.sqlite3"
        self.query("CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, session TEXT, data TEXT)")
        self.query("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)")
        for session, raw in self.query("SELECT session,data FROM tasks"):
            task = Task.model_validate_json(raw)
            if task.status in ("排队中", "规划中", "重新规划", "执行中"):
                task.status, task.reply = "已中断", "上次退出时任务尚未结束"
                for log in task.logs:
                    if log["state"] == "运行中":
                        log["state"] = "已中断"
                self.save(session, task)

    def query(self, sql, params=()):
        # 桌面桥会在不同线程调用接口，短连接可以避免线程之间共享游标。
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(sql, params).fetchall()

    def save(self, session, task):
        self.query("INSERT INTO tasks VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data",
                   (task.id, session, task.model_dump_json()))

    def history(self, session):
        return [Task.model_validate_json(row[0]) for row in self.query(
            "SELECT data FROM tasks WHERE session=? ORDER BY rowid", (session,))]

    def sessions(self):
        rows = self.query("""SELECT session, min(rowid), max(rowid) FROM tasks
                             GROUP BY session ORDER BY max(rowid) DESC""")
        return [dict(id=s, title=json.loads(self.query(
            "SELECT data FROM tasks WHERE rowid=?", (first,))[0][0])["prompt"][:32])
                for s, first, _ in rows]

    def enabled(self):
        return {k: v == "1" for k, v in self.query("SELECT key,value FROM settings")}

    def toggle(self, key, value):
        self.query("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, str(int(value))))
