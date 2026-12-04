"""RAG 检索测评：纯关键词 / 纯向量 / 混合 三档 Recall@5 对比。

用法：.venv\\Scripts\\python.exe eval\\eval_rag.py
数字口径：每题"期望命中的段落任意一段出现在 top5"即算对（Recall@5）。
切换档位通过临时改写 settings.EMBEDDING_WEIGHT（0=纯关键词，1=纯向量，0.55=混合）。
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

# 允许从项目任意子目录启动（eval/ 下跑时 backend 不在 sys.path）
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.config import settings
from backend.retriever import RETRIEVER

CASES = json.loads(Path(__file__).resolve().parent.joinpath("cases.json").read_text(encoding="utf-8"))
# 非首轮路径（至少一条 assistant 历史），避免触发"首轮只检索 style 库"的特殊分支
HIST = [{"role": "assistant", "content": "我听到了。"}]


def _hit(case: dict, context: str) -> bool:
    headers = [ln.split("/", 1)[1].rstrip("]") for ln in context.splitlines() if ln.startswith("[")]
    return any(any(e in h for e in case["expected"]) for h in headers)


async def _run(weight: float) -> tuple[int, list[str]]:
    settings.EMBEDDING_WEIGHT = weight
    ok = 0
    misses: list[str] = []
    for case in CASES:
        ctx = await RETRIEVER.retrieve(case["query"], HIST, pure_mode=False)
        if _hit(case, ctx):
            ok += 1
        else:
            misses.append(f"{case['query']}  期望={case['expected']}")
    return ok, misses


async def main() -> None:
    await RETRIEVER._index.ensure_ready()
    for name, weight in [("纯关键词", 0.0), ("纯向量", 1.0), ("混合", settings.EMBEDDING_WEIGHT)]:
        ok, misses = await _run(weight)
        total = len(CASES)
        print(f"\n=== {name}：{ok}/{total} = {ok / total:.0%} ===")
        for m in misses:
            print("  漏:", m)
    settings.EMBEDDING_WEIGHT = settings.EMBEDDING_WEIGHT


if __name__ == "__main__":
    asyncio.run(main())
