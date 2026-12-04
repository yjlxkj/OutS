"""全局配置：从项目根目录 config.env 读取。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from dotenv import load_dotenv


def _resolve_dirs() -> tuple[Path, Path]:
    """返回 (资源目录, 应用可写目录)。

    普通运行：都是项目根目录。
    PyInstaller 打包后：只读资源（frontend/prompts/kb）在解包目录 _MEIPASS；
    可写数据（config.env、data/）在 exe 旁边，避免解压到临时目录后数据丢失。
    """
    if getattr(sys, "frozen", False):
        bundle = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
        app_dir = Path(sys.executable).resolve().parent
        return bundle, app_dir
    root = Path(__file__).resolve().parent.parent
    return root, root


# 只读资源根（前端页面、提示词、知识库）；保持 PROJECT_ROOT 名称兼容现有引用
PROJECT_ROOT, APP_DIR = _resolve_dirs()

# config.env：优先读 exe 旁边的（用户可见、可改），打包内置的兜底
load_dotenv(PROJECT_ROOT / "config.env")
load_dotenv(APP_DIR / "config.env", override=True)


class Settings:
    # ---------- 模型（OpenAI 兼容接口：智谱 / DeepSeek / 通义等） ----------
    LLM_API_KEY: str = os.getenv("LLM_API_KEY", "")
    LLM_BASE_URL: str = os.getenv(
        "LLM_BASE_URL", "https://open.bigmodel.cn/api/paas/v4/"
    )
    MODEL: str = os.getenv("DEFAULT_MODEL", "glm-4-flash")
    # 普通档在 MODEL 遭遇 429 限流时自动回退的模型（可为空=不降级）。
    # free flash 高峰常被限流，降级到更老的免费模型保证不卡死
    FALLBACK_MODEL: str = os.getenv("FALLBACK_MODEL", "")
    TEMPERATURE: float = float(os.getenv("TEMPERATURE", "0.8"))
    # 普通对话档含图片时自动切换的视觉模型（MODEL 若是纯文本模型则必须）。
    # glm-4.6v-flash：智谱免费视觉模型，128K 上下文；深度思考档 glm-5.3-flash
    # 本身原生多模态，含图不切模型。换非智谱供应商时在此填对应视觉模型名
    VISION_MODEL: str = os.getenv("VISION_MODEL", "glm-4.6v-flash")
    # 老项目只给 1000，回复会被截断 / 显得敷衍，这里给足
    MAX_TOKENS: int = int(os.getenv("MAX_TOKENS", "4096"))

    # ---------- 超时与重试（压首响时间，10~20s 体感） ----------
    # 客户端整体超时（秒）。过大会让卡死时没响应；过小会掐断流式长回复
    LLM_TIMEOUT: float = float(os.getenv("LLM_TIMEOUT", "30.0"))
    # 失败重试次数。设为 0：超时/报错立即返回，不反复重试拖时间
    LLM_MAX_RETRIES: int = int(os.getenv("LLM_MAX_RETRIES", "0"))

    # ---------- 深度思考模式 ----------
    # 开启深度思考时切换到的模型（需支持 thinking 参数）。
    # glm-5.3-flash：轻量快速模型，支持 thinking + reasoning_effort，约 10~20s 出结果
    # glm-4.6：355B 重型推理模型，思考深但慢（60s+）
    THINK_MODEL: str = os.getenv("THINK_MODEL", "glm-5.3-flash")
    # 推理档位，仅 GLM-5.2 及以上支持（glm-4.6 不支持，请置空）
    # low=轻度推理（实测2~8s，确定）/ high=10~40s 尾延迟不可控 / max=更深；空字符串则不下发
    THINK_REASONING_EFFORT: str = os.getenv("THINK_REASONING_EFFORT", "low")
    # 思考 + 回复的总输出上限。留给思考 + 一段完整回复，2500 够用又不会写太长浪费 token
    THINK_MAX_TOKENS: int = int(os.getenv("THINK_MAX_TOKENS", "2500"))

    # 「剖析对话」会诊报告是长文输出，预算单独给足，不被日常对话的上限压住
    ANALYZE_MAX_TOKENS: int = int(os.getenv("ANALYZE_MAX_TOKENS", "8192"))
    # 深度档的预算是思考+正文共享：high 档思考实测约 8k token，报告又要求
    # 2500 字以上，给 16384 才不互相挤占
    ANALYZE_THINK_MAX_TOKENS: int = int(
        os.getenv("ANALYZE_THINK_MAX_TOKENS", "16384")
    )

    # ---------- 对话记忆 ----------
    # 每次请求携带最近多少条历史消息（多轮理解的关键）。
    # 历史越长首 token 越慢，压到 5~8 轮即可
    HISTORY_LIMIT: int = int(os.getenv("HISTORY_LIMIT", "10"))

    # ---------- Prompt / RAG 扩展点 ----------
    SYSTEM_PROMPT_FILE: Path = Path(
        os.getenv("SYSTEM_PROMPT_FILE", PROJECT_ROOT / "prompts" / "system.md")
    )
    # 数据库 / 上传图片 / 缓存：放在 exe 旁边（普通运行即项目 data/），可写持久
    DATA_DIR: Path = APP_DIR / "data"

    # ---------- 向量检索（混合 RAG 的向量支路） ----------
    # 智谱 embedding-3：OpenAI 兼容 /embeddings，把文本转成语义向量
    EMBEDDING_MODEL: str = os.getenv("EMBEDDING_MODEL", "embedding-3")
    # 融合权重：0~1，向量分占多少（1-权重 是关键词分占比）。
    # 0.55：语义召回为主，关键词精确命中仍能兜底拉高
    EMBEDDING_WEIGHT: float = float(os.getenv("EMBEDDING_WEIGHT", "0.55"))

    # ---------- 网络搜索 ----------
    # 时效性查询（谁新出了什么/最近说了什么）联网取活资料；
    # 搜索后端与具体供应商解耦（backend/search.py），按 SEARCH_PROVIDER 配置切换：
    #   doubao = 豆包搜索 Custom 版（火山引擎，独立 key，每月 500 次免费，默认）
    #   bocha = 博查搜索 API（独立 key，与对话模型供应商无关，换任何模型都能联网）
    #   zhipu = 智谱内置 web_search 工具（要求对话模型也是智谱）
    #   none  = 关闭联网
    WEB_SEARCH_ENABLE: bool = os.getenv("WEB_SEARCH_ENABLE", "true").lower() == "true"
    SEARCH_PROVIDER: str = os.getenv("SEARCH_PROVIDER", "doubao")

    # ---------- 豆包搜索 Custom 版（SEARCH_PROVIDER=doubao 时使用） ----------
    # 独立于对话模型的搜索 key：火山引擎"联网搜索控制台 → API Key 管理 → 按量后付费"创建
    # 每火山账号每月 500 次免费、自动优先消耗：https://console.volcengine.com/search-infinity/api-key
    DOUBAO_SEARCH_API_KEY: str = os.getenv("DOUBAO_SEARCH_API_KEY", "")
    DOUBAO_SEARCH_URL: str = os.getenv(
        "DOUBAO_SEARCH_URL", "https://open.feedcoopapi.com/search_api/web_search"
    )

    # ---------- 博查搜索（SEARCH_PROVIDER=bocha 时使用） ----------
    # 独立于对话模型的搜索 key：https://open.bochaai.com/ 注册获取
    BOCHA_API_KEY: str = os.getenv("BOCHA_API_KEY", "")
    BOCHA_BASE_URL: str = os.getenv(
        "BOCHA_BASE_URL", "https://api.bochaai.com/v1/web-search"
    )
    # 每次检索取回的网页条数（1~50）；6 条摘要约 2k 字，够模型整合又不烧 token
    BOCHA_SEARCH_COUNT: int = int(os.getenv("BOCHA_SEARCH_COUNT", "6"))
    # 触发词（正则）：命中任一即认为用户问的是时效性信息，才调搜索，避免每轮都搜
    WEB_SEARCH_TRIGGER: str = os.getenv(
        "WEB_SEARCH_TRIGGER",
        "新出了|新作品|新片|新歌|新番|新一季|新专|新剧|新专辑|单曲|刚出|发布|上架|更新|最新|预告|定档|上映|发售|连载|说了什么|回应|评价怎么样|口碑",
    )

    # ---------- 服务 ----------
    HOST: str = os.getenv("HOST", "127.0.0.1")
    PORT: int = int(os.getenv("PORT", "8001"))

    def refresh(self) -> None:
        """用 db settings 表覆盖 env 默认值（设置面板保存后热生效，无需重启）。"""
        try:
            from backend import db  # 延迟导入，避免循环依赖

            overrides = db.get_all_settings()
        except Exception:
            return
        for key, value in overrides.items():
            if not hasattr(self, key):
                continue
            current = getattr(self, key)
            if isinstance(current, bool):
                setattr(self, key, value.lower() == "true")
            elif isinstance(current, float):
                try:
                    setattr(self, key, float(value))
                except ValueError:
                    pass
            elif isinstance(current, int):
                try:
                    setattr(self, key, int(value))
                except ValueError:
                    pass
            else:
                setattr(self, key, value)


settings = Settings()
settings.DATA_DIR.mkdir(parents=True, exist_ok=True)
