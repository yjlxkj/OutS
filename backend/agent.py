"""Agent 主循环：系统提示词 + 历史记忆 + RAG 上下文 -> 流式回复。

事件流（供路由层转 SSE）：
    ("session", session_id)   新会话 id（首条消息时产生）
    ("token", 文本增量)       逐字输出
    ("done",  完整回复)       结束
"""

from __future__ import annotations

import asyncio
import base64
import logging
import re
from collections.abc import AsyncGenerator, Coroutine
from datetime import date
from pathlib import Path

from backend import db
from backend.config import PROJECT_ROOT, settings
from backend.llm import simple_chat, stream_chat
from backend.retriever import RETRIEVER
from backend.search import get_search_provider

logger = logging.getLogger("outd")

_PROMPTS_DIR = PROJECT_ROOT / "prompts"

# SSE 收尾任务（标题生成 / 滚动摘要）必须后台跑：它们是额外的 LLM 调用，
# 若挡在 done 之后等连接关闭，前端按钮会一直禁用（撞超时/限流时长达数十秒）。
# 模块级集合持有引用，避免任务被事件循环回收；完成后自动摘除。
_BG_TASKS: set[asyncio.Task] = set()


def _spawn_bg(coro: Coroutine) -> None:
    task = asyncio.create_task(coro)
    _BG_TASKS.add(task)
    task.add_done_callback(_BG_TASKS.discard)

# 网络搜索触发词（正则）：只有用户问的明显是时效性信息时才联网
_WEB_SEARCH_RE = re.compile(settings.WEB_SEARCH_TRIGGER)


def _need_web_search(query: str) -> bool:
    """命中触发词、且是短查询才走联网——长消息是倾诉不是查证，不搜。"""
    return bool(
        settings.WEB_SEARCH_ENABLE
        and _WEB_SEARCH_RE.search(query)
        and len(query) <= 80
    )


# ---------- 图片（多模态） ----------

# 历史消息里的图片最多带给模型的张数（从近往前取）：
# 图片按 token 计费且占用上下文，旧图只留最近两张够追问"图里那个…"
_HISTORY_IMAGE_BUDGET = 2

_IMG_MIME = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}


