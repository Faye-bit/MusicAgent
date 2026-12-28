# 插件开发与验证

![插件架构与调用关系](plugins.svg)

[编辑架构图](plugins.drawio) · [接口定义](../core/contracts.py) · [清单与配置](../core/preferences.py) · [加载和执行](../core/plugins.py)

## 选择入口

| 想验证什么 | 从哪里开始 | 如何看到效果 |
| --- | --- | --- |
| 旧版插件是否仍能运行 | [音频编辑](../plugins/audio) | 导入音频后要求裁剪并转换格式 |
| 自动生成设置表单 | [速度估算](../plugins/tempo) | 在插件管理中修改分析时长上限 |
| 自定义设置页和播放器替换 | [循环播放器](../plugins/loop_player) | 分别选择播放引擎和界面，播放时将进度拖到末尾前一秒 |
| 联网授权、凭据和多输出 | [远程文本分析示例](../plugins/remote_demo) | 用本机演示服务分别拒绝、允许一次请求 |

每个插件占用一个目录。复制示例后，让目录名、清单的 `id` 和工具名前缀一致，使用小写字母开头，后续可包含数字和下划线。插件依赖由开发者说明，用户手动安装到项目虚拟环境。新插件默认禁用，启动时仅扫描清单。确认来源后启用并重启，再打开设置。

## 一个身份，多项能力

插件编号是注册、启停和配置的共同依据。插件的 `capabilities` 数组列出它提供的能力，每个名字只填一次。

| 能力 | 插件需要提供 | 使用方 |
| --- | --- | --- |
| `tools` | `main.py` 的 `TOOLS` 和 `run` | 任务规划器和执行器 |
| `settings` | 清单中的 `settings` 字段，可选 `settings.html` | 插件管理 |
| `playback` | `main.py` 的 `create_player(settings)` | 试听控制 |
| `player_ui` | 自包含的 `player.html` | 原始音频、中间文件和最终结果的试听区域 |

例如标准播放器声明 `["tools","playback","player_ui"]`，循环播放器声明 `["settings","playback","player_ui"]`。每个插件只有一个开关。已启用的插件必须通过全部入口检查才会注册。未声明的能力不会自动加入。纯页面插件无需 Python 文件。插件作者只能组合主程序已支持的能力类型。

发行包的 [defaults.json](../plugins/defaults.json) 指定初始启用项和推荐实现。第三方插件无需修改它，也不能在自己的清单中给自己授予默认启用权限。用户的启停选择优先于发行包配置。未声明能力的旧清单继续按原有工具、设置和 `player: true` 规则解析，旧的五参数工具仍可运行。

## 主程序提供的默认选项

| 插件能力 | 插件设置页 | 关闭当前提供者时 |
| --- | --- | --- |
| 播放引擎 | 设为默认播放引擎 | 停止试听，选择其他可用引擎 |
| 播放界面 | 设为默认播放界面 | 切换到其他可用界面。没有界面时停止试听 |
| 音乐生成 | 本插件的模型列表与默认服务开关 | 清空默认服务，不自动转到其他付费服务 |

默认选项由主程序根据已加载的能力生成。即使播放器没有自定义设置，主程序也会提供设置入口。保存后每种能力仅有一个默认提供者。只有一个播放器时，可以从列表停用它。没有音乐生成服务时，首页隐藏配乐快捷入口。

用户关闭插件后，新任务不再选择其工具，已提交任务保留原有工具清单。重启后才实际加载或卸载插件。插件配置、密钥与上次选择的型号独立保留，重新启用音乐插件时需要手动恢复默认服务。

## 声明设置

在 `plugin.json` 使用 `api: 2`。以下示例只展示设置部分。完整清单见[速度估算插件](../plugins/tempo/plugin.json)。

```json
{
  "id": "mytool", "name": "示例工具", "version": "1.0.0",
  "api": 2, "network": false, "paid": false,
  "capabilities": ["tools", "settings"],
  "settings": [
    {"key":"seconds","label":"分析秒数","type":"number","default":30,"min":5,"max":120,"required":true},
    {"key":"mode","label":"分析模式","type":"select","options":["快速","完整"],"default":"快速"}
  ]
}
```

支持 `text`、`number`、`select`、`boolean`、`url`、`password`。主程序按字段生成表单并校验。普通值保存在应用数据目录下的 `plugins/<插件编号>.json`，密码按插件编号、服务商、地址和字段名区分，使用 macOS 钥匙串。写入失败时只在内存中保存新密码。留空沿用对应地址已有的密码，不会回填旧值。不要将密钥写入清单、普通字段、任务参数、文件或返回结果。

