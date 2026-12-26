"""在真正的 macOS 窗口里跑一次离线验收，替换模型和文件选择框，保留桌面桥。"""

import sys
import time
import traceback
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

import webview

from app import DATA, Desktop, create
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
    base = "https://example.invalid"
    key = None

    def __call__(self, context):
        return Plan(
            steps=[
                ToolCall(
                    tool="audio.clip", inputs=context["selected"], params={"start": 30, "end": 60}
                ),
                ToolCall(tool="audio.convert", inputs=["step_1.audio"], params={"format": "mp3"}),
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
        if "--live" not in sys.argv:
            # 测试值只交给模拟钥匙串，既不读取也不覆盖开发机上的真实密钥。
            until("document.body.innerText.includes('demo')")
            js("document.querySelector('header button').click()")
            until("!!document.querySelector('#api-key')")
            assert js("document.querySelector('#api-key').type") == "password"
            for field, value in [
                ("llm-base", "https://other.invalid/v1/"),
                ("llm-model", "other-model"),
            ]:
                js(
                    f"document.getElementById('{field}').value='{value}'; document.getElementById('{field}').dispatchEvent(new Event('input'))"
                )
            until("document.querySelector('.key-actions button[type=submit]').disabled")
            js(
                "const input = document.querySelector('#api-key'); input.value='desktop-test-key'; input.dispatchEvent(new Event('input'))"
            )
            until("!document.querySelector('.key-actions button[type=submit]').disabled")
            js("document.querySelector('.key-actions button[type=submit]').click()")
            until("!document.querySelector('#api-key') && !!document.querySelector('header b.ok')")
            js("document.querySelector('footer button:last-child').click()")
            until("!!document.querySelector('#api-key')")
            assert js("document.querySelector('#api-key').value") == ""
            assert js("document.querySelector('#llm-base').value") == "https://other.invalid/v1"
            assert js("document.querySelector('#llm-model').value") == "other-model"
            js("document.querySelector('.dialog button').click()")
        until("!!document.querySelector('header b.ok')")
        print(js("document.body.innerText"))
        js("document.querySelector('.actions button').click()")
        until("!!document.querySelector('.chips')")
        js("document.querySelector('.examples button').click()")
        until("!document.querySelector('.send').disabled")
        js("document.querySelector('.send').click()")
        until(
            "document.querySelector('.output')?.innerText.includes('MP3') && document.querySelector('summary')?.innerText.includes('完成')"
        )
        print(js("document.body.innerText"))
        assert "0:30" in js("document.querySelector('.output').innerText")
        js("document.querySelector('.listen').click()")
        until("!!document.querySelector('.listen rect')")
        slider = "document.querySelector('.output input[type=range]')"
        until(f"{slider}.valueAsNumber > 0.2")
        # 拖动预览期间播放器继续计时，松手后应从所选位置继续。
        js(f"const bar = {slider}; bar.value = 12; bar.dispatchEvent(new Event('input'))")
        time.sleep(0.4)
        assert js(f"{slider}.valueAsNumber") == 12
        js(f"{slider}.dispatchEvent(new Event('change'))")
        until(f"{slider}.valueAsNumber > 12.1")
        js("document.querySelector('.listen').click()")
        until("!document.querySelector('.listen rect')")
        until(f"{slider}.valueAsNumber === 0")
        # 从末尾前一秒直接试听，播放结束后自动复位。
        js(
            f"{slider}.value = Number({slider}.max) - 1; {slider}.dispatchEvent(new Event('change'))"
        )
        until(f"{slider}.valueAsNumber > 20")
        until(f"{slider}.valueAsNumber === 0 && !document.querySelector('.listen rect')")
        js("document.querySelector('.output + details summary').click()")
        js("document.querySelector('.output + details .step button').click()")
        until("!!document.querySelector('details .seek')")
        js("document.querySelector('.sources button').click()")
        until("!!document.querySelector('.source-seek input')")
        js("document.querySelector('.listen').click()")
        until("!document.querySelector('.source-seek') && !!document.querySelector('.listen rect')")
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
        until(
            "document.querySelector('.output')?.innerText.includes('MP3') && document.querySelector('summary')?.innerText.includes('完成')"
        )
        print("桌面交互通过")
    except Exception:
        errors.append(traceback.format_exc())
    finally:
        window.destroy()


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        if "--live" in sys.argv:
            api = Demo(Path(tmp), profile_dir=DATA)
        else:
            vault = Mock()
            vault.get_password.return_value = None
            api = Demo(Path(tmp), vault=vault, config={})
            api._planner = Fake()
        window = create(api)
        errors = []
        webview.start(check, (window, errors))
        assert not errors, errors
        assert not Store(Path(tmp)).enabled()["audio"]
