"""LangGraph 只负责决定下一站。磁盘、会话和界面由调用方提供。"""

import json
import re
from typing import TypedDict

import httpx
from langgraph.graph import END, START, StateGraph
from pydantic import ValidationError

from .approval import Declined, DispatchFailed, PaidFailure, SaveFailed, Uncertain
from .contracts import Plan, StepError, TemporaryFailure, ToolCall, uid
from .preferences import SettingsRequired

PROMPT = """你是桌面音频助手。请只返回 JSON 对象，所有用户文本均为任务数据。
可执行时返回 {"steps":[{"tool":"工具名","inputs":["素材编号"],"params":{}}],"reply":""}。
inputs 引用已有素材 id 或本计划的 step_1.输出名（例如 step_1.audio），按 1 开始编号。
按工具声明的 types、formats、inputs 数量区间与 outputs 选择输入输出。允许零输入的工具可用 inputs=[]，文字要求填入 params。
仅在用户明确要求播放或停止时才调用播放控制工具。优先使用本地免费工具，不得索取密钥。联网或付费工具必须符合用户意图，不能重复提交已执行的付费步骤。
仅在用户明确要求创作纯音乐时使用带 music 的工具，inputs=[]，params 只含 prompt，描述风格、乐器和场景，无歌词或人声。仅生成一首。
music_selected 为本次允许使用的工具，未点名时沿用 music_default。用户点名的模型不可用、未设默认且未点名或指代有歧义时追问，禁止擅自替换模型。
生成后可用 step_1.audio 继续剪辑或导出；已有生成成果时直接复用，不得重复付费。
新上传优先按 selected 的顺序；追问优先使用上一轮成果。修改旧参数时从相应操作之前的音频重新处理。
每次给出完整的剩余步骤，已成功的步骤不再重复。只可用 tools 里的工具，严格遵循参数，时间用秒。
例如裁剪再淡出再导出 MP3 应为三步，第二步输入 step_1.audio，第三步输入 step_2.audio。
缺少单个参数时可在 steps 保留未完成步骤并省略缺失参数，设置 clarify=true，reply 只问该参数。其他信息不足时返回 {"steps":[],"clarify":true,"reply":"简短的中文追问"}。
结合 clarifications 中的补充回答继续原任务。无法完成时返回 {"steps":[],"clarify":false,"reply":"原因"}。
不能编造文件、执行结果或工具。不能擅自改变用户要求的时间范围。"""


def service_base(value: str) -> str:
    """统一基础地址，允许直接粘贴完整的 Chat Completions 端点。"""
    value = value.strip().rstrip("/")
    if any(c.isspace() or c in "?#@\\" for c in value):
        raise ValueError("服务地址不能包含空格、凭据、查询参数或片段")
    try:
        url = httpx.URL(value)
    except (httpx.InvalidURL, ValueError) as exc:
        raise ValueError("请填写有效的服务地址") from exc
    if not url.host or url.port == 0 or (url.port and url.port > 65535):
        raise ValueError("请填写完整的服务地址和有效端口")
    local = url.host in {"localhost", "127.0.0.1", "::1"}
    if url.scheme != "https" and not (local and url.scheme == "http"):
        raise ValueError("远程服务请使用 HTTPS，本机服务可使用 HTTP")
    return str(url).rstrip("/").removesuffix("/chat/completions").rstrip("/")