需要独立布局时，将 `custom` 设为 `true` 并提供单文件 [settings.html](../plugins/loop_player/settings.html)。页面使用内联样式和脚本，在受限的 iframe 中运行。主程序单独绘制地址和密码字段。子页面只接收本插件的其他字段，不能要求主程序直接写入配置。

1. 等待父窗口发送 `{type:"init",values:{...}}`，用普通字段初始化控件。
2. 编辑时向父窗口发送 `{type:"edit",values:{...}}`。主程序检查窗口来源、消息类型和字段名。
3. 用户在外层点击保存后，Python 再校验字段和范围。返回或关闭窗口会丢弃未保存的草稿。

## 工具和数据交接

在 `main.py` 里提供 `TOOLS` 和 `run(tool, inputs, params, folder, stop, settings)`。最后一项是本次调用的配置快照。旧版 `api: 1` 使用五参数入口，不接收配置。

- `ToolSpec` 的 `minimum`、`maximum` 定义 0 到 12 份输入的数量范围，`accepts` 列出可接收的类型，`formats` 可限制扩展名。零输入工具使用空列表，把文字要求声明为参数，参考远程示例。
- 文件以 `folder / item.file_id` 读取。音频导入支持 PCM WAV、MP3 和 FLAC。文本、分析、MIDI、乐谱、图片和文档根据已加载工具开放相应扩展名。自定义类型请显式指定格式。主程序负责传递文件，解析内容由工具完成。
- `Artifact` 的 `content` 和 `file_id` 二选一。文本可以直接传字符串，结构化内容使用字典或列表。大文件写到工作空间，用 `uid()` 生成新的编号，文件名为编号加扩展名。音频可调用 `inspect_audio` 读取实际时长和采样率。
- 单输出沿用 `output="audio"` 等写法。多输出用 `outputs={"summary":"text","details":"analysis"}`。返回的 `ToolResult.outputs` 必须与声明逐项匹配。下游通过 `step_1.summary` 和 `step_1.details` 分别引用。格式不兼容时先检查是否可以安全转换。
- 插件只能声明自己实际支持的能力。工作目录、密钥和音频原件无需提供给规划模型。历史中可能包含用户的提示词、工具参数和摘要，插件不得在摘要中附上敏感数据。

## 联网和付费

带有 `network: true` 或 `paid: true` 的工具必须提供 `provider`。用 `cost` 描述单次费用，无法估算时注明未知。清单中 `paid` 表示该插件可能收费。可在 `public_urls` 对应的选择字段中，用 `free_options` 明确列出免费的选项。仅当字段生效且选中免费项时，才免除该插件的付费提示，上传授权仍然保留。一次确认仅对应一次工具提交，插件不应在加载、打开设置或确认前请求服务，也不得在内部自动重发付费请求。

```mermaid
flowchart TD
    A[校验输入并读取配置快照] --> B{联网或付费}
    B -->|否| C[本地执行]
    B -->|是| D[展示服务商、输入、设置和费用]
    D -->|拒绝或取消| E[停止，未调用插件]
    D -->|仅允许本次| F[记录授权，付费时先持久化提交状态]
    F --> G[按已确认的参数执行]
    G -->|有效结果| H[保存各项命名输出]
    G -->|付费结果不明| I[结果待核实，停止调度]
    F -->|付费提交中异常退出| I
    C --> H
```

授权仅对当前步骤的配置快照有效。重复点击或过期的确认不会批准下一步。付费调用抛出异常或无法验证结果时，系统保守地标记为“结果待核实”，不自动重试。用户需先查看服务商记录。已发出的请求可能无法撤销。规划模型本身仍按模型配置单独调用。

**信任边界**　插件 Python 代码与主程序在同一进程中运行。上述约束对遵守接口的插件生效，授权弹窗无法拦截恶意代码自行访问网络或本机文件。只启用可信插件。自定义设置页的浏览器限制不隔离 Python 代码。

## 播放器替换

### 引擎

声明 `playback` 后，在 `main.py` 提供 `create_player(settings)`。每次开始新试听时，主程序使用该插件的配置创建实例。点击播放控件不会发起模型请求。

| 方法 | 约定 |
| --- | --- |
| `start(path, seconds)` | 打开主程序解析好的本地文件，从指定秒数播放 |
| `seek(seconds)` | 跳到指定时间 |
| `position()` | 返回实际秒数，播放结束返回 `None` |
| `stop()` | 停止并释放当前实例 |

只换界面会保留引擎和播放进度。切换引擎会停止当前试听。两个选择分别保存在应用数据目录的 `player.txt`、`player-ui.txt`，沿用旧版引擎选择。重启时优先采用用户上次选择的有效实现，其次为发行包推荐项，再按插件目录名称排序取首个可用项。缺少任一能力时，界面提示启用插件，编辑和导出仍可使用。

