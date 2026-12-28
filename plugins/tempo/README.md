# 速度估算插件

这是一个可复制的本地分析插件。主程序载入 librosa 后，工具默认读取所选音频的前 90 秒，可通过自动生成的设置表单修改时长上限，返回带来源编号的 `analysis` 输出。静音等缺少稳定节拍的输入返回 `tempo_bpm: null`。首次分析可能因编译计算函数而稍慢。

## 如何新增工具

1. 复制本目录到 `plugins/mytool/`，在 `plugin.json` 里将 `id` 改为 `mytool`，填写名称和版本。目录编号只使用小写英文字母、数字和下划线，首字符为字母。
2. 在 `main.py` 的 `TOOLS` 中声明 `mytool.estimate`，并将清单中 `tools` 的工具名同步改为 `mytool.estimate`。工具名、简明说明、参数类、输入数量范围和输出类型会传给规划器。参数类继承 `Record`，没有额外参数时直接使用 `Record`。
3. 在 `run(tool, inputs, params, folder, stop, settings)` 中通过 `folder / inputs[0].file_id` 读取副本。文件按请求顺序排列。长任务应定期检查 `stop.is_set()`。如参数不合适，抛出带有简短中文原因的 `ValueError`，不要包含本机路径。
4. 返回 `ToolResult(outputs={"analysis": data}, message="结果摘要")`。界面显示摘要，数据对象记录来源和数值。若要输出音频，请参考 [音频编辑插件](../audio/main.py)。
5. 将额外依赖写入插件自己的 requirements.txt，手动安装到项目虚拟环境。启动后在插件管理中启用并重启。可暂时停用原速度插件，再发送“估算这段音频的速度”验证调用。

第二版接口使用 settings 读取插件自己的配置。多输出和联网授权请参考[插件开发说明](../../docs/plugins.md)。插件与应用共享进程和权限，清单仅用于筛选，无法限制任意 Python 代码的行为。
