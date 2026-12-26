"""界面和工作线程之间的一次性授权。每个步骤都重新生成编号。"""

from threading import Condition

from .contracts import uid


class Declined(Exception):
    pass


class Uncertain(Exception):
    """已进入付费调用，异常不能触发自动重试或重新规划。"""


class Approval:
    def __init__(self):
        self.condition = Condition()
        self.current = None
        self.answer = None

    def ask(self, details, stop):
        with self.condition:
            self.answer = None
            self.current = dict(details, id=uid())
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
