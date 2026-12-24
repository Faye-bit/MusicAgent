"""在真正的 macOS 窗口里跑一次离线验收，替换模型和文件选择框，保留桌面桥。"""

import sys
import time
import traceback
from pathlib import Path
from tempfile import TemporaryDirectory

import webview

from app import Desktop, create
from core.contracts import Plan, ToolCall
from core.store import Store
from tests.smoke import sample


class Demo(Desktop):
    def choose(self, session):
        audio = sample(self._folder(session))
        self._draft[audio.id] = (session, audio)
        return dict(items=[audio.model_dump()])


class Fake:
    model = "demo"
    key = "test"

    def __call__(self, context):
        return Plan(
            steps=[
                ToolCall(tool="audio.convert", inputs=context["selected"], params={"format": "mp3"})
            ]
        )


def check(window, errors):
    js = window.evaluate_js

    def until(condition):
        for _ in range(500 if "--live" in sys.argv else 80):
            if js(condition):
                return
            time.sleep(0.1)
        raise AssertionError(condition + " " + str(js("document.body.innerText")))

    try:
        until("!!document.querySelector('header b.ok')")
        print(js("document.body.innerText"))
        js("document.querySelector('.actions button').click()")
        until("!!document.querySelector('.chips')")
        js("document.querySelector('.examples button').click()")
        until("!document.querySelector('.send').disabled")
        js("document.querySelector('.send').click()")
        until("document.querySelector('.output')?.innerText.includes('MP3') && document.querySelector('summary')?.innerText.includes('完成')")
        print(js("document.body.innerText"))
        if "--live" in sys.argv:
            assert "0:30" in js("document.querySelector('.output').innerText")
        js("document.querySelector('.listen').click()")
        until("!!document.querySelector('.listen rect')")
        js("document.querySelector('.listen').click()")
        until("!document.querySelector('.listen rect')")
        js("document.querySelector('footer button').click()")
        until("!!document.querySelector('[role=switch]')")
        js("document.querySelector('[role=switch]').click()")
        until("document.body.innerText.includes('重启后生效')")
        js("document.querySelector('.dialog button').click()")
        js("document.querySelector('.new').click()")
        until("!!document.querySelector('.landing')")
        js("document.querySelector('nav button:last-child').click()")
        until("document.querySelector('.output')?.innerText.includes('MP3') && document.querySelector('summary')?.innerText.includes('完成')")
        print("桌面交互通过")
    except Exception:
        errors.append(traceback.format_exc())
    finally:
        window.destroy()


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        api = Demo(Path(tmp))
        if "--live" not in sys.argv:
            api._planner = Fake()
        window = create(api)
        errors = []
        webview.start(check, (window, errors))
        assert not errors, errors
        assert not Store(Path(tmp)).enabled()["audio"]
