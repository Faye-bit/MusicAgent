"""默认播放器与替换插件使用相同入口。系统声音对象只在插件里创建。"""

from AppKit import NSSound


class Player:
    def __init__(self, volume=1.0, loop=False):
        self.sound = None
        self.volume = volume
        self.loop = loop

    def start(self, path, seconds):
        sound = NSSound.alloc().initWithContentsOfFile_byReference_(str(path), True)
        if not sound:
            raise ValueError("无法读取音频")
        self.sound = sound
        sound.setVolume_(self.volume)
        sound.setLoops_(self.loop)
        self.seek(seconds)
        if not sound.play():
            raise ValueError("无法开始试听")

    def seek(self, seconds):
        self.sound.setCurrentTime_(max(0, min(seconds, self.sound.duration())))

    def position(self):
        # 0 秒也是有效位置，只有 None 表示播放已结束。
        return self.sound.currentTime() if self.sound and self.sound.isPlaying() else None

    def stop(self):
        if self.sound:
            self.sound.stop()
            self.sound = None


def create_player(settings):
    return Player()
