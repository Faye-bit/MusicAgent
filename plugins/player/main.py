"""标准播放策略。共享实现不依赖其他插件是否启用。"""
from plugins._shared.sound import Player


def create_player(settings):
    return Player()
