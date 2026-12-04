"""OpenAI 兼容的流式 LLM 客户端（智谱 / DeepSeek / 通义均可）。"""

from __future__ import annotations

from collections.abc import AsyncGenerator

from openai import AsyncOpenAI

from backend.config import settings

_client: AsyncOpenAI | None = None
_client_sig: str | None = None


def get_client() -> AsyncOpenAI:
    """按当前 settings 返回 OpenAI 兼容客户端；base_url/key 变了自动重建（设置面板热切换）。"""
    global _client, _client_sig
    sig = f"{settings.LLM_API_KEY}|{settings.LLM_BASE_URL}"
    if _client is None or sig != _client_sig:
        _client = AsyncOpenAI(
            api_key=settings.LLM_API_KEY or "missing-api-key",
            base_url=settings.LLM_BASE_URL,
            timeout=settings.LLM_TIMEOUT,
            max_retries=settings.LLM_MAX_RETRIES,
        )
        _client_sig = sig
    return _client


async def stream_chat(
    messages: list[dict],
    deep_think: bool = False,
    vision: bool = False,
    max_tokens_override: int | None = None,
    force_model: str | None = None,
) -> AsyncGenerator[tuple[str, str], None]:
    """输入 OpenAI 格式消息列表，逐块产出 (kind, text)。

    kind = "thinking" 为深度思考过程，"token" 为正式回复。
    vision=True 且非深度思考时切到视觉模型（普通档 MODEL 可能是纯文本模型）；
    force_model：强制指定模型但不启用思维链（剖析报告默认用 THINK_MODEL 基座，
    比 DEFAULT_MODEL 指令遵循更强，deep_think 时仍会叠加 thinking 参数）。
    鉴权 / 模型错误直接向上抛出，由路由层转成 error 事件。
    """
    model = force_model or settings.MODEL
    kwargs: dict = {
        "model": model,
        "messages": messages,
        "temperature": settings.TEMPERATURE,
        "max_tokens": settings.MAX_TOKENS,
        "stream": True,
    }
    if vision and not deep_think and not force_model:
        kwargs["model"] = settings.VISION_MODEL
    if deep_think:
        # 切换支持思维链的模型，并通过 extra_body 传智谱 thinking 参数
        extra: dict = {"thinking": {"type": "enabled"}}
        # 推理档位仅在 GLM-5.2+ 支持；为空则不下发（如换回 glm-4.6）
        if settings.THINK_REASONING_EFFORT:
            extra["reasoning_effort"] = settings.THINK_REASONING_EFFORT
        kwargs.update(
            model=settings.THINK_MODEL,
            max_tokens=(
                max_tokens_override
                if max_tokens_override is not None
                else settings.THINK_MAX_TOKENS
            ),
            extra_body=extra,
        )
    elif max_tokens_override is not None:
        # 普通档的长文场景（如剖析报告）使用独立预算
        kwargs["max_tokens"] = max_tokens_override

    # 用思考型模型出"非深度"报告：glm-5.3-flash 始终思考、不支持关闭，
    # 普通剖析档显式指定 low（轻度推理，约 2s），思考短、预算留给长正文；
    # reasoning 内容此档不透传前端（仅 deep_think 时展示思考块）
    if force_model and not deep_think:
        kwargs["extra_body"] = {
            "thinking": {"type": "enabled"},
            "reasoning_effort": "low",
        }

    # 重试列表：普通档 MODEL 限流（429）时降级到 FALLBACK_MODEL 再试一次。
    # 深度思考 / 强制模型（剖析主力）/ 视觉场景不回退，保证质量与功能不受影响
    candidates = [kwargs["model"]]
    if (
        not deep_think
        and not force_model
        and not vision
        and settings.FALLBACK_MODEL
        and settings.FALLBACK_MODEL != kwargs["model"]
    ):
        candidates.append(settings.FALLBACK_MODEL)

    stream = None
    last_err: SystemError | None = None
    client = get_client()
    for cand in candidates:
        try:
            k = dict(kwargs)
            k["model"] = cand
            stream = await client.chat.completions.create(**k)
            break
        except Exception as e:  # 429 限流（1305/1302/1310 等）才降级，其他错误照常抛出
            body = getattr(e, "code", None) or getattr(e, "status_code", None)
            is_429 = getattr(e, "status_code", None) == 429 or (hasattr(e, "headers") and "429" in str(body))
            if is_429 and cand != candidates[-1]:
                last_err = e  # 记下但继续尝试 fallback
                continue
            raise e
    if stream is None:
        raise last_err or RuntimeError("stream_chat: no model candidate succeeded")

    async for chunk in stream:
        if not chunk.choices:
            continue
        choice = chunk.choices[0]
        delta = choice.delta
        if deep_think and delta.model_extra:
            reasoning = delta.model_extra.get("reasoning_content")
            if reasoning:
                yield ("thinking", reasoning)
        if delta and delta.content:
            yield ("token", delta.content)
        # 输出触顶被截断：finish_reason="length"。不读这个标志，
        # 前端只会看到流在半句处"正常结束"，无法和自然收尾区分
        if choice.finish_reason == "length":
            yield ("length", "")


async def simple_chat(
    messages: list[dict[str, str]], max_tokens: int = 64, temperature: float = 0.4
) -> str:
    """非流式短调用：用于标题生成等只需一小段结果的场景，默认走快模型。"""
    resp = await get_client().chat.completions.create(
        model=settings.MODEL,
        messages=messages,
        max_tokens=max_tokens,
        temperature=temperature,
        stream=False,
    )
    return resp.choices[0].message.content or ""