[标准播放器](../plugins/player/main.py) 同时声明工具和播放引擎。它的控制工具用 `outputs={}` 表示不产生文件，返回 `ToolResult` 的 `playback` 字段。播放操作必须引用本步骤唯一的音频输入，停止操作不需要素材。主程序将请求交给当前选中的引擎。禁用该插件后，它提供的对话工具也会停用。

### 只用两个文件替换播放界面

创建 `plugins/simple_view/plugin.json`。

```json
{
  "id": "simple_view", "name": "简洁试听", "version": "1.0",
  "api": 2, "network": false, "paid": false,
  "capabilities": ["player_ui"]
}
```

在同一目录创建 `player.html`。以下页面只依赖浏览器内置功能。

```html
<!doctype html>
<meta charset="utf-8">
<button type="button">播放</button>
<span></span>
<script>
  const button = document.querySelector('button')
  button.onclick = () => parent.postMessage({type:'toggle'}, '*')
  window.onmessage = event => {
    if (event.source !== parent || event.data?.type !== 'state') return
    const state = event.data
    button.textContent = state.playing ? '停止' : '播放'
    document.querySelector('span').textContent = state.name
    parent.postMessage({type:'resize', height:44}, '*')
  }
</script>
```

打开应用，在插件管理中启用“简洁试听”，重启后进入该插件的设置，打开“设为默认播放界面”并保存。无需重新构建 Vue。完整示例见[标准界面](../plugins/player/player.html)和[深色界面](../plugins/loop_player/player.html)。

| 消息 | 方向与含义 |
| --- | --- |
| `state` | 主程序发送文件名 `name`、格式 `format`、采样率 `rate`、秒数 `duration` 和 `position`、播放状态 `playing`、紧凑布局标志 `compact` |
| `toggle` | 子页面请求播放当前音频或停止当前试听 |
| `seek` | 子页面用 `seconds` 请求跳转。未播放时从该位置开始试听 |
| `resize` | 子页面用 `height` 申请 32 至 240 像素的区域高度 |

插件页面通过带 `sandbox="allow-scripts"` 的 iframe 承载。使用内联样式和脚本，渲染文件名用 `textContent`。主程序校验消息来源，绑定当前音频，限制可接受的命令。文件路径、密钥、素材内容和其他音频编号不传入播放页面。复用和另存仍由主程序管理。

## 清单与扩展数据

内置插件在 `plugin.json` 中列出 `tools` 和 `extensions`。开发者可以在插件开发环境中用 `[tool.declaration() for tool in TOOLS]` 生成前者。加载器逐项核对名称、说明、参数结构、输入数量与类型、格式、命名输出、重试与转换声明。未写 `tools` 的旧插件仍可从 Python 入口读取定义。显式声明但不一致时，整个插件不注册。

下面是编号为 `meter` 的插件可以放入 `extensions` 数组的一项。

```json
{
  "name": "meter.beats",
  "description": "每一拍相对音频起点的秒数",
  "structure": {
    "type": "array",
    "items": {"type": "number", "minimum": 0}
  }
}
```

工具用 `outputs={"beats": "meter.beats"}` 声明输出，其他插件用 `accepts=["meter.beats"]` 接收。类型名以提供者编号开头。缺少提供者、重复注册或结构无效时，相关插件会停用。所有目录扫描后才检查依赖，目录顺序不影响结果。自定义类型需要显式注册，旧插件若使用未登记的类型名，需补上声明。

`structure` 使用自包含的 JSON Schema 2020-12，不支持引用。输入与输出都要校验。内联数据检查 `content`，文件检查 `metadata`，文件内部格式由插件自行解析。`Artifact.role` 可以区分人声、伴奏等用途，单份音频编辑时沿用原用途。

## 任务执行与恢复

![任务执行与恢复](execution.svg)

[可编辑执行流程图](execution.drawio) · [离线验证用例](../tests/workflow.py)

| 情况 | 执行器的处理 |
| --- | --- |
| 缺少信息 | 规划器返回空步骤和 `clarify=true`，暂停任务。同一会话的下一次提交作为补充回答，保留原编号、已有成果与计数。非追问的空计划使用 `clarify=false`。 |
| 引用旧文件 | 在当前任务目录按需创建副本。旧版会话目录仍可读取。插件继续使用 `folder / item.file_id`。 |
| 音频格式不匹配 | 仅选择声明 `auto_targets` 的免费本地工具，优先 WAV。自动转 FLAC 限于 16 位或 24 位整数录音。核实格式、采样率、声道和位深后交给下游。自动步骤不占用计划中的步骤编号。 |
| 临时失败 | 只在 `retry_safe=True` 且不付费时响应 `TemporaryFailure` 或 `status="temporary"`，同一调用最多重试一次。联网操作仍需重新授权。普通错误进入重新规划，最多两次。 |
| 付费结果未知 | 保留提交记录和已取得的请求编号，停止调度。核对服务商记录后再决定是否发起新任务。 |

