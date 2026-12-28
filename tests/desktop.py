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
    def info(self):
        data = super().info()
        # 仅给测试用的页面副本追加操作脚本。生产页面没有测试消息入口。
        data["playerHtml"] += """
        <script>
        addEventListener('message',e=>{
          const slider=document.querySelector('input')
          if(e.data.type==='state'){
            parent.postMessage({report:true,seconds:slider.valueAsNumber,playing:e.data.playing,
              alternate:!!document.querySelector('#forward'),format:e.data.format},'*')
          }
          if(e.data.type==='test'){
            if(e.data.op==='toggle')document.querySelector('button').click()
            if(e.data.op==='forward')document.querySelector('#forward').click()
            if(e.data.op==='seek'){
              slider.value=e.data.seconds
              slider.dispatchEvent(new Event('input'))
              slider.dispatchEvent(new Event('change'))
            }
          }
        })
        </script>"""
        return data

    def plugin_page(self, key):
        page = super().plugin_page(key)
        if key == "loop_player":
            # 沙箱外不能直接读取子页面。在测试副本内模拟用户移动实际滑块，
            # 仍由插件原本的 input 监听和消息通道将新值传回主程序。
            page["html"] += """<script>
            addEventListener('message',e=>{
              if(e.data.type==='init'){
                const field=document.querySelector('#volume')
                field.value=36
                field.dispatchEvent(new Event('input',{bubbles:true}))
              }
            })
            </script>"""
        return page

    def choose(self, session):
        audio = sample(self._folder(session))
        self._draft[audio.id] = (session, audio)
        return dict(items=[audio.model_dump()])


