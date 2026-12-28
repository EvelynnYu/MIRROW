"""ElevenLabs 语音合成。

AI 的语音目前只用英文。这里不做语言判断，交给 AI 按工具说明写英文；
即使收到中文也照原样合成，不拦截、不改写。

- 短文本（单请求上限内）输出 mp3；
- 超长文本按句切段，逐段请求 mp3 后本地解码拼成 WAV。
  （PCM 输出格式只对 Pro 档开放，免费档只能用 mp3，所以拼接在本地做。）
- API Key 只从环境变量读取，不写日志、不进设置快照、不回显。
"""
from __future__ import annotations

import io
import logging
import os
import re

import httpx

logger = logging.getLogger(__name__)

_API_BASE = "https://api.elevenlabs.io"
_DEFAULT_MODEL = "eleven_v4"
_EXPRESSIVE_MODELS = frozenset({"eleven_v4", "eleven_v3"})
_DEFAULT_VOICE_SETTINGS = {
    "stability": 0.5,
    "similarity_boost": 0.75,
    "style": 0.0,
    "use_speaker_boost": True,
}
_CHUNK_LIMIT = 3000  # 单请求字符上限（模型侧 5000，留余量）
_TIMEOUT = httpx.Timeout(90.0, connect=15.0)

# 朗读文本清洗：只去掉不该念出来的排版与内部标记。
# 方括号标签一律保留——`[sighs]`、`[breath]` 这类是 v3 的声音标签，不是控制标记。
_SPEECH_STRIP = [
    re.compile(r"```[\s\S]*?```"),                       # 围栏代码
    re.compile(r"`[^`\n]*`"),                            # 行内代码
    re.compile(r"<[^>\n]{1,200}>"),                      # 类 HTML/meta 标记
    re.compile(r"\[(?:TOOL_CALL|NATURAL_LANGUAGE|voice)[^\]]*\]", re.IGNORECASE),
    re.compile(r"【[^】]{0,40}生成模型[^】]*】"),           # 模型来源回声
    re.compile(r"https?://\S+"),                         # 网址
    re.compile(r"^\s{0,3}(?:[-+*]|\d{1,3}[.)])\s+", re.MULTILINE),  # 列表符号
    re.compile(r"^#{1,6}\s*", re.MULTILINE),             # 标题井号
    re.compile(r"^\s{0,3}>\s?", re.MULTILINE),           # 引用符号
    re.compile(r"(\*\*|__|~~)+"),                        # 强调/删除线标记
]


def clean_for_speech(text: str) -> str:
    """去掉排版和内部标记，保留可朗读正文与声音标签。"""
    for pattern in _SPEECH_STRIP:
        text = pattern.sub("", text or "")
    # 将全角方括号里的英文表演标签规范为半角 []，避免影响 v4 演绎
    text = re.sub(r"[［【]\s*([A-Za-z][A-Za-z0-9 ,.'\-]{0,60})\s*[］】]", r"[\1]", text)
    return text.strip()


class ElevenLabsError(RuntimeError):
    """语音合成失败。消息面向 AI 与日志，不携带凭据。"""


def _api_key() -> str:
    key = (os.getenv("ELEVENLABS_API_KEY") or "").strip()
    if not key:
        raise ElevenLabsError("ElevenLabs Key 未配置")
    return key


def voice_id() -> str:
    value = (os.getenv("ELEVENLABS_VOICE_ID") or "").strip()
    if not value:
        raise ElevenLabsError("ElevenLabs 音色未配置")
    return value


def model_id() -> str:
    return (os.getenv("ELEVENLABS_MODEL_ID") or "").strip() or _DEFAULT_MODEL


def cache_tag() -> str:
    """缓存身份：换音色或模型后，旧引擎的音频不能被复用。"""
    try:
        return f"elevenlabs:{voice_id()}:{model_id()}"
    except ElevenLabsError:
        return "elevenlabs:unconfigured"