def _image_to_data_url(url_path: str) -> str | None:
    """/images/xxx.jpg 形式的服务端路径 -> base64 data URL；非法/缺失返回 None。"""
    if not isinstance(url_path, str) or not url_path.startswith("/images/"):
        return None
    # Path.name 剥掉任何目录成分，防穿越
    fp = settings.DATA_DIR / "images" / Path(url_path).name
    if not fp.is_file():
        logger.warning("image not found on disk: %s", url_path)
        return None
    mime = _IMG_MIME.get(fp.suffix.lower(), "image/jpeg")
    data = base64.b64encode(fp.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{data}"


def _image_blocks(paths: list[str]) -> list[dict]:
    """图片路径列表 -> OpenAI 多模态 image_url content blocks（读失败的跳过）。"""
    blocks = []
    for p in paths or []:
        data_url = _image_to_data_url(p)
        if data_url:
            blocks.append({"type": "image_url", "image_url": {"url": data_url}})
    return blocks


def _load_prompt_text(file_name: str) -> str:
    """读取 prompts/ 目录下的外置提示词文件（去掉首尾空白）。"""
    return (_PROMPTS_DIR / file_name).read_text(encoding="utf-8").strip()


def _load_system_prompt() -> str:
    text = settings.SYSTEM_PROMPT_FILE.read_text(encoding="utf-8")
    return text.replace("{current_date}", date.today().isoformat()).strip()


# RAG 注入前缀 / 后缀 / 深度思考指令 —— 文本一律外置在 prompts/ 目录，代码只负责加载与注入
_DEEP_THINK_DIRECTIVE = _load_prompt_text("deep_think.md")
_DEEP_THINK_PURE_DIRECTIVE = _load_prompt_text("deep_think_pure.md")
_RAG_PREFIX_FIRST_TURN = _load_prompt_text("rag_first_turn.md")
_RAG_REF_HEADER = _load_prompt_text("rag_ref_header.md")
_RAG_REF_FOOTER = _load_prompt_text("rag_ref_footer.md")
# 首轮会话标题生成指令
_TITLE_PROMPT = _load_prompt_text("title.md")
# 滚动背景摘要维护指令（把掉出近期窗口的旧消息浓缩成背景备忘）
_SUMMARY_INSTRUCTION = _load_prompt_text("summary.md")


def _clean_title(raw: str, fallback: str) -> str:
    """清洗模型给出的标题；不合格时回退为用户原话截断。"""
    if not raw:
        return fallback[:20]
    line = raw.strip().splitlines()[0].strip()
    line = line.lstrip("#>*：: ").strip()
    line = line.strip("\"'“”‘’《》【】 ").strip()
    for prefix in ("标题：", "标题:"):
        if line.startswith(prefix):
            line = line[len(prefix):].strip()
    # 标题只留汉字/字母/数字，顺手清掉模型偷加的逗号、引号等
    line = "".join(ch for ch in line if ch.isalnum() or "一" <= ch <= "龥")
    # 不含任何汉字，视为模型输出了怪东西，回退
    if not line or not any("一" <= ch <= "龥" for ch in line):
        return fallback[:20]
    return line[:20]


# 标题里出现这些套路词就要求模型重来一次
_TITLE_BAD_WORDS = (
    "之旅", "之问", "之思", "小记", "漫谈", "探讨", "探寻", "追寻",
    "启示录", "进行时", "泪湿", "枕边",
)


async def _generate_title(user_message: str, reply_text: str) -> str:
    """让模型概括这段对话的标题；回复只取前 600 字，够定调即可。"""
    prompt = _TITLE_PROMPT.replace("{user}", user_message[:500]).replace(
        "{assistant}", (reply_text or "（暂无回应）")[:600]
    )
    # 只用单条 user 消息：实测该接口会丢弃第二条 system 消息
    raw = await simple_chat([{"role": "user", "content": prompt}])
    title = _clean_title(raw, fallback=user_message)
    # 撞套路词：带具体反馈重试一次，仍不行就接受首轮结果
    if any(w in title for w in _TITLE_BAD_WORDS):
        retry_prompt = (
            f"{prompt}\n\n你刚才起的「{title}」不合格：像文章栏目名、有套路词。"
            "重起一个：不许用意义、探寻、追寻、思考、之问这类抽象词，"
            "从用户描述的具体画面、动作、东西里挑一个来写（比如他提到的上班、机器、空房间、夜晚），"
            "像日记里随手写的一个短语。只输出标题："
        )
        raw2 = await simple_chat(
            [{"role": "user", "content": retry_prompt}], temperature=0.8
        )
        title2 = _clean_title(raw2, fallback=title)
        if not any(w in title2 for w in _TITLE_BAD_WORDS):
            title = title2
    return title


async def _bg_set_title(session_id: str, user_message: str, reply_text: str) -> None:
    """后台生成并写入会话标题（失败静默保留原话标题，前端下次刷新侧栏可见）。"""
    try:
        title = await _generate_title(user_message or "图片", reply_text)
        if title:
            db.touch_session(session_id, title=title)
    except Exception:
        logger.warning("background title generation failed", exc_info=True)


async def _refresh_memory(session_id: str) -> None:
    """回复结束后，把掉出近期窗口的旧消息增量并入滚动背景摘要。

    - 最近 HISTORY_LIMIT 条保留原文，窗口之外的旧消息才进摘要；
    - covered_count 之前的已摘要过，本次只处理新掉出的一段（稳态下每轮 2 条）；
    - 老会话首次启用时一次性追平全部旧段；
    - 在主回复流结束之后执行，任何失败只记日志，用户无感。
    """
    try:
        all_msgs = db.get_all_history(session_id)
        keep = settings.HISTORY_LIMIT
        old = all_msgs[:-keep] if len(all_msgs) > keep else []
        summary, covered = db.get_memory(session_id)
        if len(old) <= covered:
            return
        lines = []
        for m in old[covered:]:
            speaker = "他" if m["role"] == "user" else "outsider"
            # 单条封顶，避免极长消息把摘要调用的输入撑爆
            lines.append(f"{speaker}：{m['content'][:600]}")
        user_block = (
            f"已有背景备忘：\n{summary or '（暂无）'}\n\n"
            f"需要并入的对话（按时间顺序）：\n{chr(10).join(lines)}\n\n"
            "输出更新后的背景备忘："
        )
        new_summary = (
            await simple_chat(
                [
                    {"role": "system", "content": _SUMMARY_INSTRUCTION},
                    {"role": "user", "content": user_block},
                ],
                max_tokens=900,
                temperature=0.3,
            )
        ).strip()
        if new_summary:
            db.upsert_memory(session_id, new_summary, len(old))
    except Exception as exc:
        logger.warning("memory refresh failed (session=%s): %s", session_id, exc)


def _build_messages(
    history: list[dict],
    user_message: str,
    rag_context: str,
    deep_think: bool = False,
    summary: str = "",
    images: list[str] | None = None,
) -> tuple[list[dict], bool]:
    system = _load_system_prompt()
    if summary:
        # 更早对话的浓缩备忘：放人格之后、RAG 之前，要求模型当已知背景自然接住
        system += (
            "\n\n【更早的背景】\n"
            "下面是更早对话的浓缩备忘——当作你本来就知道的事，需要时自然接住，"
            "不必逐条复述，也不要提及这份备忘的存在：\n" + summary
        )
    if rag_context:
        is_first_turn = not any(m.get("role") == "assistant" for m in history)
        if is_first_turn:
            # 首轮：只注入"关怀 + 问事件"的指令，外置资料仅作内部理解
            system += "\n\n" + _RAG_PREFIX_FIRST_TURN + "\n\n" + rag_context
        else:
            # 规则和示范放在 RAG 段落之后，占据近因位置
            system += (
                "\n\n" + _RAG_REF_HEADER + "\n\n" + rag_context + "\n\n" + _RAG_REF_FOOTER
            )
    if deep_think:
        system += "\n\n" + _DEEP_THINK_DIRECTIVE
    messages: list[dict] = [{"role": "system", "content": system}]

    # 历史图片预算：从最近一条往前数，最多保留 _HISTORY_IMAGE_BUDGET 张。
    # keep = {(历史下标, 图下标)}；被淘汰的旧图不发给模型（气泡里仍可回看）
    keep: set[tuple[int, int]] = set()
    budget = _HISTORY_IMAGE_BUDGET
    for i in range(len(history) - 1, -1, -1):
        imgs = history[i].get("images") or []
        for j in range(len(imgs) - 1, -1, -1):
            if budget <= 0:
                break
            keep.add((i, j))
            budget -= 1
        if budget <= 0:
            break

    has_vision_images = False
    for i, m in enumerate(history):
        kept_paths = [
            p for j, p in enumerate(m.get("images") or []) if (i, j) in keep
        ]
        blocks = _image_blocks(kept_paths)
        if blocks:
            has_vision_images = True
            messages.append(
                {
                    "role": m["role"],
                    "content": [
                        {"type": "text", "text": m["content"] or "（图片）"},
                        *blocks,
                    ],
                }
            )
        else:
            messages.append({"role": m["role"], "content": m["content"]})

    # 当前轮图片
    cur_blocks = _image_blocks(images or [])
    if cur_blocks:
        has_vision_images = True

    content = user_message
    text_part = content or "（用户发来一张图片，没有配文字）"
    if cur_blocks:
        messages.append(
            {
                "role": "user",
                "content": [{"type": "text", "text": text_part}, *cur_blocks],
            }
        )
    else:
        messages.append({"role": "user", "content": content})
    return messages, has_vision_images


async def _run_analyze(
    session_id: str, all_history: list[dict], deep_think: bool
) -> AsyncGenerator[tuple[str, str], None]:
    """「剖析这段对话」：汇总全部用户原话 → pure.md 分析引擎出会诊报告。

    与普通对话的区别：不带近期窗口、不收摘要（全部原话本身就是完整素材）、
    不存用户消息、不联网、不生成标题；报告以 kind="analyze" 落库。
    """
    user_turns = [
        m["content"].strip()
        for m in all_history
        if m["role"] == "user" and m["content"].strip()
    ]
    # 没有任何用户发言：不硬剖析（前端按钮本就禁用，这是兜底）；
    # 停手句同样以 analyze 落库，保证前端所见与历史一致
    if not user_turns:
        reply = "这段对话里还没有你说过的话——先聊几句，攒够了观点再剖析。"
        db.add_message(session_id, "assistant", reply, kind="analyze")
        yield ("token", reply)
        yield ("done", reply)
        return

    transcript = "\n".join(f"· {t}" for t in user_turns)

    # 观点检索：全部原话拼成一段（封顶 3000 字够命中镜片），走剖析口径
    rag_context = ""
    if RETRIEVER is not None:
        try:
            rag_context = await RETRIEVER.retrieve(
                transcript[:3000], [], True, summary=""
            )
        except Exception as exc:
            logger.warning("RAG retrieve failed in analyze, fallback: %s", exc)

    system = (_PROMPTS_DIR / "pure.md").read_text(encoding="utf-8")
    system = system.replace("{current_date}", date.today().isoformat()).strip()
    if rag_context:
        # 与剖析口径一致：资料只取概念骨架，严禁模仿教材干预语气
        system += (
            "\n\n以下资料供你内部参考：只提取概念、机制和分析框架，"
            "严禁模仿其中的语气句式或照搬原文，禁止暴露检索：\n\n" + rag_context
        )
    if deep_think:
        system += "\n\n" + _DEEP_THINK_PURE_DIRECTIVE

    messages = [
        {"role": "system", "content": system},
        {
            "role": "user",
            "content": (
                "以下是用户在当前这段对话里说过的全部原话，按时间顺序、以 · 分隔。"
                "这是一次主动发起的会诊：先判断这些话里有没有成形的观点或因果归因——"
                "若通篇只是寒暄、应答、无意义碎句（如“在吗”“哈哈”“今天天气不错”），"
                "只输出你规则里规定的那一句停手话，严禁凑镜片、严禁把话题摘要当观点；"
                "有成形观点，才提取他反复表达的观点与模式，再按规则剖析。"
                "剖析报告必须是连贯的长文：每一条观点都展开成几百字的完整分析段落，"
                "全篇写透写厚，严禁提纲式短句、严禁把分析步骤名当小标题。\n\n" + transcript
            ),
        },
    ]

    # 会诊报告是长文：普通档/深度档分别用独立的大预算，避免被日常上限截断。
    # 模型固定用 THINK_MODEL 基座（新一代、指令遵循更强，撑得起长报告）：
    # 不开深度思考时它作为普通快模型出报告；开启时再叠加思维链。
    analyze_budget = (
        settings.ANALYZE_THINK_MAX_TOKENS
        if deep_think
        else settings.ANALYZE_MAX_TOKENS
    )

    full_reply: list[str] = []
    truncated = False
    async for kind, piece in stream_chat(
        messages,
        deep_think=deep_think,
        max_tokens_override=analyze_budget,
        force_model=settings.THINK_MODEL,
    ):
        if kind == "thinking":
            yield ("thinking", piece)
            continue
        if kind == "length":
            truncated = True
            continue
        full_reply.append(piece)
        yield ("token", piece)

    reply_text = "".join(full_reply).strip()
    db.add_message(session_id, "assistant", reply_text, kind="analyze")
    # 截断提示必须在 done 之前：done 是最后一个事件，之后连接立即关闭
    if truncated:
        logger.warning("analyze report truncated (session=%s)", session_id)
        yield ("notice", "剖析报告达到长度上限被截断。")
    # 滚动摘要后台刷新，不拖住连接（否则前端按钮要多等一轮 LLM 调用）
    _spawn_bg(_refresh_memory(session_id))
    yield ("done", reply_text)


async def run_agent(
    session_id: str | None,
    user_message: str,
    deep_think: bool = False,
    analyze: bool = False,
    web_search: bool = False,
    images: list[str] | None = None,
) -> AsyncGenerator[tuple[str, str], None]:
    # 1. 会话与记忆：首条消息自动建会话；
    #    前端带着已被外部删除的 session_id 来时（如测试库被清理），
    #    也自动重建，否则 add_message 会触发外键约束、整条请求报错
    if not session_id or not db.session_exists(session_id):
        session_id = db.create_session()
        yield ("session", session_id)

    # 1. 上下文：全量历史切成两段——最近 HISTORY_LIMIT 条带原文，
    #    更早的读滚动背景摘要；前端带着已删除的 session_id 来时自动重建会话
    all_history = db.get_all_history(session_id)

    # 1.5 「剖析这段对话」会诊分支：不取近期窗口，把全部用户原话一次性交给
    #     pure.md 分析引擎；不存用户消息、不联网、不改标题，只落一条 analyze 报告
    if analyze:
        async for ev in _run_analyze(session_id, all_history, deep_think):
            yield ev
        return

    summary, _covered = db.get_memory(session_id)
    history = all_history[-settings.HISTORY_LIMIT:]

    # 2. RAG 检索：哲学/心理学/输出方式三个库按相关性注入；
    #    摘要一并拼进检索语料，让十几轮前的老话题仍能命中对应镜片
    rag_context = ""
    # 纯图片无文字：没有可检索的提问，跳过 RAG（人格仍由 system 提示词保证）
    if RETRIEVER is not None and user_message.strip():
        try:
            rag_context = await RETRIEVER.retrieve(
                user_message, history, False, summary=summary
            )
        except Exception as exc:
            # 不静默吞掉：检索一旦异常，RAG 会悄悄整体失效，必须在日志留痕
            logger.warning("RAG retrieve failed, fallback to no-context: %s", exc)
            rag_context = ""

    # 2.5 网络搜索：时效性查询（"藤本树新出了什么"）取活资料。
    #     搜索后端由 SEARCH_PROVIDER 配置决定（zhipu / none，可扩展其他家）；
    #     前端"网络搜索"按钮开启时强制联网，未开启时命中触发词自动联网。
    #     结果只作内部资料拼进 RAG 上下文，不改流式流程；无 Provider 或失败均静默降级
    if (
        settings.WEB_SEARCH_ENABLE
        and user_message.strip()
        and (web_search or _need_web_search(user_message))
    ):
        provider = get_search_provider()
        if provider is None:
            logger.warning("web search disabled: no provider configured")
        else:
            try:
                web_text = await provider.search(user_message)
                if web_text:
                    rag_context = rag_context + "\n\n【网络资料】\n" + web_text
            except Exception as exc:
                logger.warning("web search failed, fallback to no-web-context: %s", exc)

    # 3. 先落库用户消息（含图片路径）；首条消息顺便设置会话标题（纯图时先留默认）
    db.add_message(session_id, "user", user_message, images=images)
    if not all_history and user_message.strip():
        db.touch_session(session_id, title=user_message)

    # 4. 组装上下文并流式调用模型；含图时普通档自动切视觉模型
    messages, has_vision_images = _build_messages(
        history,
        user_message,
        rag_context,
        deep_think,
        summary=summary,
        images=images,
    )
    full_reply: list[str] = []
    truncated = False
    async for kind, piece in stream_chat(
        messages, deep_think=deep_think, vision=has_vision_images
    ):
        # thinking 事件直接透传给前端，不落库、不算正式回复
        if kind == "thinking":
            yield ("thinking", piece)
            continue
        if kind == "length":
            truncated = True
            continue
        full_reply.append(piece)
        yield ("token", piece)

    # 5. 回复落库（即使中途为空也保存）
    reply_text = "".join(full_reply).strip()
    db.add_message(session_id, "assistant", reply_text)
    # 截断提示在 done 之前发出
    if truncated:
        logger.warning("reply truncated by max_tokens (session=%s)", session_id)
        yield ("notice", "回复达到长度上限被截断，可让它分段继续。")

    # 6. 首轮标题 + 滚动摘要都是额外 LLM 调用，一律后台执行：
    #    done 之后不得再 await，否则连接不关、前端按钮一直禁用。
    #    标题写库后由前端延迟补刷侧栏拿到，不推 title 事件。
    if not all_history:
        _spawn_bg(_bg_set_title(session_id, user_message, reply_text))
    _spawn_bg(_refresh_memory(session_id))
    yield ("done", reply_text)