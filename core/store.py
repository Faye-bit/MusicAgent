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
    selected: list[str] = Field(default_factory=list)
    files: list[Artifact] = Field(default_factory=list)
    plan: list[str] = Field(default_factory=list)
    logs: list[dict] = Field(default_factory=list)

    def summary(self):
        return dict(
            request=self.prompt,
            reply=self.reply,
            selected=self.selected,
            completed=[log for log in self.logs if log["state"] == "完成"],
        )


class Store:
    def __init__(self, base):
        base.mkdir(exist_ok=True, parents=True)
        self.base = base
        self.path = base / "musicagent.sqlite3"
        self.query("CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, session TEXT, data TEXT)")
        self.query("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)")
        for session, raw in self.query("SELECT session,data FROM tasks"):
            task = Task.model_validate_json(raw)
            if any(log["state"] == "付费提交中" for log in task.logs):
                task.status, task.reply = (
                    "结果待核实",
                    "上次退出前已准备提交付费请求，请先核对服务商记录。",
                )
                for log in task.logs:
                    if log["state"] == "付费提交中":
                        log["state"] = task.status
                self.save(session, task)
            elif task.status in ("排队中", "规划中", "重新规划", "执行中", "等待授权"):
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
