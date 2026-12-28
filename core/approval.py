"""界面和工作线程之间的一次性授权。每个步骤都重新生成编号。"""

from threading import Condition

from .contracts import uid


class Declined(Exception):
    pass


class PaidFailure(Exception):
    """服务端明确拒绝本次请求，不重新规划或重复提交。"""


class Uncertain(Exception):
    """已进入付费调用，异常不能触发自动重试或重新规划。"""


class SaveFailed(Exception):
    """已确认远程成功，下载或写入失败。"""


class DispatchFailed(Exception):
    """授权无法持久化时终止本次任务。"""


class Approval:
    def __init__(self):
        self.condition = Condition()
        self.current = None
        self.answer = None

    def ask(self, details, stop):
        with self.condition:
            self.answer = None
            self.current = dict(details, id=details.get("authorization") or uid())
            try:
                while self.answer is None and not stop.is_set():
                    self.condition.wait(0.2)
                return self.answer is True and not stop.is_set()
            finally:
                self.current = None

    def decide(self, key, answer):
        with self.condition:
            if self.current and self.current["id"] == key and self.answer is None:
                self.answer = answer is True
                self.condition.notify_all()