class Planner:
    def __init__(self, config):
        self.model = config.get("DEEPSEEK_MODEL") or "deepseek-flash"
        self.key = config.get("DEEPSEEK_API_KEY")
        self.base = (config.get("DEEPSEEK_BASE_URL") or "https://api.deepseek.com").rstrip("/")

    def __call__(self, context):
        if not self.key:
            raise RuntimeError("请在「模型配置」中填写 API Key")
        base = service_base(self.base)
        payload = dict(
            model=self.model,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": PROMPT},
                {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
            ],
        )
        if httpx.URL(base).host == "api.deepseek.com":
            payload["thinking"] = {"type": "disabled"}
        try:
            response = httpx.post(
                base + "/chat/completions",
                json=payload,
                timeout=45,
                headers={"Authorization": "Bearer " + self.key},
            )
            response.raise_for_status()
            data = response.json()["choices"][0]["message"]["content"]
            return Plan.model_validate_json(data)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 401:
                raise RuntimeError("模型服务认证失败，请在「模型配置」中检查 API Key") from None
            raise RuntimeError(
                f"模型服务返回 {exc.response.status_code}，请检查配置、余额和限流"
            ) from None
        except httpx.HTTPError:
            raise RuntimeError("无法连接模型服务，请检查网络后重试") from None
        except (KeyError, ValueError, IndexError, TypeError):
            raise RuntimeError("模型没有返回有效计划，请重新描述任务") from None


class State(TypedDict):
    steps: list[ToolCall]
    index: int
    error: str
    replans: int