class Fake:
    model = "demo"
    base = "https://example.invalid"
    key = None

    def __call__(self, context):
        if context["request"] == "从第10秒试听":
            return Plan(
                steps=[
                    ToolCall(
                        tool="player.listen",
                        inputs=[context["artifacts"][-1]["id"]],
                        params={"seconds": 10},
                    )
                ]
            )
        if context["request"] == "停止试听":
            return Plan(steps=[ToolCall(tool="player.stop")])
        if context["request"] == "继续测试":
            if not context["clarifications"]:
                return Plan(reply="请补充播放动作", clarify=True)
            return Plan(steps=[ToolCall(tool="player.stop")])
        if context["request"] == "曲风测试":
            return Plan(
                steps=[ToolCall(tool="genre.classify", inputs=[context["artifacts"][-1]["id"]])]
            )
        if context["request"] == "生成配乐测试":
            return Plan(steps=[ToolCall(tool=context["music_default"], params={"prompt": "钢琴"})])
        if context["request"] == "授权测试":
            return Plan(steps=[ToolCall(tool="remote_demo.analyze", params={"text": "测试"})])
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
        until("!!document.querySelector('footer button:last-child:enabled')")
        assert not js("document.querySelector('header button, .privacy') !== null")
        if "--live" not in sys.argv:
            # 测试值只交给模拟钥匙串，既不读取也不覆盖开发机上的真实密钥。
            js("document.querySelector('footer button:last-child').click()")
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
            until("!document.querySelector('#api-key')")
            js("document.querySelector('footer button:last-child').click()")
            until("!!document.querySelector('#api-key')")
            assert js("document.querySelector('#api-key').value") == ""
            assert js("document.querySelector('#llm-base').value") == "https://other.invalid/v1"
            assert js("document.querySelector('#llm-model').value") == "other-model"
            js("document.querySelector('.dialog button').click()")
        until("!document.querySelector('.dialog')")
        js("""window.addEventListener('message', e=>{
          if(!e.data?.report)return
          for(const f of document.querySelectorAll('.player-view')){
            if(f.contentWindow===e.source)f.report=e.data
          }
        })""")
        js("document.querySelector('.actions button').click()")
        until("!!document.querySelector('.chips')")
        js("document.querySelector('.examples button').click()")
        until("!!document.querySelector('.send[title=发送]:not(:disabled)')")
        js("document.querySelector('.send[title=发送]').click()")

        def command(op, seconds=0, area=".output"):
            js(
                f"document.querySelector('{area} iframe').contentWindow.postMessage({{type:'test',op:'{op}',seconds:{seconds}}},'*')"
            )

        def open_plugin(key):
            until(f"!!document.querySelector('[data-plugin={key}]')")
            assert not js("!!document.querySelector('.dialog select')")
            js(f"document.querySelector('[data-plugin={key}]').click()")
            until("!!document.querySelector('.plugin-settings[open]')")
            assert js("!!document.querySelector('.plugin-manager .plugin-list')")

        def change(kind):
            js(f"document.getElementById('{kind}').click()")

        def save_page():
            js("window.pluginTop=document.querySelector('.plugin-list').scrollTop")
            js("document.querySelector('.key-actions button[type=submit]').click()")
            until("!document.querySelector('.plugin-settings')")
            # 保存只退回插件列表，随后主动关闭管理窗口再继续试听。
            until("!!document.querySelector('.plugin-manager .plugin-list')")
            assert js("document.querySelector('.plugin-list').scrollTop===window.pluginTop")
            js("document.querySelector('.plugin-manager > .row button').click()")
            until("!document.querySelector('.shade')")

        output = "document.querySelector('.output iframe')?.report"
        until(f"{output}?.format==='mp3'")
        command("toggle")
        until(f"{output}.seconds>0.2")
        command("seek", 12)
        until(f"{output}.seconds>12.1")
        # 播放途中切到另一插件的界面，保持原引擎的进度。
        js("document.querySelector('footer button').click()")
        open_plugin("loop_player")
        assert js("document.querySelector('#playback').getAttribute('aria-checked')") == "false"
        change("player_ui")
        save_page()
        until(f"{output}?.alternate && {output}.seconds>12")
        command("forward")
        until(f"{output}.seconds>=17")
        command("seek", 29)
        until(f"{output}.seconds>=29")
        until(f"!{output}.playing && {output}.seconds===0")
        js("document.querySelector('.output + details summary').click()")
        until("!!document.querySelector('details iframe')?.report")
        command("toggle", area="details")
        until("document.querySelector('details iframe').report.playing")
        command("toggle", area=".sources")
        until("document.querySelector('.sources iframe').report.playing")
        command("toggle", area=".sources")
        until("!document.querySelector('.sources iframe').report.playing")
        js("document.querySelector('footer button').click()")
        until("!!document.querySelector('[role=switch]')")
        js("const list=document.querySelector('.plugin-list');list.scrollTop=80;window.oldList=list;window.oldTop=list.scrollTop")
        for button in (".heading button", ".key-actions button[type=button]"):
            open_plugin("tempo")
            js(f"document.querySelector('.plugin-settings {button}').click()")
            until("!document.querySelector('.plugin-settings')")
            assert js("window.oldList.isConnected && window.oldList.scrollTop===window.oldTop")
        open_plugin("tempo")
        js(
            "const n=document.querySelector('#opt-seconds');n.value='25';n.dispatchEvent(new Event('input'))"
        )
        save_page()
        js("document.querySelector('footer button').click()")
        open_plugin("player")
        assert js("document.querySelector('#playback').getAttribute('aria-checked')") == "true"
        change("player_ui")
        save_page()
        until(f"{output} && !{output}.alternate")
        js("document.querySelector('footer button').click()")
        open_plugin("loop_player")
        until("!!document.querySelector('.dialog iframe')")
        time.sleep(0.4)
        change("playback")
        save_page()
        command("seek", 29)
        until(f"{output}.seconds>=29")
        until(f"{output}.seconds<2 && {output}.playing")
        command("toggle")
        js("document.querySelector('footer button').click()")
        until("!!document.querySelector('[role=switch]')")
        js("document.querySelector('[role=switch]').click()")
        until("document.body.innerText.includes('重启后生效')")
        js("document.querySelector('.dialog button').click()")
        js("document.querySelector('.new').click()")
        until("!!document.querySelector('.landing')")
        js("document.querySelector('nav button:last-child').click()")
        until(f"{output}?.format==='mp3'")
        if "--live" not in sys.argv:

            def submit(prompt):
                js(
                    f"const area=document.querySelector('textarea');area.value='{prompt}';area.dispatchEvent(new Event('input'))"
                )
                until("!!document.querySelector('.send[title=发送]:not(:disabled)')")
                js("document.querySelector('.send[title=发送]').click()")

            submit("从第10秒试听")
            until(f"{output}.playing && {output}.seconds>=10")
            submit("停止试听")
            until(f"!{output}.playing")
            submit("继续测试")
            until("document.body.innerText.includes('请补充播放动作')")
            count = js("document.querySelectorAll('article').length")
            submit("停下即可")
            until("document.body.innerText.includes('停下即可')")
            assert js("document.querySelectorAll('article').length") == count
            for expected in ("true", "false"):
                js("document.querySelector('footer button').click()")
                open_plugin("mureka")
                assert js("document.querySelector('#music-model').value") == "mureka.instrumental"
                assert (
                    js("document.querySelector('#music').getAttribute('aria-checked')") == expected
                )
                change("music")
                save_page()
            submit("生成配乐测试")
            until("document.querySelector('.consent')?.innerText.includes('Mureka V9')")
            assert "desktop-test-key" not in js("document.body.innerText")
            js("document.querySelector('.consent button').click()")
            until("!document.querySelector('.consent')")
            js("document.querySelector('footer button').click()")
            open_plugin("genre")
            until("document.querySelector('#opt-space')?.value==='ardneebwar'")
            assert not js("!!document.querySelector('#opt-token, #opt-endpoint')")
            js(
                "const mode=document.querySelector('#opt-mode');mode.selectedIndex=1;mode.dispatchEvent(new Event('change'))"
            )
            until(
                "!!document.querySelector('#opt-token') && !!document.querySelector('#opt-endpoint')"
            )
            js(
                "const mode=document.querySelector('#opt-mode');mode.selectedIndex=0;mode.dispatchEvent(new Event('change'))"
            )
            until("!!document.querySelector('#opt-space')")
            js(
                "const sp=document.querySelector('#opt-space');sp.value='neuralninja110';sp.dispatchEvent(new Event('change'))"
            )
            save_page()
            submit("曲风测试")
            until("document.querySelector('.consent')?.innerText.includes('开头片段')")
            assert "neuralninja110-music-genre-classifier.hf.space" in js(
                "document.querySelector('.consent').innerText"
            )
            assert "desktop-test-key" not in js("document.body.innerText")
            js("document.querySelector('.consent button').click()")
            until("!document.querySelector('.consent')")
            submit("授权测试")
            until("!!document.querySelector('.consent')")
            assert "desktop-test-key" not in js("document.body.innerText")
            js("document.querySelector('.consent button').click()")
            until("document.body.innerText.includes('未授权')")
            until("!document.querySelector('.consent')")
            js("document.querySelector('.new').click()")
            until("document.querySelector('.examples')?.innerText.includes('生成配乐')")
            js("document.querySelector('footer button').click()")
            until("!!document.querySelector('[data-plugin=mureka]')")
            js("document.querySelector('[aria-label=\"腾讯云 TokenHub\"]').click()")
            until("!document.querySelector('[data-plugin=mureka]')")
            assert not js("document.querySelector('.dialog').innerText.includes('Mureka V9')")
            until("!document.querySelector('.examples').innerText.includes('生成配乐')")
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
            setup = Desktop(Path(tmp), vault=vault, config={})
            for row in setup.info()["plugins"]:
                if row["id"] in ("remote_demo", "genre"):
                    setup.toggle(row["id"], True, row["version"])
            api = Demo(Path(tmp), vault=vault, config={})
            vault.get_password.return_value = "desktop-test-key"
            api._planner = Fake()
        window = create(api)
        errors = []
        webview.start(check, (window, errors))
        assert not errors, errors
        assert not Store(Path(tmp)).enabled()["audio"]
        assert api.plugin_page("tempo")["values"]["seconds"] == 25
        assert (Path(tmp) / "player.txt").read_text() == "loop_player"
        again = Desktop(Path(tmp), config={}, vault=Mock(get_password=Mock(return_value=None)))
        assert again.info()["selection"] == {"playback": "loop_player", "player_ui": "player"}
        assert again.plugin_page("loop_player")["values"]["volume"] == 36
