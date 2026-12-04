"""RAG 检索器：关键词 + 语义向量混合检索，从知识库中召回最相关段落。

知识库结构：
  - kb_philosophy_core.md      哲学库（叔本华/尼采/加缪/萨特/海德格尔/克尔凯郭尔）
  - kb_psychology_intervention.md  心理学库（依恋/阿德勒/弗洛伊德/荣格/弗兰克尔/弗洛姆等）
  - kb_output_style.md          输出方式库（话术示范/意象/规则）
  - kb_aesthetics.md            美学库（电影/音乐/漫画/流行文化镜片）

检索策略（混合检索）：
  1. 关键词支路：2-gram 重叠打分（精确对字，来源加权）
  2. 向量支路：智谱 embedding-3 转语义向量，余弦相似度（换说法也能命中）
  3. 两路加权融合排序；首轮/纯粹模式/主题强制注入等规则在融合结果上叠加
  4. 段落向量落盘缓存（data/embeddings_cache.json），知识库 mtime 变了才重算；
     embedding 不可用时自动降级为纯关键词，不影响服务
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from pathlib import Path

from openai import AsyncOpenAI

from backend.config import PROJECT_ROOT, settings

logger = logging.getLogger("outd")

KB_DIR = PROJECT_ROOT / "kb"

# 正常检索使用的知识库
NORMAL_KB_FILES = {
    "philosophy": "kb_philosophy_core.md",
    "psychology": "kb_psychology_intervention.md",
    "style": "kb_output_style.md",
    "aesthetics": "kb_aesthetics.md",
}

# 来源加权：真人话术示范（style）排序优先于教材定义，
# 避免心理学教材在首轮把回复带成"咨询师腔"
SOURCE_WEIGHT = {"style": 1.3, "philosophy": 1.0, "psychology": 0.85, "aesthetics": 1.0}

# 关系/依恋主题信号：出现这些词时，用户谈的是亲密关系里的推拉，
# 必须确保依恋、追逃、课题分离段落进入检索结果——否则"焦虑/压力/逃避"
# 这类通用词会把关系困境误配到"学业与职业压力"等无关段落
RELATIONSHIP_MARKERS = (
    "推开", "唾弃", "骂", "冷战", "拉黑", "分手", "复合", "前任",
    "对象", "男朋友", "女朋友", "伴侣", "亲密", "恋爱", "查岗",
    "要空间", "被抛弃", "道歉", "回避", "依恋", "追逃",
)
# 命中关系主题时需要强制注入的心理学段（依恋/追逃/课题分离）
ATTACHMENT_HEADERS = ("依恋", "追逃", "回避", "阿德勒")

# 绝望/虚无/无力主题信号：用户滑向"一切都完了、没力气、空落落"时，
# 需要让"意义/反抗/行为激活"这类指向生力的段落进入检索结果，
# 防止纯悲观的底色单独把调子带得更低
DARK_TO_LIFE_MARKERS = (
    "空虚", "麻木", "绝望", "白活", "一事无成", "没力气",
    "提不起劲", "不想动", "好累", "很累", "心累", "看透了",
    "没希望", "没盼头", "没劲", "没意思", "不想活", "想死",
    "自杀", "活着没意思", "撑不下去", "无路可走",
)
# 命中黑暗/虚无主题时需要强制注入的"生力"段（意义/反抗/存在主义/行为激活）
LIFE_HEADERS = ("加缪", "存在主义", "认知行为", "抑郁与虚无", "习得性无助")


def _is_section_header(line: str) -> bool:
    """判断一行是否是知识库分节标题。

    支持三种格式：
      - markdown 标题： # / ## / ###
      - 中文编号：    一、二、三、… / 十、十一、…
      - 引言/使用说明等无编号标题单独处理
    """
    stripped = line.strip()
    if stripped.startswith("#"):
        return True
    # 匹配 "一、" "二、" "十、" "十一、" 等中文编号开头
    if re.match(r"^[一二三四五六七八九十]+、", stripped):
        return True
    return False


def _load_kb(filename: str) -> list[dict]:
    """加载知识库文件，按标题分节。

    支持两种标题格式：
      - markdown # 标题
      - 中文编号 "一、二、三、"
    无标题前缀的文件首行内容也作为独立段落保留。
    """
    path = KB_DIR / filename
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8")
    sections: list[dict] = []
    header = ""
    lines: list[str] = []
    for line in text.split("\n"):
        if _is_section_header(line):
            if lines and header:
                content = "\n".join(lines).strip()
                if content:
                    sections.append({"header": header, "content": content})
            header = line.lstrip("# ").strip()
            lines = []
        else:
            lines.append(line)
    if lines and header:
        content = "\n".join(lines).strip()
        if content:
            sections.append({"header": header, "content": content})
    # 如果文件没有任何标题，把全文作为一个段落
    if not sections and text.strip():
        sections.append({"header": filename, "content": text.strip()})
    return sections


def _score(section_content: str, query: str) -> float:
    """2-gram 重叠度打分（适配中文，无需 jieba 分词）。"""
    query_clean = re.sub(r"[^\u4e00-\u9fff]", "", query)
    if len(query_clean) < 2:
        return 0.0
    bigrams = [query_clean[i:i + 2] for i in range(len(query_clean) - 1)]
    hits = sum(1 for bg in bigrams if bg in section_content)
    # 归一化：命中数 / 段落长度 × 1000，短段落命中密度更高
    return hits / max(len(section_content), 1) * 1000


def _cosine(a: list[float], b: list[float]) -> float:
    """余弦相似度（纯标准库实现，无需 numpy）。"""
    dot = aa = bb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        aa += x * x
        bb += y * y
    denom = math.sqrt(aa) * math.sqrt(bb)
    return dot / denom if denom else 0.0


def _section_key(source: str, header: str) -> str:
    """段落在向量缓存里的唯一键。"""
    return f"{source}|{header}"


class VectorIndex:
    """知识库段落的语义向量索引（混合检索的向量支路）。

    - 用智谱 embedding-3 把段落转成向量，余弦相似度衡量语义距离；
    - 向量落盘缓存到 data/embeddings_cache.json，知识库文件 mtime 变了才重算；
    - embedding 不可用时 ensure_ready() 返回 False，检索降级为纯关键词。
    """

    _BATCH = 16  # 单次 embedding 请求的最大文本条数

    def __init__(self) -> None:
        self._client = AsyncOpenAI(
            api_key=settings.LLM_API_KEY or "missing-api-key",
            base_url=settings.LLM_BASE_URL,
            timeout=30.0,
            max_retries=0,
        )
        self._cache_path: Path = settings.DATA_DIR / "embeddings_cache.json"
        self._vectors: dict[str, list[float]] = {}
        self._ready = False
        self._build_lock = asyncio.Lock()

    async def ensure_ready(self) -> bool:
        """确保索引可用：首次调用时构建（幂等）；失败静默降级。"""
        if self._ready:
            return True
        async with self._build_lock:
            if self._ready:
                return True
            try:
                await self._build()
                self._ready = True
            except Exception as exc:
                logger.warning(
                    "embedding index build failed, keyword-only fallback: %s", exc
                )
                self._ready = False
            return self._ready

    def get(self, key: str) -> list[float] | None:
        return self._vectors.get(key)

    async def embed(self, texts: list[str]) -> list[list[float]]:
        """批量调用 embedding 接口。"""
        out: list[list[float]] = []
        for i in range(0, len(texts), self._BATCH):
            chunk = texts[i : i + self._BATCH]
            resp = await self._client.embeddings.create(
                model=settings.EMBEDDING_MODEL, input=chunk
            )
            out.extend(d.embedding for d in resp.data)
        return out

    async def _build(self) -> None:
        """加载缓存；按文件 mtime 淘汰失效文件，重算缺失段落的向量。"""
        cached: dict = {}
        if self._cache_path.exists():
            try:
                cached = json.loads(self._cache_path.read_text(encoding="utf-8"))
            except Exception:
                cached = {}
        files = cached.get("files", {})
        current: dict = {}
        for source, filename in NORMAL_KB_FILES.items():
            path = KB_DIR / filename
            mtime = path.stat().st_mtime
            hit = files.get(filename)
            if hit and abs(hit.get("mtime", 0) - mtime) < 1e-6:
                current[filename] = hit
                continue
            # 文件被改过：重新 embed 它的全部段落
            sections = _load_kb(filename)
            texts = [s["header"] + "\n" + s["content"] for s in sections]
            vectors = await self.embed(texts) if texts else []
            current[filename] = {
                "mtime": mtime,
                "sections": {
                    _section_key(source, s["header"]): v
                    for s, v in zip(sections, vectors)
                },
            }
        self._cache_path.write_text(
            json.dumps({"files": current}, ensure_ascii=False), encoding="utf-8"
        )
        self._vectors = {}
        for f in current.values():
            self._vectors.update(f["sections"])


class Retriever:
    """混合检索器：关键词 2-gram + 语义向量，加权融合后按规则召回段落。"""

    def __init__(self) -> None:
        self._normal: list[dict] = []
        for name, filename in NORMAL_KB_FILES.items():
            for section in _load_kb(filename):
                section["source"] = name
                self._normal.append(section)
        self._index = VectorIndex()

    async def retrieve(
        self,
        query: str,
        history: list[dict[str, str]],
        pure_mode: bool = False,
        summary: str = "",
    ) -> str:
        """检索与用户问题最相关的知识库段落。

        返回一段拼好的纯文本上下文（注入 system prompt）。
        返回空字符串表示本次不使用知识库。
        pure_mode（剖析会诊口径）：排除陪伴话术库（style），直接检索
        哲学+心理学教材——风格库里的真人示范是陪伴语气，会让分析引擎串台。
        summary：更早对话的滚动摘要，拼进检索语料，让窗口外的老话题也能命中。
        """
        # 正常检索：把滚动摘要和最近几条历史拼进查询，提升多轮上下文命中
        recent = " ".join(m.get("content", "") for m in history[-4:])
        combined = f"{summary} {recent} {query}"

        is_first_turn = not any(m.get("role") == "assistant" for m in history)
        if pure_mode:
            # 剖析会诊：只检索哲学/心理学/美学教材，任何轮次都一样；
            # style 库是陪伴语气的示范回复，注入即串台
            candidates = [s for s in self._normal if s["source"] != "style"]
            limit = 5
        elif is_first_turn:
            # 首轮只给 style 库（只关怀+问事件，教材不进首轮）
            candidates = [s for s in self._normal if s["source"] == "style"]
            limit = 3
        else:
            candidates = self._normal
            limit = 5

        # 混合打分：关键词分（精确对字）与向量分（语义相近）用 RRF 排名融合。
        # 不用"分数加权+固定阈值"：两路分数量纲不同（关键词分可上百、余弦≤1），
        # 加权后必须再标定阈值，阈值稍高就会误杀"语义相关但字面无关"的段落
        # （实测混合 70% 反低于纯向量 85%，正是这个原因）。
        # RRF 只比排名：final = w/(k+向量排名) + (1-w)/(k+关键词排名)，
        # 天然 0~1、无阈值问题，双高排名的段落必然靠前。
        kw_scored = [
            (s, _score(s["content"], combined) * SOURCE_WEIGHT.get(s["source"], 1.0))
            for s in candidates
        ]
        w = settings.EMBEDDING_WEIGHT
        k = 60.0

        kw_rank = {
            id(s): i
            for i, (s, _) in enumerate(
                sorted(kw_scored, key=lambda x: x[1], reverse=True)
            )
        }
        vec_rank: dict[int, int] = {}
        if await self._index.ensure_ready():
            try:
                qvec = (await self._index.embed([combined]))[0]
                vec_scores = [
                    (
                        s,
                        _cosine(
                            qvec,
                            self._index.get(_section_key(s["source"], s["header"]))
                            or [],
                        ),
                    )
                    for s, _ in kw_scored
                ]
                vec_rank = {
                    id(s): i
                    for i, (s, _) in enumerate(
                        sorted(vec_scores, key=lambda x: x[1], reverse=True)
                    )
                }
            except Exception as exc:
                # 向量支路失败：退化为纯关键词排序，不影响本次回复
                logger.warning("embedding query failed, keyword-only: %s", exc)
        # 向量不可用（含降级）时，全部段落排到末尾，混合分退化为关键词排名分
        scored = [
            (
                s,
                w * (1.0 / (k + vec_rank.get(id(s), len(kw_scored))))
                + (1.0 - w) * (1.0 / (k + kw_rank[id(s)])),
            )
            for s, _ in kw_scored
        ]
        scored.sort(key=lambda x: x[1], reverse=True)

        top_k = [s for s, _score_ in scored[:limit]]

        # 镜片法（两个模式都用）：需要不同思想家/流派各给各的一眼。
        # 若 top_k 全落进同一流派（如全是加缪），镜片就只剩一片。
        # 这里在不超过 limit 的前提下补一个不同 header 的段落兜底。
        if len(top_k) >= 2:
            sources_present = {s["header"] for s in top_k}
            # 流派以 header 区分（叔本华/尼采/加缪/萨特/依恋/阿德勒…）
            # 注意：循环变量不能命名为 _score，会遮蔽模块级 _score 打分函数，
            # 导致上方列表推导式因局部变量未绑定而 NameError（agent 会静默吞掉
            # 检索异常，表现为 RAG 整体失效）
            for s, _sc in scored[limit:]:
                if len(top_k) >= limit:
                    break
                if s["header"] not in sources_present:
                    top_k.append(s)
                    sources_present.add(s["header"])

        # 关系/依恋主题：强制注入依恋/追逃/课题分离段落，
        # 防止"焦虑/压力/逃避"等通用词把它们误配到学业职业压力等无关段落
        if any(m in combined for m in RELATIONSHIP_MARKERS):
            attachment_sections = [
                s for s in candidates
                if s["source"] == "psychology"
                and any(k in s.get("header", "") for k in ATTACHMENT_HEADERS)
            ]
            seen = {id(s) for s in top_k}
            for s in attachment_sections:
                if id(s) not in seen and len(top_k) < limit + len(attachment_sections):
                    top_k.append(s)

        # 绝望/虚无主题：注入指向"生力/意义/反抗"的段落，
        # 让 RAG 不只喂悲观的底色，也喂一条往前、落回生活的路
        if any(m in combined for m in DARK_TO_LIFE_MARKERS):
            life_sections = sorted(
                (
                    s for s in candidates
                    if s["source"] in ("philosophy", "psychology")
                    and any(k in s.get("header", "") for k in LIFE_HEADERS)
                ),
                key=lambda s: _score(s["content"], combined),
                reverse=True,
            )
            seen = {id(s) for s in top_k}
            added = 0
            for s in life_sections:
                if added >= 2:
                    break
                if id(s) not in seen and len(top_k) < limit + 6:
                    top_k.append(s)
                    added += 1

        if not top_k:
            return ""

        return "\n\n---\n\n".join(
            f"[{s['source']}/{s['header']}]\n{s['content']}" for s in top_k
        )


# 启动时加载；失败则降级为 None，agent 会跳过 RAG
RETRIEVER: Retriever | None = None
try:
    RETRIEVER = Retriever()
except Exception:
    RETRIEVER = None
