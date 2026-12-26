"""替换示例复用系统播放实现，改变循环和音量策略。也可以自行实现四个播放方法。"""

from plugins._shared.sound import Player


def create_player(settings):
    return Player(volume=settings["volume"] / 100, loop=settings["repeat"])
