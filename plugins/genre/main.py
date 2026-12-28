"""Hugging Face 托管音频分类。只有用户确认后，才读取并发送音频开头的片段。"""

import io
import json
import time
import math
import re

import httpx
import librosa
import soundfile as sf

from core.contracts import Artifact, Record, ToolResult, ToolSpec

TOOLS = [
    ToolSpec(
        name="genre.classify",
        title="音乐风格分类",
        description="用户要求识别曲风时，将一份音频的开头片段发送至已配置的 Hugging Face 音频分类端点，返回前三个候选风格和评分。",
        params=Record,
        output="analysis",
    )
]

LABELS = {
    "disco": "迪斯科",
    "metal": "金属",
    "reggae": "雷鬼",
    "blues": "布鲁斯",
    "rock": "摇滚",
    "classical": "古典",
    "jazz": "爵士",
    "hiphop": "嘻哈",
    "country": "乡村",
    "pop": "流行",
}


def candidates(rows):
    """按原始模型评分排列，不把前三名重新归一化，也不把评分解释成准确率。"""
    if not isinstance(rows, list) or not rows:
        raise ValueError("未返回候选曲风")
    scores = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("无效的分类结果")
        label, score = row.get("label"), row.get("score")
        if (
            not isinstance(label, str)
            or not 1 <= len(label.strip()) <= 64
            or not label.isprintable()
        ):
            raise ValueError("无效的风格标签")
        if type(score) not in (int, float) or not math.isfinite(score) or not 0 <= score <= 1:
            raise ValueError("无效的模型评分")
        label = label.strip().lower()
        scores[label] = max(scores.get(label, 0), score)
    return [
        dict(label=k, name=LABELS.get(k, k), score=scores[k])
        for k in sorted(scores, key=scores.get, reverse=True)[:3]
    ]


def gradio(base, audio, stop):
    """同一地址完成上传、提交和读取事件。全程匿名，不跟随重定向。"""
    with httpx.Client(base_url=base + "/gradio_api/", timeout=60, follow_redirects=False) as client:
        uploaded = client.post("upload", files={"files": ("sample.wav", audio, "audio/wav")})
        uploaded.raise_for_status()
        path = uploaded.json()[0]
        if not isinstance(path, str) or not path:
            raise ValueError("上传结果无效")
        if stop.is_set():
            raise InterruptedError
        # 只引用刚刚上传的临时文件。一次授权只发起一次分类，不切换到其他 Space。
        submitted = client.post(
            "call/predict", json={"data": [{"path": path, "meta": {"_type": "gradio.FileData"}}]}
        )
        submitted.raise_for_status()
        event = submitted.json()["event_id"]
        if not isinstance(event, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", event):
            raise ValueError("事件编号无效")
        if stop.is_set():
            raise InterruptedError
        deadline = time.monotonic() + 90
        with client.stream("GET", "call/predict/" + event) as stream:
            stream.raise_for_status()
            state = ""
            for line in stream.iter_lines():
                if stop.is_set():
                    raise InterruptedError
                if time.monotonic() > deadline:
                    raise TimeoutError
                if line.startswith("event:"):
                    state = line[6:].strip()
                    if state == "error":
                        break
                # 排队时可能先收到 heartbeat，只有 complete 才包含可用的评分。
                if state == "complete" and line.startswith("data:"):
                    result = json.loads(line[5:])[0]["confidences"]
                    return candidates(
                        [{"label": x["label"], "score": x["confidence"]} for x in result]
                    ), event
    raise ValueError("公开服务未能完成分类")


def run(tool, inputs, params, folder, stop, settings):
    item = inputs[0]
    # 限时解码，重新编码单声道片段，原文件名、路径和标签均不会进入请求。
    # 按所选服务的特征提取频率采样，避免服务端再次升采样。
    target_rate = 22050 if settings.get("space") == "neuralninja110" else 16000
    samples, rate = librosa.load(
        folder / item.file_id, sr=target_rate, mono=True, duration=settings["seconds"]
    )
    if stop.is_set():
        raise InterruptedError
    buffer = io.BytesIO()
    public = settings.get("public_url")
    sf.write(buffer, samples, rate, format="WAV" if public else "FLAC", subtype="PCM_16")
    if stop.is_set():
        raise InterruptedError
    if public:
        ranked, number = gradio(public, buffer.getvalue(), stop)
    else:
        response = httpx.post(
            settings["endpoint"],
            content=buffer.getvalue(),
            headers={
                "Content-Type": "audio/x-flac",
                "Authorization": "Bearer " + settings["token"],
            },
            timeout=60,
            follow_redirects=False,
        )
        number = response.headers.get("x-request-id")
        if not isinstance(number, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", number):
            number = None
        if response.status_code in (400, 401, 403, 404, 415, 422, 429):
            return ToolResult(status="error", error="曲风服务拒绝请求", request_id=number)
        try:
            if not response.is_success:
                raise ValueError
            ranked = candidates(response.json())
        except ValueError:
            return ToolResult(status="unknown", error="无法确认曲风服务结果", request_id=number)
    analysis = Artifact(
        type="analysis",
        format="json",
        name="音乐风格分类",
        source=[item.id],
        content={
            "service": settings.get("space", "自定义推理端点"),
            "candidates": ranked,
            "start_seconds": 0,
            "duration_seconds": round(len(samples) / rate, 4),
        },
    )
    summary = "、".join(f"{r['name']} {r['score']:.1%}" for r in ranked)
    return ToolResult(
        outputs={"analysis": analysis},
        message="候选曲风（模型评分）：" + summary,
        request_id=number,
    )
