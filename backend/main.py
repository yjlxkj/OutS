"""FastAPI 应用入口：API 路由 + 前端静态资源。"""

from __future__ import annotations

import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

# 前端静态页面（index.html）挂在根路径；API 路由优先匹配。
# 开发时前端用 Vite(5173) 代理 /api 到 8001；交付时 npm run build 产物在 frontend/dist
from backend import db
from backend.config import PROJECT_ROOT, settings
from backend.routers.chat import router

_log = logging.getLogger("outd")

logging.basicConfig(level=logging.INFO)

app = FastAPI(title="outsider")

# 本地个人项目，放开跨域便于调试
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

db.init_db()
app.include_router(router)

# 用户上传的图片：data/images/ 挂到 /images，必须在前端 "/" 兜底挂载之前
_images_dir = settings.DATA_DIR / "images"
_images_dir.mkdir(parents=True, exist_ok=True)
app.mount("/images", StaticFiles(directory=_images_dir), name="images")


@app.middleware("http")
async def no_cache_static(request, call_next):
    """前端静态资源禁止强缓存：每次带条件请求校验，改完文件普通刷新即生效。"""
    response = await call_next(request)
    if not request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-cache"
    return response

# 前端静态页面（index.html）挂在根路径；API 路由优先匹配。
# 前端用 Vite 构建，产物在 frontend/dist，开发时也可用 Vite(5173) 代理独立调试
app.mount(
    "/",
    StaticFiles(directory=PROJECT_ROOT / "frontend" / "dist", html=True),
    name="frontend",
)
