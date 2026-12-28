# Hugging Face 曲风分类

在「插件管理」中启用「Hugging Face 曲风分类」，重启后选择音频，发送「识别这段录音的曲风」。无需下载模型。

## 选择服务

- **Gradio Spaces** 默认使用 [ardneebwar](https://huggingface.co/spaces/ardneebwar/music-genre-classifier)，还可手动选择 [agnihotrigaurav22](https://huggingface.co/spaces/agnihotrigaurav22/music-genre-classifier) 或 [neuralninja110](https://huggingface.co/spaces/neuralninja110/music-genre-classifier)。三者均已实测可匿名调用。公开服务由第三方维护，可能休眠或排队，不保证长期可用或免费。
- **自定义推理端点** 需要可信的 HTTPS 地址和有调用权限的 Token。使用 [Hugging Face 音频分类协议](https://huggingface.co/docs/inference-endpoints/en/supported_tasks)，以 Bearer 认证提交 FLAC。费用由端点决定。旧配置会保留，切到公开模式后不会读取该 Token。

## 上传与结果

确认后，插件只发送所选音频的开头，默认 10 秒，可调 1 至 30 秒。音频短于上限时会发送全部音频内容。请勿向公开服务上传私密录音。插件不传原文件名、路径或会话内容。拒绝上传或服务不可用时不会自动切换到其他地址。

公开模式把片段编码为单声道 WAV。先上传，再提交预测请求，最后从事件流读取评分。默认服务 ardneebwar 使用 16,000 Hz。仅 neuralninja110 使用 22,050 Hz，其余服务及自定义端点使用 16,000 Hz。插件按分数降序展示至多三种曲风，保留原始评分、服务名、音频来源编号和实际片段时长。评分不能直接解释为分类准确率。

[查看真实接口验收记录](../../docs/genre-acceptance.md)
