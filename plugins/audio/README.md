# 音频编辑插件

使用 imageio-ffmpeg 提供的可执行文件。导入和输出检查使用 SoundFile。依赖随项目安装。

| 工具 | 参数 | 处理结果 |
| --- | --- | --- |
| audio.clip | start、end，单位为秒 | 截取指定片段 |
| audio.fade | fade_in、fade_out，单位为秒 | 在片段两端渐变音量 |
| audio.gain | db，范围为 −80 至 24 | 调整音量 |
| audio.concat | 按次序传入 2 至 12 份音频 | 首尾拼接 |
| audio.mix | 同时传入 2 至 12 份音频 | 从头叠加，保留最长时长 |
| audio.convert | format 为 wav、mp3 或 flac | 转换格式 |

编辑步骤默认生成 16 位 PCM WAV。需要其他格式时在末尾调用转换工具。每一步生成独立文件并以 `audio` 为输出名。例如第二步可通过 `step_1.audio` 引用第一步的结果。
