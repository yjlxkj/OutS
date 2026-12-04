"""网络搜索 Provider 抽象：搜索能力与具体供应商解耦。

agent 主流程只依赖 SearchProvider.search(query) -> str，
换 LLM/搜索供应商时新增一个实现类并在 get_search_provider() 按
SEARCH_PROVIDER 配置注册即可，无需改动 agent.py / chat.py。

现有实现：
- doubao：豆包搜索 Custom 版（火山引擎，独立 HTTP API + 独立 key，
  与对话模型供应商无关，每火山账号每月 500 次免费）
- bocha：博查 Web Search API（独立 key，与对话模型供应商完全无关，
  换任何 OpenAI 兼容模型都能联网）
- zhipu：智谱内置 web_search 工具（模型自动联网检索并整合成事实摘要）
- none：关闭联网搜索
"""

from __future__ import annotations

import logging
from typing import Protocol

import httpx

from backend.config import settings

logger = logging.getLogger("outd")


class SearchProvider(Protocol):
    """任何能回答时效性问题的搜索后端：给定用户问题，返回事实摘要文本。"""

    async def search(self, query: str) -> str:
        ...


class ZhipuWebSearchProvider:
    """智谱内置 web_search 工具：模型自行联网检索，返回整合后的事实摘要。

    复用 llm.get_client()：设置面板换了 base_url/key 后自动跟随，无需重建。
    注意：只在对话模型本身就是智谱（或兼容 web_search 工具协议的供应商）时可用。
    """

    async def search(self, query: str) -> str:
        from backend.llm import get_client

        resp = await get_client().chat.completions.create(
            model=settings.MODEL,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "你是联网检索助手。搜索用户问题相关的最新事实，"
                        "输出简洁事实摘要（人名、时间、作品名、关键信息），"
                        "只陈述，不评价、不建议。中文输出，150 字以内。"
                    ),
                },
                {"role": "user", "content": query},
            ],
            tools=[{"type": "web_search", "web_search": {"enable": True}}],
            stream=False,
            max_tokens=500,
            temperature=0.4,
        )
        return resp.choices[0].message.content or ""


class BochaSearchProvider:
    """博查 Web Search API：独立检索接口，取回网页结果后由对话模型整合。

    与对话模型完全解耦——哪怕设置面板切到 DeepSeek / 硅基流动 / 本地模型，
    只要 BOCHA_API_KEY 有效就能联网。文档：https://open.bochaai.com/
    """

    async def search(self, query: str) -> str:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                settings.BOCHA_BASE_URL,
                headers={
                    "Authorization": f"Bearer {settings.BOCHA_API_KEY}",
                    "Content-Type": "application/json",
                },
                json={
                    "query": query,
                    "summary": True,
                    "count": settings.BOCHA_SEARCH_COUNT,
                    "freshness": "noLimit",
                },
            )
        if resp.status_code != 200:
            raise RuntimeError(f"bocha http {resp.status_code}: {resp.text[:200]}")

        payload = resp.json()
        # 实际响应包一层 {"code":200,"data":{...}}，也兼容裸 SearchResponse
        data = payload.get("data", payload)
        pages = (data.get("webPages") or {}).get("value") or []
        if not pages:
            logger.warning("bocha returned no pages: %s", str(payload)[:200])
            return ""

        lines: list[str] = []
        for i, page in enumerate(pages, 1):
            title = (page.get("name") or "").strip()
            site = (page.get("siteName") or "").strip()
            date = (page.get("datePublished") or "")[:10]
            meta = "（" + "，".join(p for p in (site, date) if p) + "）"
            # summary 是博查基于正文的长摘要，信息密度高于 snippet
            digest = (page.get("summary") or page.get("snippet") or "").strip()
            if len(digest) > 400:
                digest = digest[:400] + "…"
            url = (page.get("url") or "").strip()
            lines.append(f"{i}. {title}{meta}\n{digest}\n来源：{url}")
        return "\n\n".join(lines)


class DoubaoSearchProvider:
    """豆包搜索 Custom 版（火山引擎）：独立检索接口，与对话模型完全解耦。

    每火山账号每月 500 次免费（自动到账、优先消耗）。
    文档：https://www.volcengine.com/docs/87772/2272953
    注意字段名首字母大写（Query/SearchType），响应为 Result.WebResults。
    """

    async def search(self, query: str) -> str:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                settings.DOUBAO_SEARCH_URL,
                headers={
                    "Authorization": f"Bearer {settings.DOUBAO_SEARCH_API_KEY}",
                    "Content-Type": "application/json",
                },
                json={
                    "Query": query,
                    "SearchType": "web",
                    "Count": 6,
                    "NeedSummary": True,  # 返回 500~1000 字相关摘要，官方推荐给大模型用
                },
            )
        if resp.status_code != 200:
            raise RuntimeError(f"doubao http {resp.status_code}: {resp.text[:200]}")

        payload = resp.json()
        meta = payload.get("ResponseMetadata") or {}
        err = meta.get("Error")
        if err:
            raise RuntimeError(f"doubao api error: {str(err)[:200]}")

        pages = ((payload.get("Result") or {}).get("WebResults")) or []
        if not pages:
            logger.warning("doubao returned no pages: %s", str(payload)[:200])
            return ""

        lines: list[str] = []
        for i, page in enumerate(pages, 1):
            title = (page.get("Title") or "").strip()
            site = (page.get("SiteName") or "").strip()
            date = (page.get("PublishTime") or "")[:10]
            meta_txt = "（" + "，".join(p for p in (site, date) if p) + "）"
            digest = (page.get("Summary") or page.get("Snippet") or "").strip()
            if len(digest) > 500:
                digest = digest[:500] + "…"
            url = (page.get("Url") or "").strip()
            lines.append(f"{i}. {title}{meta_txt}\n{digest}\n来源：{url}")
        return "\n\n".join(lines)


_provider: SearchProvider | None = None
_provider_signature: tuple | None = None


def get_search_provider() -> SearchProvider | None:
    """按当前配置返回搜索 Provider；配置（供应商/key）变化时自动重建单例。

    none / 未注册 / 供应商缺少 key 时返回 None（agent 侧静默降级为不联网）。
    """
    global _provider, _provider_signature
    signature = (
        settings.SEARCH_PROVIDER,
        settings.BOCHA_API_KEY,
        settings.BOCHA_BASE_URL,
        settings.DOUBAO_SEARCH_API_KEY,
        settings.DOUBAO_SEARCH_URL,
    )
    if signature == _provider_signature:
        return _provider

    _provider_signature = signature
    name = settings.SEARCH_PROVIDER
    if name == "doubao":
        if not settings.DOUBAO_SEARCH_API_KEY:
            logger.warning("SEARCH_PROVIDER=doubao but DOUBAO_SEARCH_API_KEY empty, web search disabled")
            _provider = None
        else:
            _provider = DoubaoSearchProvider()
    elif name == "bocha":
        if not settings.BOCHA_API_KEY:
            logger.warning("SEARCH_PROVIDER=bocha but BOCHA_API_KEY empty, web search disabled")
            _provider = None
        else:
            _provider = BochaSearchProvider()
    elif name == "zhipu":
        _provider = ZhipuWebSearchProvider()
    elif name == "none":
        _provider = None
    else:
        logger.warning("unknown SEARCH_PROVIDER=%r, web search disabled", name)
        _provider = None
    return _provider