`ToolResult` 默认状态为 `success`。成功时用 `outputs` 返回成果、`message` 提供摘要、`metadata` 记录执行信息。失败时用 `error` 说明原因，状态可选 `error`、`temporary`、`unknown`，不要同时返回成果。服务商编号填入 `request_id`。示例插件从响应体或响应头读取编号，步骤详情会显示它。请求编号和执行元数据不加入规划器的历史摘要。任何字段都不可写入密钥。

## 接入音乐生成模型

![纯音乐生成与模型选择](music.svg)

[编辑流程图](music.drawio) · [腾讯云实现](../plugins/mureka/main.py) · [完整清单](../plugins/mureka/plugin.json)

音乐模型复用工具接口。每个模型对应一个工具，完整工具名是桌面端保存的选项。一个插件可以声明多个模型，多个插件也可以提供同一个模型。开发者可用以下代码声明工具。

```python
from core.contracts import instrumental

TOOLS = [instrumental("example.compose", "model-id", "示例模型", ["示例别名"])]
```

1. 在 `plugin.json` 中启用 `tools` 和 `settings`，声明服务商、联网及计费行为，配置接口地址和密码字段。用 `[tool.declaration() for tool in TOOLS]` 生成清单的 `tools` 数组。未启用的插件不执行入口代码。
2. 实现 `run(tool, inputs, params, folder, stop, settings)`。输入文件列表为空，`params.prompt` 提供描述。通过工具名选择对应模型，使用独立的服务凭据。插件自行处理同步请求或异步查询。付费生成只提交一次。
3. 将结果写入当前任务目录，使用 `inspect_audio` 读取文件并设置 `role="instrumental"`。返回 `ToolResult(outputs={"audio": audio}, request_id=编号, message="生成完成")`。服务商明确拒绝时使用 `error`，无法确认生成或保存结果时使用 `unknown`。不要将临时下载链接和凭据写入返回值。
4. 重启后在插件管理中启用并配置。在插件设置里选择型号，打开「设为默认音乐生成服务」并保存，或在对话中使用模型名、别名或完整工具名。模型名冲突时可用完整工具名区分。切换默认选项只影响后续提交。

同一协议的服务可复用插件实现和配置表单。不同协议由插件负责适配，核心只处理选择、授权和音频成果。运行 `.venv/bin/python -m unittest tests.music` 可用测试目录中的第二个服务验证模型选择，无需真实密钥。

## 生成与曲风分类的交接

![音乐生成与曲风分类](genre.svg)

[编辑流程图](genre.drawio) · [曲风分类插件](../plugins/genre/README.md) · [联合测试](../tests/music.py)

规划器把生成步骤的 `step_1.audio` 传给 `genre.classify`。执行器先保存音频，再为分类步骤单独读取设置和请求授权。清单中的 `upload` 说明上传内容，弹窗同时显示本次输入和时长设置。授权后，插件在内存中提取片段并向端点提交。返回的 `analysis` 通过 `source` 关联原音频。取消分类不会删除已有成果。

插件的 `when` 条件同时用于界面显示和后端配置校验。公开模式只读取服务选择和片段时长，主程序从清单的 `public_urls` 取得目标地址，用于授权和实际提交。自定义模式使用独立地址及凭据。旧版已有端点配置仍指向原服务。公开模式的一次分类包含上传、提交和接收事件三个 HTTP 请求，授权只针对选中的站点。

## 任务结束后的文件处理

将需要留存的文件作为工具输出返回。主程序保留任务记录中的所有文件，追问与重新规划期间暂缓清理。临时文件用 `uid()` 生成的 16 位小写十六进制编号命名，支持 `.tmp`、`.part` 和 `.tmp.wav`、`.tmp.mp3`、`.tmp.flac`。插件仍应在正常返回或遇到异常时主动清理临时文件。

| 任务目录内的文件 | 结束或重启发现中断时的处理 |
| --- | --- |
| 已登记的输入和输出，包括中间成果 | 保留 |
| 从其他任务或旧版会话目录借来的副本 | 原件存在且内容相同时删除副本 |
| 符合临时文件命名约定且未登记的文件 | 删除 |
| 未知文件、符号链接和子目录 | 跳过 |
