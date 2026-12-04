"""对话与会话 HTTP 接口。"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import re
import uuid

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from backend import db
from backend.agent import run_agent
from backend.config import settings

logger = logging.getLogger("outd")

router = APIRouter()


class ChatRequest(BaseModel):
    # 纯图片消息允许没有文字；analyze=True（剖析对话）时也允许为空
    message: str = ""
    session_id: str | None = None
    deep_think: bool = False
    # analyze=True：不发送新消息，改为对当前会话全部用户发言出会诊报告
    analyze: bool = False
    web_search: bool = False
    # 已上传图片的服务端路径，如 ["/images/xxx.jpg"]
    images: list[str] = Field(default_factory=list)


class UploadPayload(BaseModel):
    # 前端 canvas 压缩后的 data URL：data:image/jpeg;base64,...
    image: str


class SessionPatch(BaseModel):
    title: str | None = None
    pinned: bool | None = None


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


@router.post("/api/chat")
async def chat(req: ChatRequest):
    if not req.message.strip() and not req.images and not req.analyze:
        raise HTTPException(status_code=422, detail="消息和图片至少要有一个")

    async def event_stream():
        settings.refresh()  # 设置面板改过配置后每轮热生效
        session_id = req.session_id
        try:
            async for kind, payload in run_agent(
                session_id,
                req.message,
                req.deep_think,
                req.analyze,
                req.web_search,
                req.images,
            ):
                if kind == "session":
                    session_id = payload
                    yield _sse({"type": "session", "session_id": payload})
                elif kind == "thinking":
                    yield _sse({"type": "thinking", "content": payload})
                elif kind == "token":
                    yield _sse({"type": "token", "content": payload})
                elif kind == "done":
                    yield _sse({"type": "done", "session_id": session_id})
                elif kind == "notice":
                    yield _sse({"type": "notice", "content": payload})
                elif kind == "title":
                    yield _sse({"type": "title", "content": payload})
        except Exception as exc:  # 模型 / 网络错误统一转 error 事件
            logger.exception("chat stream failed")
            text = str(exc)
            # 常见鉴权错误给出可操作提示
            if "401" in text:
                text = "模型密钥无效或已过期，请检查 config.env 中的 LLM_API_KEY。"
            elif "1211" in text or "model" in text.lower():
                text = f"模型调用失败：{text}（请检查 DEFAULT_MODEL 是否正确）"
            yield _sse({"type": "error", "content": text})

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/api/sessions")
async def sessions():
    return {"sessions": db.list_sessions()}


@router.get("/api/sessions/{session_id}/messages")
async def session_messages(session_id: str):
    return {"session_id": session_id, "messages": db.get_messages(session_id)}


@router.patch("/api/sessions/{session_id}")
async def patch_session(session_id: str, req: SessionPatch):
    """重命名 / 置顶或取消置顶。"""
    if not db.session_exists(session_id):
        raise HTTPException(status_code=404, detail="会话不存在")
    if req.title is not None:
        db.rename_session(session_id, req.title.strip())
    if req.pinned is not None:
        db.set_pinned(session_id, req.pinned)
    return {"ok": True}


@router.delete("/api/sessions/{session_id}")
async def remove_session(session_id: str):
    try:
        db.delete_session(session_id)
        return {"ok": True}
    except Exception as exc:
        logger.exception("delete session failed")
        raise HTTPException(status_code=500, detail=str(exc))


@router.get("/api/health")
async def health():
    return {"status": "ok"}


# ---------------- 图片上传（零依赖：前端压缩成 data URL，后端解码落盘） ----------------

_UPLOAD_RE = re.compile(r"^data:image/(jpeg|png|webp);base64,(.+)$", re.S)
_MAX_UPLOAD_BYTES = 5 * 1024 * 1024  # 前端已压缩，这里只做最后防线
_IMG_MAGIC = {
    "jpeg": (b"\xff\xd8\xff", ".jpg"),
    "png": (b"\x89PNG\r\n\x1a\n", ".png"),
    "webp": (b"RIFF", ".webp"),
}


@router.post("/api/upload")
async def upload_image(payload: UploadPayload):
    m = _UPLOAD_RE.match(payload.image.strip())
    if not m:
        raise HTTPException(status_code=400, detail="仅支持 jpeg/png/webp 的 base64 图片")
    kind, b64 = m.group(1), m.group(2)
    try:
        raw = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(status_code=400, detail="base64 解码失败")
    if not raw or len(raw) > _MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=400, detail="图片为空或超过 5MB")
    magic, ext = _IMG_MAGIC[kind]
    if not raw.startswith(magic):
        raise HTTPException(status_code=400, detail="文件内容与图片类型不符")
    images_dir = settings.DATA_DIR / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    name = uuid.uuid4().hex + ext
    (images_dir / name).write_bytes(raw)
    return {"path": f"/images/{name}", "bytes": len(raw)}


# ---------------- 设置面板（普通用户在页面里换 API / 模型 / 搜索，无需改配置文件） ----------------

class SettingsPayload(BaseModel):
    settings: dict[str, str] = {}


class SettingsTestPayload(BaseModel):
    base_url: str
    api_key: str
    model: str


@router.get("/api/settings")
async def get_settings():
    settings.refresh()
    return {
        "LLM_BASE_URL": settings.LLM_BASE_URL,
        "LLM_API_KEY": settings.LLM_API_KEY,
        "MODEL": settings.MODEL,
        "THINK_MODEL": settings.THINK_MODEL,
    }


@router.post("/api/settings")
async def save_settings(payload: SettingsPayload):
    db.save_settings(payload.settings)
    settings.refresh()
    return {"ok": True}


@router.post("/api/settings/test")
async def test_settings(payload: SettingsTestPayload):
    """用页面填写的配置（未保存）发一次最小请求验证连通性。"""
    import time

    from openai import AsyncOpenAI

    client = AsyncOpenAI(
        api_key=payload.api_key, base_url=payload.base_url, timeout=15, max_retries=0
    )
    t0 = time.monotonic()
    try:
        resp = await client.chat.completions.create(
            model=payload.model,
            messages=[{"role": "user", "content": "ping"}],
            max_tokens=5,
            stream=False,
        )
        return {
            "ok": True,
            "latency_ms": int((time.monotonic() - t0) * 1000),
            "reply": resp.choices[0].message.content or "",
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:300]}
