"""法条白名单（AC-6 / AC-33）。

用途：
1. 规范要求风险识别、标准比对、修改建议必须引用具体法条 —— 本模块提供格式规范与查询；
2. 质量校验 Agent 用它做幻觉检测：引用不在白名单内 → 标记"待人工复核"（不直接判错，
   避免误伤真实但未收录的法条）。

数据源：data/legal_basis.json（人工校对的常用商事合同条款，非完整法律数据库）。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional

_DATA_PATH = Path(__file__).resolve().parent.parent / "data" / "legal_basis.json"

# 规范要求的引用格式：中文书名号 + 第X条（支持"第584条""第584条之一"）
LEGAL_BASIS_PATTERN = re.compile(r"^《[^》]+》第[\d一二三四五六七八九十百零]+条(之[一二三四五六七八九十])?$")


@dataclass(frozen=True)
class Article:
    citation: str
    summary: str
    keywords: List[str]


@lru_cache(maxsize=1)
def _load() -> Dict[str, Article]:
    raw = json.loads(_DATA_PATH.read_text(encoding="utf-8"))
    return {
        citation: Article(citation, item["summary"], list(item.get("keywords", [])))
        for citation, item in raw["articles"].items()
    }


def all_articles() -> Dict[str, Article]:
    return _load()


def lookup(citation: str) -> Optional[Article]:
    return _load().get(normalize(citation))


def normalize(citation: str) -> str:
    """归一化：去除空格、统一中文括号。"""
    if not citation:
        return ""
    text = citation.strip().replace(" ", "")
    text = text.replace("(", "（").replace(")", "）")
    text = text.replace("〈", "《").replace("〉", "》")
    return text


def format_ok(citation: str) -> bool:
    return bool(LEGAL_BASIS_PATTERN.match(normalize(citation)))


def relevance(citation: str, text: str) -> float:
    """引用与论述的关键词相关度（0-1）。用于发现"法条与结论不匹配"。

    白名单外的法条返回 -1，表示无法评估（交由人工复核，不判错）。
    """
    article = lookup(citation)
    if article is None:
        return -1.0
    if not article.keywords:
        return 0.0
    hits = sum(1 for kw in article.keywords if kw in (text or ""))
    return hits / len(article.keywords)
