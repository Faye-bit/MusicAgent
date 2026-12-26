"""用临时插件验证注册、兼容、启停和无播放器时的行为。"""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock

from app import Desktop
from core.contracts import ToolCall
from core.plugins import Registry
from tests.smoke import sample


class CapabilitiesTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)

    def plugin(self, key, **fields):
        folder = self.base / key
        folder.mkdir()
        data = dict(id=key, name=key, api=2, version="1", network=False, paid=False, **fields)
        (folder / "plugin.json").write_text(json.dumps(data))
        return folder

    def test_ui_only(self):
        folder = self.plugin("minimal", capabilities=["player_ui"])
        (folder / "player.html").write_text("<button>试听</button>")
        # 即使误放了 Python 文件，纯界面插件也不应执行它。
        (folder / "main.py").write_text("raise RuntimeError()")
        self.assertFalse(Registry({}, self.base).loaded)
        reg = Registry({"minimal": True}, self.base)
        self.assertEqual(reg.resolve("player_ui", "missing"), "minimal")
        self.assertFalse(reg.providers("playback"))
        self.assertFalse(reg.tools)

    def test_legacy_and_atomic_registration(self):
        old = self.plugin("classic", player=True)
        new = self.plugin("incomplete", capabilities=["playback", "player_ui"])
        for folder in (old, new):
            (folder / "main.py").write_text("def create_player(settings):return None")
        reg = Registry({"classic": True, "incomplete": True}, self.base)
        self.assertEqual(list(reg.providers("playback")), ["classic"])
        self.assertNotIn("incomplete", reg.loaded)

    def test_switch_off(self):
        def reopen():
            return Desktop(self.base, config={}, vault=Mock(get_password=Mock(return_value=None)))

        app = reopen()
        app.toggle("player", False)
        alternate = reopen()
        self.assertEqual(set(alternate.info()["selection"].values()), {"loop_player"})
        self.assertNotIn("player.listen", alternate._registry.tools)
        alternate.toggle("loop_player", False)
        empty = reopen()
        self.assertFalse(any(empty.info()["selection"].values()))
        self.assertEqual(empty.info()["playerHtml"], "")
        self.assertEqual(empty.playback()["id"], "")
        audio = sample(self.base)
        result = empty._registry.execute(
            ToolCall(tool="audio.clip", inputs=[audio.id], params={"start": 0, "end": 1}),
            {audio.id: audio},
            self.base,
            Event(),
        )
        self.assertTrue((self.base / result.outputs["audio"].file_id).exists())

    def test_one_identity(self):
        reg = Registry({})
        self.assertEqual(set(reg.loaded["player"].capabilities), {"tools", "playback", "player_ui"})
        audio = sample(self.base)
        play = Mock()
        reg.execute(
            ToolCall(tool="player.listen", inputs=[audio.id], params={"seconds": 10}),
            {audio.id: audio},
            self.base,
            Event(),
            playback=play,
        )
        play.assert_called_once_with(audio.id, 10)
        reg.execute(ToolCall(tool="player.stop"), {}, self.base, Event(), playback=play)
        play.assert_called_with("", 0)


if __name__ == "__main__":
    unittest.main()
