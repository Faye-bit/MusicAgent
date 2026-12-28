"""腾讯云同步纯音乐接口。生成请求只发一次，临时下载地址不写入历史。"""

import re

import httpx
import soundfile as sf

from core.contracts import ToolResult, generated, inspect_audio, instrumental, uid

TOOLS = [instrumental("mureka.instrumental", "mureka-music-v9", "Mureka V9", ["Mureka"])]


def download(url, folder, stop):
    """独立下载，绝不把 TokenHub 的 Authorization 转发给文件服务器。"""
    if not isinstance(url, str) or httpx.URL(url).scheme != "https" or httpx.URL(url).userinfo:
        raise ValueError("下载地址无效")
    temp = folder / (uid() + ".part")
    try:
        with httpx.stream("GET", url, timeout=60, follow_redirects=False) as response:
            response.raise_for_status()
            with temp.open("xb") as file:
                for block in response.iter_bytes(65536):
                    if stop.is_set():
                        raise InterruptedError
                    if file.tell() + len(block) > 128 * 1024 * 1024:
                        raise ValueError("音频文件过大")
                    file.write(block)
        # 临时链接可能没有扩展名。用真实文件头决定类型，再交给统一的音频校验。
        fmt = sf.info(temp).format.lower()
        if fmt not in ("mp3", "wav", "flac"):
            raise ValueError("不支持返回的音频格式")
        dest = temp.with_suffix("." + fmt)
        temp.rename(dest)
        try:
            audio = inspect_audio(dest, "Mureka 纯音乐." + fmt)
            audio.role = "instrumental"
            return audio
        except Exception:
            dest.unlink(missing_ok=True)
            raise
    finally:
        temp.unlink(missing_ok=True)


def run(tool, inputs, params, folder, stop, settings):
    model = TOOLS[0].music.id
    # 同步接口会等待生成结束。禁用重定向和自动重发，避免重复提交订单。
    response = httpx.post(
        settings["endpoint"],
        headers={"Authorization": "Bearer " + settings["token"]},
        json={"model": model, "prompt": params.prompt, "n": 1},
        timeout=httpx.Timeout(300, connect=15),
        follow_redirects=False,
    )
    try:
        data = response.json()
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    # 只保存服务返回的短编号，不记录完整响应、密钥或签名链接。
    receipt = next(
        (
            x
            for x in (data.get("request_id"), response.headers.get("x-request-id"), data.get("id"))
            if isinstance(x, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", x)
        ),
        None,
    )
    if response.status_code in (400, 401, 403, 404, 422, 429) or data.get("status") in (
        "failed",
        "cancelled",
    ):
        return ToolResult(
            status="error",
            request_id=receipt,
            error="生成请求未成功，请检查服务地址、密钥、模型开通状态和额度",
        )
    if response.is_success and data.get("status") == "succeeded":
        if report := generated.get():
            report(receipt)
        try:
            if stop.is_set():
                raise InterruptedError
            audio = download(data["choices"][0]["url"], folder, stop)
        except Exception:
            # 即使下载失败，生成本身仍可能已计费。保留编号，不能再发一次生成请求。
            return ToolResult(
                status="save_failed", request_id=receipt, error="生成已返回，未能保存音频"
            )
        return ToolResult(
            outputs={"audio": audio},
            message="已生成一首纯音乐",
            request_id=receipt,
            metadata={"model": model, "watermarked": data.get("watermarked") is True},
        )
    return ToolResult(status="unknown", request_id=receipt, error="生成结果待核实")
