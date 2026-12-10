#!/usr/bin/env python
"""dataprep 公共工具（**仅标准库**）。

设计约束（对应《数据集使用方案》§5）：
1. 只依赖标准库；`pandas` / `pyarrow` / `sentence-transformers` / `chromadb` / `pymilvus`
   一律**可选**，缺失时优雅降级并给出可执行的安装提示，绝不静默假装成功。
2. 枚举（合同类型 / 12 类风险 / 3 级风险 / 6 个要素字段）在本模块**复制**一份，使 dataprep
   可脱离业务包独立运行；`selftest.py` 会 import `contract_review.constants` 断言两者一致，
   防止枚举漂移（复制而不 import 是权衡，漂移由测试兜住）。
3. 不做任何"猜测字段名"的行为：字段名必须由调用方显式声明（`--field-map`）或由结构探测
   **明确命中**；探测不到就报错退出，不硬凑。

术语：
- 统一记录（unified record）：见 `UNIFIED_FIELDS`，落成一行 JSONL。
- 片段（chunk）：RAG 语料的最小检索单元，见 `build_rag_index.py`。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

DATAPREP_DIR = Path(__file__).resolve().parent
REPO_ROOT = DATAPREP_DIR.parent

# --- 枚举副本（与 contract_review/constants.py 必须一致，selftest 断言） -------
CONTRACT_TYPES: Tuple[str, ...] = ("采购合同", "销售合同", "保密协议", "服务外包合同", "劳动合同")
CONTRACT_TYPE_UNKNOWN = "未识别"

RISK_LEVELS: Tuple[str, ...] = ("高", "中", "低")

RISK_TYPES: Tuple[str, ...] = (
    "无限责任",
    "违约金过高",
    "管辖不利",
    "付款条件不合理",
    "单方解约权",
    "保密义务过宽",
    "知识产权归属不清",
    "验收标准模糊",
    "自动续约",
    "赔偿上限缺失",
    "不可抗力缺失",
    "争议解决缺失",
)

ELEMENT_FIELDS: Tuple[str, ...] = (
    "party_a",
    "party_b",
    "sign_date",
    "amount",
    "performance_period",
    "dispute_resolution",
)

# 统一 JSONL 的字段顺序（冻结；新增字段只能追加到 meta）
UNIFIED_FIELDS: Tuple[str, ...] = (
    "clause_id",
    "doc_id",
    "text",
    "risk_type",
    "level",
    "contract_type",
    "task",
    "module",
    "lang",
    "source_dataset",
    "source_url",
    "license",
    "license_status",
    "commercial_ok",
    "split",
    "elements",
    "meta",
)

# 任务类型（task 字段取值，冻结）
TASK_CLAUSE_EXTRACTION = "clause_extraction"
TASK_ELEMENT_EXTRACTION = "element_extraction"
TASK_RISK_CLASSIFICATION = "risk_classification"
TASK_NLI = "contract_nli"
TASK_SFT = "sft"
TASK_LAW_CORPUS = "law_corpus"
TASKS: Tuple[str, ...] = (
    TASK_CLAUSE_EXTRACTION,
    TASK_ELEMENT_EXTRACTION,
    TASK_RISK_CLASSIFICATION,
    TASK_NLI,
    TASK_SFT,
    TASK_LAW_CORPUS,
)

# 风险等级英文/缩写映射（本项目自定的语言映射，不是外部数据集事实）
LEVEL_ALIASES: Dict[str, str] = {
    "高": "高", "中": "中", "低": "低",
    "high": "高", "medium": "中", "mid": "中", "low": "低",
    "h": "高", "m": "中", "l": "低",
    "严重": "高", "一般": "中", "轻微": "低",
}


class DataprepError(RuntimeError):
    """dataprep 的可预期错误（用法/数据问题），CLI 据此返回退出码 2。"""


class AdapterUnavailable(DataprepError):
    """可选依赖或数据格式不可用；消息里必须带安装/处理提示。"""


# ---------------------------------------------------------------------------
# 输出与 I/O
# ---------------------------------------------------------------------------
def ensure_utf8_stdout() -> None:
    """Windows 控制台默认 cp936，直接 print 中文/英文混排会 UnicodeEncodeError。

    这里把 stdout/stderr 切到 UTF-8 并 `errors="replace"`：宁可个别字符显示为 ?，
    也不要因为打印日志而让整条流水线崩掉。
    """
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:  # pragma: no cover - 特殊 stdout（如已被重定向）
                pass


def read_json(path: Path) -> Any:
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise DataprepError(f"读不到文件：{path}（{type(exc).__name__}: {exc}）") from exc
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except UnicodeDecodeError as exc:
        raise DataprepError(f"JSON 不是 UTF-8 编码：{path}（{exc}）") from exc
    except json.JSONDecodeError as exc:
        raise DataprepError(f"JSON 解析失败：{path}（{exc}）") from exc


def write_json(path: Path, data: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def iter_jsonl(path: Path) -> Iterator[Dict[str, Any]]:
    """逐行读 JSONL；空行跳过；非对象行报错（不静默丢弃）。"""
    with Path(path).open("r", encoding="utf-8") as handle:
        for lineno, line in enumerate(handle, 1):
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError as exc:
                raise DataprepError(f"{path}:{lineno} 不是合法 JSON：{exc}") from exc
            if not isinstance(item, dict):
                raise DataprepError(f"{path}:{lineno} 不是 JSON 对象，而是 {type(item).__name__}")
            yield item


def write_jsonl(path: Path, records: Iterable[Dict[str, Any]]) -> int:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            count += 1
    return count


def sha256_file(path: Path, chunk_size: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        while True:
            block = handle.read(chunk_size)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# 文本归一化与语言判定
# ---------------------------------------------------------------------------
_WHITESPACE_RE = re.compile(r"[ \t\u3000]+")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def normalize_text(value: Any) -> str:
    """NFKC（全角转半角）→ 统一换行 → 压缩水平空白 → 去首尾空白。

    只做"表示层"归一化：**不删标点、不改写数字**，避免把训练文本改造成与原文不同的东西。
    命中判定的归一化口径由 `contract_review/evaluation.py` 负责，两者用途不同，不要混用。
    """
    if value is None:
        return ""
    text = unicodedata.normalize("NFKC", str(value))
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = "\n".join(_WHITESPACE_RE.sub(" ", line).strip() for line in text.split("\n"))
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def detect_lang(text: str) -> str:
    """粗粒度语言判定：CJK 占比 ≥ 5% → zh，否则 en。

    只用于给记录打语言标记，**不用于任何质量结论**。
    """
    sample = normalize_text(text)[:2000]
    if not sample:
        return "unknown"
    cjk = len(_CJK_RE.findall(sample))
    return "zh" if cjk / len(sample) >= 0.05 else "en"


# ---------------------------------------------------------------------------
# 条款切分（clause_id 生成）
# ---------------------------------------------------------------------------
_CN_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "壹": 1, "二": 2, "贰": 2, "两": 2,
    "三": 3, "叁": 3, "四": 4, "肆": 4, "五": 5, "伍": 5, "六": 6, "陆": 6,
    "七": 7, "柒": 7, "八": 8, "捌": 8, "九": 9, "玖": 9,
}
_CN_UNITS = {"十": 10, "拾": 10, "百": 100, "佰": 100, "千": 1000, "仟": 1000}


def cn_number_to_int(text: str) -> Optional[int]:
    """中文数字转整数（支持 十/百/千，如「六百零七」→ 607）；解析不了返回 None。"""
    if not text:
        return None
    total = 0
    section = 0
    number = 0
    seen = False
    for ch in text:
        if ch in _CN_DIGITS:
            number = _CN_DIGITS[ch]
            seen = True
        elif ch in _CN_UNITS:
            unit = _CN_UNITS[ch]
            section += (number or 1) * unit
            number = 0
            seen = True
        else:
            return None
    if not seen:
        return None
    return total + section + number


# 条款起始行特征。编号 → clause_id 的命名约定（**本项目自定**，文档 §5.2 同步声明）：
#   第X条 → "第6条"（与 data/expected 金标写法一致，中文数字转阿拉伯）
#   第X章 / 第X节 → "第2章" / "第3节"
#   一、   → "第1项"
#   （一） → "第1款"
#   1、 / 1.1 → "N1" / "N1.1"（前缀 N 明确表示"这是编号，不是条号"，避免与「第1条」混淆）
_CN_NUM = r"[零〇一壹二贰两三叁四肆五伍六陆七柒八捌九玖十拾百佰千仟]+"
_HEADING_PATTERNS: Tuple[Tuple[str, re.Pattern], ...] = (
    ("article", re.compile(rf"^第\s*([0-9]+|{_CN_NUM})\s*条")),
    ("chapter", re.compile(rf"^第\s*([0-9]+|{_CN_NUM})\s*[章节]")),
    ("cn_item", re.compile(r"^([一二三四五六七八九十]+)\s*[、.．]")),
    ("cn_paren", re.compile(r"^[（(]([一二三四五六七八九十]+)[）)]")),
    # 数字编号**必须带分隔符或小数点**：裸数字开头（"2025 年 4 月…"）不算条款起始，
    # 否则日期行会被误切成条款，把 clause_id 体系搞乱。
    # 注意 ASCII "." 必须用否定前瞻排除「1.1」这种多级编号，否则「1.1 交付标准」会被读成 N1。
    ("num_dotted", re.compile(r"^(\d+(?:\.\d+)+)\s+\S")),
    ("num_cn_sep", re.compile(r"^(\d+)\s*[、．]\s*")),
    ("num_ascii_dot", re.compile(r"^(\d+)\.(?!\d)\s*")),
)


def _heading_clause_id(line: str) -> Optional[str]:
    """从一行文本里抽出条款编号；抽不到返回 None。命名约定见上方注释。"""
    for kind, pattern in _HEADING_PATTERNS:
        match = pattern.match(line)
        if not match:
            continue
        raw = match.group(1)
        if kind in ("article", "chapter"):
            if raw.isdigit():
                number = raw
            else:
                value = cn_number_to_int(raw)
                if value is None:
                    continue
                number = str(value)
            unit = "条" if kind == "article" else ("章" if "章" in match.group(0) else "节")
            return f"第{number}{unit}"
        if kind in ("cn_item", "cn_paren"):
            value = cn_number_to_int(raw)
            if value is None:
                continue
            return f"第{value}项" if kind == "cn_item" else f"第{value}款"
        return f"N{raw}"
    return None


def split_clauses(text: str, doc_id: str, fallback: str = "paragraph") -> Tuple[List[Dict[str, str]], List[str]]:
    """把整篇文本切成 `[{"clause_id", "text"}]`，返回 `(clauses, warnings)`。

    口径：
    - 命中条款起始行特征 → 以该行开一个新条款，`clause_id` 为归一化编号（如 `第6条`、`第2项`、`1.1`）。
    - 编号重复时追加 `#2`、`#3` 后缀，保证 `clause_id` 在文档内唯一（评测按
      `(risk_type, clause_id)` 匹配，重复 id 会让 TP 计数失真）。
    - 完全没有任何条款特征 → `fallback="paragraph"` 时按非空行切段，`clause_id = P1..Pn`，
      并写 warning 说明"该文档无条款编号，已退化为段落级"。
    - 切不出任何内容 → 返回空列表 + warning（调用方应把该文档计入"失败样例"，而不是丢弃）。
    """
    warnings: List[str] = []
    normalized = normalize_text(text)
    if not normalized:
        return [], [f"{doc_id}: 文本为空，未切出任何条款"]

    lines = [line for line in normalized.split("\n")]
    clauses: List[Dict[str, str]] = []
    current_id: Optional[str] = None
    current_lines: List[str] = []

    def flush() -> None:
        nonlocal current_id, current_lines
        if current_id is not None and current_lines:
            body = "\n".join(current_lines).strip()
            if body:
                clauses.append({"clause_id": current_id, "text": body})
        current_id = None
        current_lines = []

    for line in lines:
        stripped = line.strip()
        if not stripped:
            if current_lines:
                current_lines.append("")
            continue
        heading = _heading_clause_id(stripped)
        if heading:
            flush()
            current_id = heading
            current_lines = [stripped]
        else:
            if current_id is None:
                current_id = "前言"  # 编号出现前的开头部分（标题、当事人、鉴于条款）
            current_lines.append(stripped)
    flush()

    if not clauses:
        paragraphs = [line.strip() for line in normalized.split("\n") if line.strip()]
        if fallback == "paragraph" and paragraphs:
            warnings.append(
                f"{doc_id}: 未识别到条款编号（第X条/一、/1.1），已退化为段落级切分（clause_id=P1..Pn）"
            )
            clauses = [
                {"clause_id": f"P{index}", "text": para}
                for index, para in enumerate(paragraphs, 1)
            ]
        else:
            warnings.append(f"{doc_id}: 未切出任何条款")
        return clauses, warnings

    if all(item["clause_id"].startswith("P") for item in clauses):
        warnings.append(f"{doc_id}: 全部为段落级 clause_id（P1..Pn）")

    # 去重：同文档内 clause_id 必须唯一
    seen: Dict[str, int] = {}
    for item in clauses:
        key = item["clause_id"]
        seen[key] = seen.get(key, 0) + 1
        if seen[key] > 1:
            item["clause_id"] = f"{key}#{seen[key]}"
            warnings.append(f"{doc_id}: clause_id 重复，已重命名为 {item['clause_id']}")
    return clauses, warnings


# ---------------------------------------------------------------------------
# 划分（train/val/test，按 doc_id 分组防泄漏）
# ---------------------------------------------------------------------------
_BUCKETS = 10_000


def _bucket_of(key: str, seed: str) -> int:
    digest = hashlib.sha256(f"{seed}\x1f{key}".encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") % _BUCKETS


def assign_split(doc_id: str, seed: str, ratios: Sequence[float]) -> str:
    """按 `doc_id` 稳定划分：同一文档的所有条款必然进同一 split。

    为什么按文档而不是按条款：同一条款的相邻句、同一合同的其他条款与当前条款高度相关，
    按条款随机划分会把"同一份合同"同时放进训练与测试，指标会虚高（泄漏）。
    """
    if len(ratios) != 3:
        raise DataprepError(f"ratios 必须是 (train, val, test) 三个数，收到 {ratios!r}")
    total = sum(ratios)
    if total <= 0:
        raise DataprepError("ratios 之和必须为正")
    point = _bucket_of(doc_id, seed) / _BUCKETS
    train_ratio = ratios[0] / total
    val_ratio = ratios[1] / total
    if point < train_ratio:
        return "train"
    if point < train_ratio + val_ratio:
        return "val"
    return "test"


def parse_ratios(text: str) -> Tuple[float, float, float]:
    parts = [part.strip() for part in str(text).replace("/", ",").split(",") if part.strip()]
    if len(parts) != 3:
        raise DataprepError(f"--splits 需要三个数（如 0.8,0.1,0.1），收到 {text!r}")
    try:
        values = tuple(float(part) for part in parts)
    except ValueError as exc:
        raise DataprepError(f"--splits 含非数字：{text!r}") from exc
    return values  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# 标签映射（外部标签 → 本项目闭集；映射不上就如实标 null）
# ---------------------------------------------------------------------------
def map_risk_type(raw: Any, extra: Optional[Dict[str, Any]] = None) -> Tuple[Optional[str], str]:
    """返回 `(risk_type, status)`，status ∈ {mapped, unmapped, empty}。

    规则：
    - 空值 → `(None, "empty")`；
    - 命中本项目 12 类闭集 → 原样（`mapped`）；
    - 命中 `extra` 映射表 → 取其值（值必须落在闭集内或为 None；为 None 表示"该外部标签
      在本项目没有对应风险类型"，这是**合法且必须如实记录**的结论）；
    - 其余 → `(None, "unmapped")`，原始标签保留在 `meta.raw_risk_type`。

    绝不"猜一个最接近的风险类型"：错配的标签会污染训练集，比缺标签更糟。
    """
    if raw is None:
        return None, "empty"
    text = normalize_text(raw)
    if not text:
        return None, "empty"
    if text in RISK_TYPES:
        return text, "mapped"
    if extra:
        for key, value in extra.items():
            if normalize_text(key) == text:
                if value is None:
                    return None, "unmapped"
                if normalize_text(value) in RISK_TYPES:
                    return normalize_text(value), "mapped"
                raise DataprepError(
                    f"risk-map 的目标值必须在 12 类闭集内或为 null：{key!r} → {value!r}"
                )
    return None, "unmapped"


def map_level(raw: Any, extra: Optional[Dict[str, Any]] = None) -> Tuple[Optional[str], str]:
    """返回 `(level, status)`；语义同 `map_risk_type`，等级闭集为 高/中/低。"""
    if raw is None:
        return None, "empty"
    text = normalize_text(raw)
    if not text:
        return None, "empty"
    if text in RISK_LEVELS:
        return text, "mapped"
    lowered = text.lower()
    if lowered in LEVEL_ALIASES:
        return LEVEL_ALIASES[lowered], "mapped"
    if extra:
        for key, value in extra.items():
            if normalize_text(key).lower() == lowered:
                if value is None:
                    return None, "unmapped"
                if normalize_text(value) in RISK_LEVELS:
                    return normalize_text(value), "mapped"
                raise DataprepError(
                    f"level-map 的目标值必须是 高/中/低 或 null：{key!r} → {value!r}"
                )
    return None, "unmapped"


# ---------------------------------------------------------------------------
# 字段取值（支持点号路径，如 parties.party_a）
# ---------------------------------------------------------------------------
def get_path(obj: Any, dotted: str) -> Any:
    """按点号路径取值；任一层缺失返回 None。路径为空/None 返回 None。"""
    if obj is None or not dotted:
        return None
    current = obj
    for part in str(dotted).split("."):
        if isinstance(current, dict):
            if part not in current:
                return None
            current = current[part]
        elif isinstance(current, (list, tuple)):
            if not part.isdigit() or int(part) >= len(current):
                return None
            current = current[int(part)]
        else:
            return None
    return current


# ---------------------------------------------------------------------------
# 哈希向量（离线兜底，**非语义向量**）
# ---------------------------------------------------------------------------
HASH_VECTOR_WARNING = (
    "hash 向量是字符 n-gram 的哈希投影，**不是语义向量**：它只能反映字面重叠，"
    "不得用于任何检索质量结论。生产检索必须用 BGE/M3E 等真实句向量模型。"
)


def hash_embed(text: str, dim: int = 512, ngrams: Sequence[int] = (2, 3)) -> List[float]:
    """确定性哈希向量（带符号），L2 归一化。仅用于离线自测/冒烟。

    - 同输入必得同向量（无随机性，保证自测可复现）；
    - 带符号投影（sign hashing）降低碰撞偏置；
    - 词频用 `1 + ln(tf)` 抑制高频 n-gram。
    """
    if dim <= 0:
        raise DataprepError("dim 必须为正整数")
    normalized = normalize_text(text).lower().replace(" ", "")
    vector = [0.0] * dim
    if not normalized:
        return vector
    counts: Dict[str, int] = {}
    for n in ngrams:
        if n <= 0 or n > len(normalized):
            continue
        for index in range(len(normalized) - n + 1):
            gram = normalized[index:index + n]
            counts[gram] = counts.get(gram, 0) + 1
    for gram, count in counts.items():
        digest = hashlib.blake2b(gram.encode("utf-8"), digest_size=8).digest()
        value = int.from_bytes(digest, "big")
        position = value % dim
        sign = 1.0 if (value >> 63) & 1 else -1.0
        vector[position] += sign * (1.0 + math.log(count))
    norm = math.sqrt(sum(item * item for item in vector))
    if norm == 0.0:
        return vector
    return [item / norm for item in vector]


def cosine(left: Sequence[float], right: Sequence[float]) -> float:
    """余弦相似度；长度不一致抛错（不做截断，避免静默算错）。"""
    if len(left) != len(right):
        raise DataprepError(f"向量维度不一致：{len(left)} vs {len(right)}")
    if not left:
        return 0.0
    dot = sum(a * b for a, b in zip(left, right))
    norm_left = math.sqrt(sum(a * a for a in left))
    norm_right = math.sqrt(sum(b * b for b in right))
    if norm_left == 0.0 or norm_right == 0.0:
        return 0.0
    return dot / (norm_left * norm_right)


# ---------------------------------------------------------------------------
# 长文本切分（RAG chunk）
# ---------------------------------------------------------------------------
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？；;!?])\s*|\n+")


def chunk_text(text: str, max_chars: int = 400, overlap_sentences: int = 1) -> List[str]:
    """按句子边界切块，块长不超过 `max_chars`（单句超长时按硬切兜底）。

    `overlap_sentences` 让相邻块共享句尾，避免答案被切在边界上。
    返回值非空（除非入参为空）。
    """
    normalized = normalize_text(text)
    if not normalized:
        return []
    if len(normalized) <= max_chars:
        return [normalized]

    sentences = [item.strip() for item in _SENTENCE_SPLIT_RE.split(normalized) if item.strip()]
    if not sentences:
        sentences = [normalized]

    # 单句超过上限：先硬切，保证任何块都不超限
    pieces: List[str] = []
    for sentence in sentences:
        if len(sentence) <= max_chars:
            pieces.append(sentence)
            continue
        for start in range(0, len(sentence), max_chars):
            pieces.append(sentence[start:start + max_chars])

    chunks: List[str] = []
    current: List[str] = []
    current_len = 0
    for piece in pieces:
        addition = len(piece) + (1 if current else 0)
        if current and current_len + addition > max_chars:
            chunks.append("".join(current))
            keep = current[-overlap_sentences:] if overlap_sentences > 0 else []
            current = list(keep)
            current_len = sum(len(item) for item in current)
        current.append(piece)
        current_len += len(piece)
    if current:
        chunks.append("".join(current))
    return chunks


# ---------------------------------------------------------------------------
# 统一记录构造与校验
# ---------------------------------------------------------------------------
def make_record(
    *,
    clause_id: str,
    text: str,
    doc_id: str,
    dataset_id: str,
    task: str,
    module: str,
    risk_type: Optional[str] = None,
    level: Optional[str] = None,
    contract_type: Optional[str] = None,
    elements: Optional[Dict[str, Any]] = None,
    split: Optional[str] = None,
    meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """构造一条统一记录（字段顺序 = `UNIFIED_FIELDS`，便于人工比对与 diff）。"""
    record: Dict[str, Any] = {
        "clause_id": clause_id,
        "doc_id": doc_id,
        "text": text,
        "risk_type": risk_type,
        "level": level,
        "contract_type": contract_type,
        "task": task,
        "module": module,
        "lang": detect_lang(text),
        "source_dataset": dataset_id,
        "source_url": None,
        "license": None,
        "license_status": None,
        "commercial_ok": None,
        "split": split,
        "elements": elements or {},
        "meta": meta or {},
    }
    return record


def validate_record(record: Dict[str, Any]) -> List[str]:
    """返回问题列表（空列表 = 通过）。用于 `unify.py` 的落盘前自检。"""
    problems: List[str] = []
    for field in UNIFIED_FIELDS:
        if field not in record:
            problems.append(f"缺字段 {field}")
    if not isinstance(record.get("text"), str) or not record.get("text", "").strip():
        problems.append("text 为空")
    if not isinstance(record.get("clause_id"), str) or not record.get("clause_id", "").strip():
        problems.append("clause_id 为空")
    if not isinstance(record.get("doc_id"), str) or not record.get("doc_id", "").strip():
        problems.append("doc_id 为空")
    risk_type = record.get("risk_type")
    if risk_type is not None and risk_type not in RISK_TYPES:
        problems.append(f"risk_type 不在 12 类闭集内：{risk_type!r}")
    level = record.get("level")
    if level is not None and level not in RISK_LEVELS:
        problems.append(f"level 不在 高/中/低 内：{level!r}")
    contract_type = record.get("contract_type")
    if contract_type is not None and contract_type not in CONTRACT_TYPES and contract_type != CONTRACT_TYPE_UNKNOWN:
        problems.append(f"contract_type 不在 5 类枚举内：{contract_type!r}")
    if record.get("task") not in TASKS:
        problems.append(f"task 非法：{record.get('task')!r}")
    if record.get("split") not in ("train", "val", "test", None):
        problems.append(f"split 非法：{record.get('split')!r}")
    elements = record.get("elements")
    if not isinstance(elements, dict):
        problems.append("elements 必须是对象")
    else:
        for key in elements:
            if key not in ELEMENT_FIELDS:
                problems.append(f"elements 含未知字段：{key!r}")
    return problems