def split_text(text: str, limit: int = _CHUNK_LIMIT) -> list[str]:
    """按句切段，单段不超过 limit 字符；超长单句硬切。"""
    text = (text or "").strip()
    if not text:
        return []
    if len(text) <= limit:
        return [text]

    units = re.findall(
        r"[^.!?\n。！？]*[.!?。！？]+[\s]*|[^.!?\n。！？]+$|\n+",
        text,
    ) or [text]
    chunks: list[str] = []
    buffer = ""
    for unit in units:
        while len(unit) > limit:
            if buffer:
                chunks.append(buffer)
                buffer = ""
            # 超长单句：优先在最近的空格处断开，避免把英文单词切成两半
            cut = unit.rfind(" ", max(0, limit - 200), limit)
            if cut <= 0:
                cut = limit
            chunks.append(unit[:cut])
            unit = unit[cut:].lstrip()
        if len(buffer) + len(unit) > limit:
            chunks.append(buffer)
            buffer = ""
        buffer += unit
    if buffer.strip():
        chunks.append(buffer)
    return [chunk.strip() for chunk in chunks if chunk.strip()]


async def _request(chunk: str, output_format: str) -> bytes:
    url = f"{_API_BASE}/v1/text-to-speech/{voice_id()}"
    model = model_id()
    payload: dict = {
        "text": chunk,
        "model_id": model,
    }
    if model not in _EXPRESSIVE_MODELS:
        payload["voice_settings"] = dict(_DEFAULT_VOICE_SETTINGS)
    headers = {
        "xi-api-key": _api_key(),
        "Content-Type": "application/json",
        "Accept": "audio/mpeg",
    }
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT, trust_env=True) as client:
            response = await client.post(
                url, params={"output_format": output_format}, json=payload, headers=headers
            )
    except httpx.TimeoutException as exc:
        raise ElevenLabsError("语音服务响应超时") from exc
    except httpx.HTTPError as exc:
        raise ElevenLabsError(f"语音服务连接失败：{type(exc).__name__}") from exc

    if response.status_code != 200:
        raise ElevenLabsError(_describe_error(response))
    if len(response.content) <= 100:
        raise ElevenLabsError("语音服务返回空音频")
    return response.content


def _describe_error(response: httpx.Response) -> str:
    """把上游错误翻译成短中文。额度不足可能是 401/403/429 之一，先看响应体判断。"""
    detail_obj = None
    try:
        detail_obj = response.json().get("detail")
    except Exception:
        detail_obj = None

    if isinstance(detail_obj, dict):
        code = str(detail_obj.get("status") or detail_obj.get("code") or "")
        message = str(detail_obj.get("message") or "")
        if "quota" in code.lower() or "quota" in message.lower():
            return "ElevenLabs 额度已用完，请到账号里查看"
        text = message[:200]
    elif isinstance(detail_obj, str):
        text = detail_obj[:200]
    else:
        text = response.text[:200]

    if response.status_code == 401:
        return "ElevenLabs Key 无效（401）"
    if response.status_code == 429:
        return "ElevenLabs 频率受限或额度不足（429）"
    suffix = f"：{text}" if text else ""
    return f"语音合成失败（HTTP {response.status_code}）{suffix}"


def _decode_mp3(data: bytes) -> tuple["object", int]:
    """mp3 字节 → (float32 单声道采样数组, 采样率)。"""
    import numpy as np
    import soundfile as sf

    audio, rate = sf.read(io.BytesIO(data), dtype="float32")
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    return np.asarray(audio, dtype="float32"), int(rate)


def _concat_to_wav(parts: list[tuple["object", int]]) -> bytes:
    import numpy as np
    import soundfile as sf

    rate = parts[0][1]
    audio = np.concatenate([p[0] for p in parts])
    buffer = io.BytesIO()
    sf.write(buffer, audio, rate, format="WAV", subtype="PCM_16")
    return buffer.getvalue()


async def synthesize(text: str) -> tuple[bytes, str]:
    """文字 → AI 英文音频。返回 (audio_bytes, ext)，ext 为 "mp3" 或 "wav"。"""
    text = clean_for_speech(text)
    if not text:
        raise ElevenLabsError("语音文本为空")
    chunks = split_text(text)
    if not chunks:
        raise ElevenLabsError("语音文本为空")
    if len(chunks) == 1:
        audio = await _request(chunks[0], "mp3_44100_128")
        return audio, "mp3"
    decoded = [_decode_mp3(await _request(chunk, "mp3_44100_128")) for chunk in chunks]
    return _concat_to_wav(decoded), "wav"