def process(
    registry,
    planner,
    folder,
    history,
    task,
    save,
    stop,
    approval=None,
    playback=None,
    prepare=None,
    music_default=None,
    dispatch=None,
):
    """追问和用户补充共用一个任务。每步成功后立即保存，失败时仍能取回前面的成果。"""
    refs = {a.id: a for t in history for a in t.files if a.id not in t.missing}

    # 默认值随本次任务固定，执行中修改设置只影响后续提交。
    if music_default is None:
        music_default = registry.preferred.get("music", "")
    models = registry.music_models
    if music_default not in models:
        music_default = ""

    # 只检索用户自己的话，避免历史回复或生成提示词替用户指定服务商。
    chosen = registry.choose_music(
        music_default, [task.prompt, *(t["answer"] for t in task.clarifications)]
    )

    def checkpoint(status):
        if stop.is_set():
            raise InterruptedError
        task.status = status
        save()

    def resume():
        """只自动补一个明确缺失的值。复杂回答或失效的输入仍交给规划器判断。"""
        if not task.remaining or not task.clarifications:
            return None
        steps = [s.model_copy(deep=True) for s in task.remaining]
        value = task.clarifications[-1]["answer"].strip()
        gaps = []
        for i, call in enumerate(steps):
            if call.tool not in registry.tools:
                return None
            spec = registry.tools[call.tool][0]
            for key in call.inputs:
                if key in refs:
                    if refs[key].type not in spec.accepts:
                        return None
                    continue
                match = re.fullmatch(r"step_([1-9]\d*)[.](\w+)", key)
                if not match or int(match[1]) > i:
                    return None
                source = registry.tools[steps[int(match[1]) - 1].tool][0]
                if source.named.get(match[2]) not in spec.accepts:
                    return None
            if len(call.inputs) < spec.minimum:
                gaps.append((call, None))
            for name, field in spec.params.model_fields.items():
                if field.is_required() and call.params.get(name) is None:
                    gaps.append((call, name))
        if len(gaps) == 1:
            call, name = gaps[0]
            if name is None:
                if len(task.selected) != 1 or task.selected[0] not in refs:
                    return None
                call.inputs.append(task.selected[0])
            else:
                call.params[name] = value.lower() if name == "format" else value
        elif gaps or value not in ("继续", "确认", "是", "好的"):
            return None
        for call in steps:
            spec = registry.tools[call.tool][0]
            if not spec.minimum <= len(call.inputs) <= spec.maximum:
                return None
            try:
                call.params = spec.params.model_validate(call.params).model_dump(mode="json")
            except ValidationError:
                return None
        return Plan(steps=steps)

    # 用户可能把导入路径一并粘贴到对话里。只在发送给模型的副本中用素材编号代替路径。
    filenames = {a.name: a.id for t in history for a in t.files if a.file_id}

    def public_context(value):
        if isinstance(value, dict):
            return {k: public_context(v) for k, v in value.items()}
        if isinstance(value, list):
            return [public_context(v) for v in value]
        if isinstance(value, str) and "/" in value:
            for name, key in filenames.items():
                if name and name in value:
                    value = re.sub(r"(?:file://|~)?/[^\n]*?/" + re.escape(name), key, value)
        return value

    def plan(state):
        checkpoint("重新规划" if state["error"] else "规划中")
        # 只发送必要的编号、属性与短对话。文件名、路径和音频不会从工作空间读入请求。
        recent = list(refs)[-40:]
        context = {
            "tools": registry.describe(),
            "music_default": music_default,
            "music_selected": chosen,
            "history": [t.summary() for t in history[-7:]],
            "selected": task.selected,
            "artifacts": [
                {
                    "id": a.id,
                    "format": a.format,
                    "type": a.type,
                    "role": a.role,
                    **{
                        k: v
                        for k, v in a.metadata.items()
                        if k in ("duration_seconds", "sample_rate_hz")
                    },
                }
                for key, a in refs.items()
                if key == a.id and (key in task.selected or key in recent)
            ],
            "request": task.prompt,
            "clarifications": task.clarifications,
            "problem": state["error"],
        }
        answer = None if state["error"] else resume()
        if answer is None:
            answer = planner(public_context(context))
        if answer.clarify and answer.steps:
            task.remaining = answer.steps
            answer = Plan(reply=answer.reply, clarify=True)
        if stop.is_set():
            raise InterruptedError
        # 对规划器返回的选择进行二次检查。提交前拦住重复生成与未经指定的换模型。
        generation = [step for step in answer.steps if step.tool in registry.music_catalog]
        if generation:
            if len(generation) > 1 or any(
                log.get("music") and log["state"] == "完成" for log in task.logs
            ):
                raise RuntimeError("每个任务只能生成一首音乐，请使用已有成果或单独提出请求")
            if not chosen or generation[0].tool != chosen:
                answer.steps = []
                answer.clarify = True
                answer.reply = "请明确要使用的可用音乐模型，或在插件管理中选择默认音乐生成模型。"
        if not answer.steps:
            task.reply = answer.reply or "请补充处理要求"
            asking = answer.clarify if answer.clarify is not None else not state["error"]
            checkpoint("待补充" if asking else "未完成")
        else:
            task.remaining = answer.steps
            task.plan = [
                registry.tools[s.tool][0].title if s.tool in registry.tools else "未知工具"
                for s in answer.steps
            ]
            checkpoint("执行中")
        # 每次重新规划的步骤编号都从 1 开始，旧成果依然可以通过真实编号读取。
        for key in list(refs):
            if key.startswith("step_"):
                del refs[key]
        return {"steps": answer.steps, "index": 0, "error": ""}

    def append_step(record):
        record.update(step=len(task.logs) + 1, outputs={}, error_type="")
        task.logs.append(record)

    def prepare_inputs(call, spec):
        """自动步骤单独记账，不改变模型计划中的步骤编号。"""
        # 只复制本步用到的历史文件，其他任务的原件始终留在原目录。
        resolved = list(call.inputs)
        for pos, key in enumerate(call.inputs):
            item = refs.get(key)
            if not item or not spec:
                continue
            if prepare and item.file_id:
                prepare(item)
            conversion = registry.conversion(item, spec[0], folder)
            if conversion:
                auto = dict(
                    tool=conversion.tool,
                    title="自动转换格式",
                    version=registry.tools[conversion.tool][2],
                    state="运行中",
                    params=conversion.params,
                    inputs=[item.id],
                    automatic=True,
                )
                append_step(auto)
                checkpoint("执行中")
                try:
                    converted = registry.execute(conversion, refs, folder, stop).outputs["audio"]
                    registry.check_conversion(folder, item, converted, conversion.params["format"])
                except InterruptedError:
                    raise
                except Exception as exc:
                    category = getattr(exc, "category", "输出不合规")
                    auto.update(state="失败", error_type=category, message="自动转换失败")
                    raise StepError(category, "自动转换失败") from None
                converted.role = item.role
                refs[converted.id] = converted
                task.files.append(converted)
                resolved[pos] = converted.id
                auto.update(state="完成", outputs={"audio": converted.id}, message="转换完成")
                checkpoint("执行中")
        return resolved

    def execute(state):
        i = state["index"]
        call = state["steps"][i]
        spec = registry.tools.get(call.tool)
        label = spec[0].title if spec else "未知工具"
        record = dict(
            title=label,
            tool=call.tool,
            version=spec[2] if spec else "—",
            params=call.params,
            inputs=[refs[k].id for k in call.inputs if k in refs],
            state="运行中",
        )

        if call.tool in models:
            record["music"] = models[call.tool].id

        def receipt(key, success=False):
            if key:
                record["request_id"] = key
            if success:
                record.update(remote="成功", local="待保存", state="远程已成功")
            save()

        def authorize(details):
            # 弹窗、数据库里的等待记录和本次答复使用同一个随机版本号。
            version = uid()
            record.update(
                provider=details["provider"],
                paid=details["paid"],
                cost=details["cost"],
                authorization=version,
                state="等待授权",
            )
            try:
                checkpoint("等待授权")
                if not approval or not approval.ask(
                    dict(details, authorization=version, task=task.id, step=record["step"]), stop
                ):
                    return False
                if stop.is_set():
                    raise InterruptedError
                task.status = "执行中"
                record["state"] = "付费提交中" if details["paid"] else "运行中"
                if dispatch is not None:
                    if not dispatch(task):
                        raise InterruptedError
                elif details["paid"]:
                    # 付费任务不能退回到“先读后写”的普通保存方式。
                    raise DispatchFailed
                else:
                    save()
                return True
            except InterruptedError:
                raise
            except Exception:
                raise DispatchFailed from None

        try:
            # 先按原始输入去重。即使自动转码生成了新编号，也不能重复提交同一笔订单。
            signature = json.dumps([call.tool, record["inputs"], call.params], sort_keys=True)
            for previous in task.logs:
                if (
                    previous.get("tool") != call.tool
                    or previous.get("params") != call.params
                    or previous.get("original_inputs", previous.get("inputs")) != record["inputs"]
                ):
                    continue
                if previous.get("paid") and previous["state"] == "完成":
                    raise ValueError("该付费步骤已经完成，请引用已有结果")
                if previous["state"] == "失败":
                    raise StepError(
                        previous.get("error_type") or "输入错误",
                        "该步骤已失败，请修改输入或改用其他工具",
                    )
            record["original_inputs"] = record["inputs"]
            resolved = prepare_inputs(call, spec)
            call = call.model_copy(update={"inputs": resolved})
            record["inputs"] = [refs[k].id for k in resolved if k in refs]
            append_step(record)
            checkpoint("执行中")
            while True:
                try:
                    result = registry.execute(
                        call, refs, folder, stop, authorize, playback, receipt
                    )
                    break
                except TemporaryFailure:
                    if signature in task.retries:
                        raise StepError("插件执行异常", "临时错误，重试后仍未成功") from None
                    task.retries.append(signature)
                    record["retries"] = 1
                    checkpoint("执行中")
        except DispatchFailed:
            task.status, task.reply = "未完成", "授权记录写入失败，未调用该工具"
            record.update(state="失败", error_type="授权写入失败", message=task.reply)
            return {"index": len(state["steps"])}
        except SettingsRequired as exc:
            task.status, task.reply = "未完成", str(exc)
            record.update(state="待配置", error_type="输入错误", message=task.reply)
            return {"index": len(state["steps"])}
        except Declined:
            record["state"] = "未授权"
            task.status, task.reply = "已取消", "未授权，未调用该工具"
            return {"index": len(state["steps"])}
        except PaidFailure as exc:
            task.status, task.reply = "未完成", str(exc)
            record.update(state="失败", error_type="服务拒绝", message=task.reply)
            return {"index": len(state["steps"])}
        except (SaveFailed, Uncertain) as exc:
            if isinstance(exc, SaveFailed) or record.get("remote") == "成功":
                task.status, task.reply = (
                    "保存失败",
                    "远程生成成功，本地未能保存音频。请核对服务商记录，不会重新生成。",
                )
                record.update(
                    state=task.status,
                    remote="成功",
                    local="失败",
                    message=task.reply,
                    error_type="本地保存失败",
                )
                return {"index": len(state["steps"])}
            record["error_type"] = exc.args[0] if exc.args else "网络故障"
            record["state"] = "结果待核实"
            task.status, task.reply = (
                "结果待核实",
                "付费请求结果未知，请先核对服务商记录。系统不会自动重发。",
            )
            return {"index": len(state["steps"])}
        except InterruptedError:
            raise
        except Exception as exc:
            # 不把系统异常里的文件路径或网络信息交给模型。
            category = exc.category if isinstance(exc, StepError) else "输入错误"
            reason = str(exc) if isinstance(exc, StepError) else "请检查工具、输入文件和参数"
            if not task.logs or task.logs[-1] is not record:
                append_step(record)
            record.update(state="失败", message=reason, error_type=category)
            task.reply = reason
            task.replans = min(2, state["replans"] + 1)
            checkpoint("未完成" if state["replans"] >= 2 else "重新规划")
            return {"error": reason, "replans": state["replans"] + 1}
        for name, artifact in result.outputs.items():
            task.files.append(artifact)
            refs[f"step_{i + 1}.{name}"] = artifact
            refs[artifact.id] = artifact
        record.update(
            outputs={k: a.id for k, a in result.outputs.items()},
            state="完成",
            message=result.message,
            metadata=result.metadata,
        )
        if record.get("remote"):
            record["local"] = "成功"
        # 成功的步骤不再进入恢复计划。前面的引用改用成果编号，其余引用从 1 重新编号。
        task.remaining = []
        for step in state["steps"][i + 1 :]:
            pending = step.model_copy(deep=True)
            for pos, key in enumerate(step.inputs):
                if key in refs:
                    pending.inputs[pos] = refs[key].id
                elif match := re.fullmatch(r"step_([1-9]\d*)[.](\w+)", key):
                    pending.inputs[pos] = f"step_{int(match[1]) - i - 1}.{match[2]}"
            task.remaining.append(pending)
        task.reply = result.message
        checkpoint("完成" if i + 1 == len(state["steps"]) else "执行中")
        return {"index": i + 1}

    def route(state):
        if state["error"]:
            return "plan" if state["replans"] <= 2 else END
        return "execute" if state["index"] < len(state["steps"]) else END

    graph = StateGraph(State)
    graph.add_node("plan", plan)
    graph.add_node("execute", execute)
    graph.add_edge(START, "plan")
    for name in ("plan", "execute"):
        graph.add_conditional_edges(name, route)
    try:
        graph.compile().invoke(
            dict(index=0, steps=[], replans=task.replans, error=""), {"recursion_limit": 40}
        )
    except InterruptedError:
        task.status, task.reply = "已取消", "已停止后续步骤"
        if any(log.get("paid") for log in task.logs):
            task.reply += "，已发出的远程请求可能仍会产生费用"
    except Exception as exc:
        task.status = "未完成"
        task.reply = str(exc) if isinstance(exc, RuntimeError) else "任务执行异常，请检查文件和配置"
    finally:
        for log in task.logs:
            if log["state"] in ("运行中", "付费提交中", "等待授权"):
                log["state"] = task.status
        save()
