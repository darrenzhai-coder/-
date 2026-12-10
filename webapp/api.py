"""框架无关的 Web 请求处理器（契约 §10.6）。

设计要点
--------
1. **纯函数入口**：``handle(method, path, query, headers, body_bytes)``
   返回 ``(status, headers, body_bytes)``。不依赖任何 Web 框架、不启动服务器，
   因此 unittest 可以直接构造请求字节流并断言响应，无需端口/线程。
2. **零第三方依赖**：multipart 用 stdlib ``email`` 解析，存储用 stdlib ``sqlite3``
   （或内存兜底），静态资源直接读文件。
3. **优雅降级**（集成期依赖可能尚未就绪，均不抛异常）：
   - ``contract_review.loaders`` 缺失 → 只接受粘贴文本与 ``.txt/.md`` 直读，其余后缀 400 + 安装提示；
   - ``contract_review.store`` 缺失 → 进程内内存字典兜底（同样实现 §10.3 方法集）；
   - ``contract_review.cross_clause`` 缺失 → 用本模块内的极简启发式兜底，输出打 ``source`` 标记；
   - ``contract_review.offline_engine`` 缺失（审核引擎未就绪）→ POST /api/review 返回 503 + 明确原因。
4. **反馈闭环**：标注写入 Store.feedbacks（或内存兜底）→ ``POST /api/feedback/export``
   落盘 §5.4 格式 JSON → ``POST /api/feedback/learn`` 交给 FeedbackAgent 消费。
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import parse_qs, unquote, urlsplit

VERSION = "1.0.0"

WEBAPP_DIR = Path(__file__).resolve().parent
ROOT = WEBAPP_DIR.parent
STATIC_DIR = WEBAPP_DIR / "static"
DEFAULT_DB_PATH = ROOT / "out" / "app.db"
METRICS_PATH = ROOT / "out" / "eval" / "metrics.json"
STANDARD_CLAUSES_PATH = ROOT / "data" / "standard_clauses.json"
FEEDBACK_DIR = ROOT / "out" / "feedback"
MAX_BODY_BYTES = 32 * 1024 * 1024  # 32MB：扫描件 PDF 也放得下

# ---------------------------------------------------------------------------
# 依赖探测（全部降级，不在导入期抛异常）
# ---------------------------------------------------------------------------
DEPENDENCIES: Dict[str, Any] = {
    "orchestrator": False,
    "loaders": False,
    "store": False,
    "cross_clause": False,
    "engine": None,
    "notes": [],
}

try:
    from contract_review import constants as C  # noqa: N812
    from contract_review.config import Config
    from contract_review.orchestrator import Orchestrator

    DEPENDENCIES["orchestrator"] = True
except Exception as exc:  # pragma: no cover - 仅在仓库结构损坏时触发
    C = None  # type: ignore[assignment]
    Config = None  # type: ignore[assignment]
    Orchestrator = None  # type: ignore[assignment]
    DEPENDENCIES["notes"].append(f"contract_review.orchestrator 不可用：{type(exc).__name__}: {exc}")

try:
    from contract_review.loaders import load_document as _load_document
    from contract_review.loaders import supported_suffixes as _supported_suffixes

    DEPENDENCIES["loaders"] = True
except Exception as exc:
    _load_document = None  # type: ignore[assignment]
    _supported_suffixes = None  # type: ignore[assignment]
    DEPENDENCIES["notes"].append(f"contract_review.loaders 不可用（降级为纯文本输入）：{type(exc).__name__}: {exc}")

try:
    from contract_review.store import Store as _RealStore

    DEPENDENCIES["store"] = True
except Exception as exc:
    _RealStore = None  # type: ignore[assignment]
    DEPENDENCIES["notes"].append(f"contract_review.store 不可用（降级为内存字典）：{type(exc).__name__}: {exc}")

try:
    from contract_review.cross_clause import analyze as _analyze_cross_clause

    DEPENDENCIES["cross_clause"] = True
except Exception as exc:
    _analyze_cross_clause = None  # type: ignore[assignment]
    DEPENDENCIES["notes"].append(f"contract_review.cross_clause 不可用（降级为内置启发式）：{type(exc).__name__}: {exc}")

TEXT_SUFFIXES = {".txt", ".md", ".markdown", ".text", ".csv", ".json", ".log"}

# 契约增量（lead 裁决）：反馈学习 Agent 按这四类分别生成规则更新建议
ERROR_TYPES: Tuple[str, ...] = ("漏报", "误报", "等级错误", "建议不合适")

ELEMENT_FIELDS: Tuple[Tuple[str, str], ...] = (
    ("party_a", "甲方"),
    ("party_b", "乙方"),
    ("sign_date", "签署日期"),
    ("amount", "合同金额"),
    ("performance_period", "履行期限"),
    ("dispute_resolution", "争议解决"),
)


# ---------------------------------------------------------------------------
# 内存兜底 Store（与契约 §10.3 方法集一致）
# ---------------------------------------------------------------------------
class MemoryStore:
    """``contract_review.store.Store`` 不可用时的进程内兜底实现。

    只保证接口形状与语义，不做持久化；进程重启即丢失。README 已注明。
    """

    def __init__(self, db_path: str = "") -> None:
        self.db_path = db_path or ":memory:"
        self._reviews: Dict[str, dict] = {}
        self._order: List[str] = []
        self._feedbacks: List[dict] = []
        self._templates: Dict[str, dict] = {}
        self._settings: Dict[str, Any] = {}
        self._lock = threading.Lock()
        self._feedback_seq = 0

    # --- settings（契约 §11.3：与 Store 同签名同语义） ---
    def save_setting(self, key: str, value: Any) -> None:
        with self._lock:
            self._settings[str(key)] = value

    def list_settings(self) -> Dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(self._settings, ensure_ascii=False))

    def delete_setting(self, key: str) -> None:
        with self._lock:
            self._settings.pop(str(key), None)

    def clear_settings(self) -> int:
        with self._lock:
            count = len(self._settings)
            self._settings.clear()
            return count

    # --- reviews ---
    def save_review(
        self,
        review_id: str,
        filename: str,
        contract_type: Optional[str],
        mode: str,
        prompt_versions: dict,
        risk_summary: dict,
        report_md: str,
        report_html: str,
        payload: dict,
        state: str,
        created_at: str,
    ) -> None:
        with self._lock:
            if review_id not in self._reviews:
                self._order.insert(0, review_id)
            self._reviews[review_id] = {
                "review_id": review_id,
                "filename": filename,
                "contract_type": contract_type,
                "mode": mode,
                "prompt_versions": prompt_versions or {},
                "risk_summary": risk_summary or {},
                "report_md": report_md,
                "report_html": report_html,
                "payload": payload or {},
                "state": state,
                "created_at": created_at,
            }

    def get_review(self, review_id: str) -> Optional[dict]:
        with self._lock:
            row = self._reviews.get(review_id)
            return json.loads(json.dumps(row, ensure_ascii=False)) if row else None

    def list_reviews(self, limit: int = 50) -> List[dict]:
        with self._lock:
            rows = [self._reviews[i] for i in self._order[: max(0, int(limit))] if i in self._reviews]
        return [
            {
                "review_id": r["review_id"],
                "filename": r["filename"],
                "contract_type": r["contract_type"],
                "state": r["state"],
                "risk_summary": r["risk_summary"],
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    # --- feedback ---
    def add_feedback(
        self,
        review_id: str,
        risk_key: str,
        risk_type: str,
        level: str,
        verdict: str,
        note: str = "",
        created_at: str = "",
        error_type: str = "",
        suggested_keywords: Optional[List[str]] = None,
    ) -> int:
        normalized = {"正确": "correct", "错误": "wrong"}.get(str(verdict).strip(), str(verdict).strip().lower())
        if normalized not in ("correct", "wrong"):
            raise ValueError(f"verdict 必须是 'correct'/'wrong'（或 '正确'/'错误'），收到：{verdict!r}")
        risk_key = risk_key or ""
        note = note or ""
        if normalized == "wrong" and not risk_key.strip() and not note.strip():
            raise ValueError("verdict='wrong' 时必须提供 note 或 risk_key 以说明错误原因")
        with self._lock:
            self._feedback_seq += 1
            self._feedbacks.append(
                {
                    "id": self._feedback_seq,
                    "review_id": review_id,
                    "risk_key": risk_key,
                    "risk_type": risk_type,
                    "level": level,
                    "verdict": normalized,
                    "note": note,
                    "error_type": error_type or "",
                    "suggested_keywords": list(suggested_keywords or []),
                    "created_at": created_at or _now(),
                }
            )
            return self._feedback_seq

    def list_feedback(self, review_id: Optional[str] = None) -> List[dict]:
        with self._lock:
            items = list(self._feedbacks)
        if review_id:
            items = [i for i in items if i["review_id"] == review_id]
        return items

    def export_feedback_json(self, path: str) -> str:
        """与 ``contract_review.store.Store`` 同一去重口径（契约增量 D-5）。

        - 按 ``(review_id, risk_key)`` 只保留**最新**一条标注；``risk_key`` 为空的
          记录原样保留（不参与去重，不静默丢数据）；
        - 顶层写 ``manifest``（``total_raw`` / ``total_exported`` / ``deduplicated`` /
          ``kept_without_risk_key``），空库仍保持契约 §5.4 的 ``{"items": []}`` 形态。
        """
        with self._lock:
            rows = [dict(row) for row in self._feedbacks]
            reviews = {rid: dict(row) for rid, row in self._reviews.items()}

        total_raw = len(rows)
        survivors: Dict[int, dict] = {}
        latest_position: Dict[Tuple[str, str], int] = {}
        for position, row in enumerate(rows):
            risk_key = str(row.get("risk_key") or "").strip()
            if not risk_key:
                survivors[position] = row
                continue
            key = (str(row.get("review_id") or ""), risk_key)
            previous = latest_position.get(key)
            if previous is not None:
                survivors.pop(previous, None)
            latest_position[key] = position
            survivors[position] = row
        kept = [survivors[position] for position in sorted(survivors)]

        items = [
            _feedback_export_item(row, reviews.get(str(row.get("review_id") or ""), {}))
            for row in kept
        ]
        payload: Dict[str, Any] = {"items": items}
        if total_raw:
            payload["manifest"] = {
                "generated_at": _now(),
                "dedupe_key": "(review_id, risk_key)",
                "total_raw": total_raw,
                "total_exported": len(items),
                "deduplicated": total_raw - len(items),
                "kept_without_risk_key": sum(
                    1 for row in kept if not str(row.get("risk_key") or "").strip()
                ),
            }
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        return str(path)

    # --- templates ---
    def save_template(self, template_id: str, name: str, clauses: List[dict]) -> None:
        with self._lock:
            self._templates[template_id] = {
                "template_id": template_id,
                "name": name,
                "clauses": clauses or [],
                "created_at": _now(),
            }

    def get_template(self, template_id: str) -> Optional[dict]:
        with self._lock:
            row = self._templates.get(template_id)
            return json.loads(json.dumps(row, ensure_ascii=False)) if row else None

    def list_templates(self) -> List[dict]:
        with self._lock:
            return [
                {
                    "template_id": t["template_id"],
                    "name": t["name"],
                    "clause_count": len(t.get("clauses") or []),
                    "created_at": t.get("created_at", ""),
                }
                for t in self._templates.values()
            ]

    def schema_sql(self) -> str:
        return "-- MemoryStore: 无 DDL（内存兜底，重启即失）"

    def close(self) -> None:  # 与真实 Store 对齐
        return None


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _feedback_export_item(item: dict, review: dict) -> dict:
    """把一条标注映射为契约 §5.4 的 FeedbackAgent 输入条目（内存兜底 Store 用）。

    显式采集的 ``error_type`` / ``suggested_keywords`` 优先；缺失时才从 note 推断。
    """
    verdict_raw = str(item.get("verdict") or "").strip()
    wrong = verdict_raw.lower() in ("wrong", "错误", "误", "false", "0")
    note = str(item.get("note") or "")
    error_type = str(item.get("error_type") or "")
    if not error_type:
        for candidate in ERROR_TYPES:
            if candidate in note:
                error_type = candidate
                break
        if not error_type and wrong:
            error_type = "误报"
    keywords = [str(k) for k in (item.get("suggested_keywords") or []) if str(k).strip()]
    if not keywords:
        keywords = re.findall(r"[\u4e00-\u9fa5]{2,}", note)[:5]
    return {
        "risk_type": item.get("risk_type") or "",
        "verdict": "错误" if wrong else "正确",
        "error_type": error_type if wrong else "",
        "sample": (review or {}).get("filename") or item.get("review_id") or "",
        "clause_id": str(item.get("risk_key") or "").split("|")[0],
        "note": note,
        "suggested_keywords": keywords,
    }


# ---------------------------------------------------------------------------
# 运行上下文
# ---------------------------------------------------------------------------
class WebContext:
    """进程级上下文：存储句柄、配置与运行期记录。"""

    def __init__(self, db_path: str = "", offline: bool = True, store: Any = None) -> None:
        self.db_path = db_path or str(DEFAULT_DB_PATH)
        self.offline = offline
        self._store = store
        self._store_kind = (
            "" if store is None else ("memory" if isinstance(store, MemoryStore) else "sqlite")
        )
        self._lock = threading.Lock()
        self.started_at = time.time()
        # 设置持久化兜底（契约 §11.3 方法缺失时使用；见 _save_setting）
        self.memory_settings: Dict[str, Any] = {}
        self.settings_notes: List[str] = []

    # --- store ---
    @property
    def store(self) -> Any:
        with self._lock:
            if self._store is None:
                self._store, self._store_kind = _open_store(self.db_path)
            return self._store

    @property
    def store_kind(self) -> str:
        _ = self.store
        return self._store_kind

    def reset_store(self) -> None:
        with self._lock:
            self._store = None
            self._store_kind = ""

    def note_settings(self, message: str) -> None:
        """记录一次设置持久化降级（去重后进入 /api/capabilities 的 notes）。"""
        if message not in self.settings_notes:
            self.settings_notes.append(message)
            DEPENDENCIES["notes"].append(message)

    @property
    def settings_persistent(self) -> bool:
        """Store 是否提供 §11.3 的四个方法（否则设置只活在进程内）。"""
        store = self.store
        return all(
            callable(getattr(store, name, None))
            for name in ("save_setting", "list_settings", "delete_setting", "clear_settings")
        )

    # --- config / orchestrator ---
    def effective_mode(self) -> str:
        """生效运行模式（持久化设置 > 启动参数）。"""
        effective, _invalid = effective_settings(self)
        mode = effective.get("mode")
        return mode if mode in ("offline", "llm") else ("offline" if self.offline else "llm")

    def config(self) -> Any:
        """**有效配置** = 环境变量/默认值 ← 持久化设置覆盖（契约 §11 生效规则）。

        历史缺陷：这里曾只返回 ``Config(offline=self.offline)``，于是设置面板改了也没用。
        """
        if Config is None:
            raise RuntimeError("contract_review.config 不可用")
        effective, _invalid = effective_settings(self)
        kwargs: Dict[str, Any] = {}
        for key, field_name in _SETTING_TO_CONFIG.items():
            if key in effective:
                kwargs[field_name] = effective[key]
        return Config(
            offline=(self.effective_mode() == "offline"),
            api_key=effective_api_key(self),
            **kwargs,
        )

    def build_orchestrator(self) -> Any:
        """构造总控。引擎缺失时抛异常，由调用方转成 503。"""
        if Orchestrator is None:
            raise RuntimeError("contract_review.orchestrator 不可用")
        return Orchestrator(self.config())


_CONTEXT = WebContext()
_CONTEXT_LOCK = threading.Lock()


def _open_store(db_path: str) -> Tuple[Any, str]:
    if _RealStore is not None:
        try:
            store = _RealStore(db_path)
            return store, "sqlite"
        except Exception as exc:  # 建库失败不阻断服务，降级内存
            DEPENDENCIES["notes"].append(f"SQLite Store 初始化失败，降级内存：{type(exc).__name__}: {exc}")
    return MemoryStore(db_path), "memory"


def get_context() -> WebContext:
    return _CONTEXT


def configure(**kwargs: Any) -> WebContext:
    """供 unittest / server.py 注入：db_path、offline、store。"""
    global _CONTEXT
    with _CONTEXT_LOCK:
        _CONTEXT = WebContext(
            db_path=kwargs.get("db_path") or "",
            offline=bool(kwargs.get("offline", True)),
            store=kwargs.get("store"),
        )
        return _CONTEXT


def reset() -> WebContext:
    return configure()


def capabilities() -> dict:
    """前端据此决定是否显示文件上传、是否提示引擎未就绪。"""
    engine_ready = True
    engine_error = ""
    if Orchestrator is None:
        engine_ready, engine_error = False, "contract_review.orchestrator 不可用"
    else:
        try:
            from contract_review.llm import build_client  # noqa: F401

            build_client(_CONTEXT.config())
        except Exception as exc:
            engine_ready = False
            engine_error = f"{type(exc).__name__}: {exc}"
    suffixes = {}
    if _supported_suffixes is not None:
        try:
            suffixes = dict(_supported_suffixes())
        except Exception:
            suffixes = {}
    return {
        "loaders": bool(DEPENDENCIES["loaders"]),
        "loaders_suffixes": suffixes,
        "store": _CONTEXT.store_kind,
        "store_impl": "sqlite" if DEPENDENCIES["store"] else "memory",
        "cross_clause": bool(DEPENDENCIES["cross_clause"]),
        "engine_ready": engine_ready,
        "engine_error": engine_error,
        "text_only": not DEPENDENCIES["loaders"],
        "notes": list(DEPENDENCIES["notes"]),
        "offline": _CONTEXT.effective_mode() == "offline",
        "mode": _CONTEXT.effective_mode(),
        "settings_persistent": _CONTEXT.settings_persistent,
    }


# ---------------------------------------------------------------------------
# 设置面板（契约 §11）
# ---------------------------------------------------------------------------
# 可改设置项（§11.1 冻结）
EDITABLE_SETTINGS: Tuple[str, ...] = (
    "mode",
    "api_key",
    "base_url",
    "model",
    "temperature",
    "max_tokens",
    "agent_timeout",
    "timeout_retries",
    "redo_max_retries",
    "parallel",
    "max_workers",
    "enable_ocr",
    "enable_compliance",
    "default_prompt_version",
    "prompt_versions",
)
# 只读项（写入尝试 → 400）
READONLY_SETTINGS: Tuple[str, ...] = ("db_path", "store_kind", "version")

# 设置项 → Config 字段名（mode/api_key 单独处理）
_SETTING_TO_CONFIG: Dict[str, str] = {
    "base_url": "base_url",
    "model": "model",
    "temperature": "temperature",
    "max_tokens": "max_tokens",
    "agent_timeout": "agent_timeout",
    "timeout_retries": "timeout_retries",
    "redo_max_retries": "redo_max_retries",
    "parallel": "parallel",
    "max_workers": "max_workers",
    "enable_ocr": "enable_ocr",
    "enable_compliance": "enable_compliance",
    "default_prompt_version": "default_prompt_version",
    "prompt_versions": "prompt_versions",
}

_OCR_MODES = ("auto", "always", "never")


def _prompt_versions_available() -> Dict[str, List[str]]:
    """{agent_name: [可用版本]}，来自提示词注册表（缺失时返回 {}）。"""
    out: Dict[str, List[str]] = {}
    try:
        from contract_review.prompts import versions_of
    except Exception:
        return out
    agents = list(C.ALL_AGENTS) if C is not None else []
    for agent in agents:
        try:
            out[agent] = [str(v) for v in versions_of(agent)]
        except Exception:
            out[agent] = []
    return out


def _all_prompt_versions() -> List[str]:
    versions: List[str] = []
    for items in _prompt_versions_available().values():
        for version in items:
            if version not in versions:
                versions.append(version)
    return versions


def _as_number(value: Any) -> Optional[float]:
    """数值化（bool 不算数值，避免 True 被当成 1）。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _as_int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and float(value).is_integer():
        return int(value)
    return None


def validate_setting(key: str, value: Any) -> Tuple[bool, Any, str]:
    """逐项校验（§11.1）。返回 (是否合法, 归一化值, 字段级错误)。"""
    if key == "mode":
        if value not in ("offline", "llm"):
            return False, None, "必须是 offline 或 llm"
        return True, value, ""
    if key == "api_key":
        if value is None:
            return True, "", ""
        if not isinstance(value, str):
            return False, None, "必须是字符串（传空字符串表示清除）"
        return True, value.strip(), ""
    if key == "base_url":
        if not isinstance(value, str) or not value.strip():
            return False, None, "不能为空"
        if not value.strip().lower().startswith(("http://", "https://")):
            return False, None, "必须是 http:// 或 https:// 开头的地址"
        return True, value.strip(), ""
    if key == "model":
        if not isinstance(value, str) or not value.strip():
            return False, None, "不能为空"
        return True, value.strip(), ""
    if key == "temperature":
        number = _as_number(value)
        if number is None:
            return False, None, "必须是数值"
        if not (0.0 <= number <= 2.0):
            return False, None, "必须在 0~2 之间"
        return True, number, ""
    if key == "max_tokens":
        number = _as_int(value)
        if number is None:
            return False, None, "必须是整数"
        if not (256 <= number <= 32000):
            return False, None, "必须是 256~32000 的整数"
        return True, number, ""
    if key == "agent_timeout":
        number = _as_number(value)
        if number is None:
            return False, None, "必须是数值"
        if not (1.0 <= number <= 600.0):
            return False, None, "必须在 1~600 秒之间"
        return True, number, ""
    if key == "timeout_retries":
        number = _as_int(value)
        if number is None:
            return False, None, "必须是整数"
        if not (0 <= number <= 5):
            return False, None, "必须是 0~5 的整数"
        return True, number, ""
    if key == "redo_max_retries":
        number = _as_int(value)
        if number is None:
            return False, None, "必须是整数"
        if not (0 <= number <= 5):
            return False, None, "必须是 0~5 的整数"
        return True, number, ""
    if key == "parallel":
        if not isinstance(value, bool):
            return False, None, "必须是布尔值 true/false"
        return True, value, ""
    if key == "max_workers":
        number = _as_int(value)
        if number is None:
            return False, None, "必须是整数"
        if not (1 <= number <= 16):
            return False, None, "必须是 1~16 的整数"
        return True, number, ""
    if key == "enable_ocr":
        if value not in _OCR_MODES:
            return False, None, "必须是 auto / always / never 之一"
        return True, value, ""
    if key == "enable_compliance":
        if not isinstance(value, bool):
            return False, None, "必须是布尔值 true/false"
        return True, value, ""
    if key == "default_prompt_version":
        if not isinstance(value, str) or not value.strip():
            return False, None, "不能为空"
        available = _all_prompt_versions()
        if available and value.strip() not in available:
            return False, None, "提示词版本不存在，可选：" + "、".join(available)
        return True, value.strip(), ""
    if key == "prompt_versions":
        if not isinstance(value, dict):
            return False, None, "必须是对象 {agent_name: version}"
        known_agents = set(_prompt_versions_available())
        all_versions = _all_prompt_versions()
        normalized: Dict[str, str] = {}
        bad: List[str] = []
        for agent, version in value.items():
            agent_name = str(agent)
            version_name = str(version)
            if known_agents and agent_name not in known_agents:
                bad.append(f"{agent_name}（未知 Agent）")
            elif all_versions and version_name not in all_versions:
                bad.append(f"{agent_name}={version_name}（版本不存在）")
            else:
                normalized[agent_name] = version_name
        if bad:
            return False, None, "存在非法条目：" + "、".join(bad[:5])
        return True, normalized, ""
    return False, None, "未知设置项"


# --- 持久化（§11.3 方法可能尚未就绪 → getattr 探测 + 进程内兜底） -------------
def _persisted_settings(ctx: "WebContext") -> Dict[str, Any]:
    store = ctx.store
    getter = getattr(store, "list_settings", None)
    if callable(getter):
        try:
            data = getter()
            if isinstance(data, dict):
                return dict(data)
            ctx.note_settings(f"Store.list_settings() 返回 {type(data).__name__}，应为 dict；已忽略")
        except Exception as exc:
            ctx.note_settings(f"Store.list_settings() 调用失败，设置回落进程内：{type(exc).__name__}: {exc}")
    else:
        ctx.note_settings(
            "Store 尚未提供 save_setting/list_settings/delete_setting/clear_settings"
            "（契约 §11.3 并行开发中）：设置仅保存在进程内，重启即失。"
        )
    return dict(ctx.memory_settings)


def _save_setting(ctx: "WebContext", key: str, value: Any) -> None:
    store = ctx.store
    saver = getattr(store, "save_setting", None)
    if callable(saver):
        try:
            saver(key, value)
            return
        except Exception as exc:
            ctx.note_settings(f"Store.save_setting() 调用失败，已写进程内：{type(exc).__name__}: {exc}")
    ctx.memory_settings[key] = value


def _clear_settings(ctx: "WebContext") -> int:
    store = ctx.store
    clearer = getattr(store, "clear_settings", None)
    count = 0
    if callable(clearer):
        try:
            count = int(clearer() or 0)
        except Exception as exc:
            ctx.note_settings(f"Store.clear_settings() 调用失败：{type(exc).__name__}: {exc}")
    count += len(ctx.memory_settings)
    ctx.memory_settings.clear()
    return count


def _env_defaults(ctx: "WebContext") -> Dict[str, Any]:
    """环境变量/默认值基线（不含 api_key，密钥永不外传）。"""
    base = Config() if Config is not None else None
    return {
        "mode": "offline" if ctx.offline else "llm",
        "base_url": getattr(base, "base_url", ""),
        "model": getattr(base, "model", ""),
        "temperature": float(getattr(base, "temperature", 0.2)),
        "max_tokens": int(getattr(base, "max_tokens", 3000)),
        "agent_timeout": float(getattr(base, "agent_timeout", 60.0)),
        "timeout_retries": int(getattr(base, "timeout_retries", 1)),
        "redo_max_retries": int(getattr(base, "redo_max_retries", 2)),
        "parallel": bool(getattr(base, "parallel", True)),
        "max_workers": int(getattr(base, "max_workers", 4)),
        "enable_ocr": str(getattr(base, "enable_ocr", "auto")),
        "enable_compliance": bool(getattr(base, "enable_compliance", True)),
        "default_prompt_version": str(getattr(base, "default_prompt_version", "v1.1")),
        "prompt_versions": dict(getattr(base, "prompt_versions", {}) or {}),
    }


def effective_settings(ctx: "WebContext") -> Tuple[Dict[str, Any], Dict[str, str]]:
    """生效设置 = 环境变量/默认值 ← 持久化覆盖。返回 (设置, 被忽略的非法持久值)。"""
    effective = _env_defaults(ctx)
    invalid: Dict[str, str] = {}
    for key, value in _persisted_settings(ctx).items():
        if key == "api_key":
            continue  # 只写不读，单独处理
        if key in READONLY_SETTINGS:
            invalid[key] = "只读字段"
            continue
        if key not in EDITABLE_SETTINGS:
            invalid[key] = "未知设置项"
            continue
        ok, normalized, error = validate_setting(key, value)
        if ok:
            effective[key] = normalized
        else:
            invalid[key] = error
    if effective.get("mode") not in ("offline", "llm"):
        effective["mode"] = "offline" if ctx.offline else "llm"
    for key, error in invalid.items():
        ctx.note_settings(f"持久化设置 {key} 非法（{error}），已忽略该覆盖值")
    return effective, invalid


def effective_api_key(ctx: "WebContext") -> Optional[str]:
    """api_key 以设置为准；显式空串 = 清除；缺失才回落环境变量。"""
    persisted = _persisted_settings(ctx)
    if "api_key" in persisted:
        value = persisted.get("api_key")
        if value is None or value == "":
            return None
        return str(value)
    if Config is None:
        return None
    return getattr(Config(), "api_key", None)


def _mask_key(key: Optional[str]) -> str:
    if not key:
        return ""
    text = str(key)
    if len(text) <= 6:
        return "…"
    return text[:3] + "…" + text[-4:]


def _settings_payload(ctx: "WebContext") -> Dict[str, Any]:
    effective, _invalid = effective_settings(ctx)
    api_key = effective_api_key(ctx)
    return {
        "settings": effective,
        "readonly": {
            "db_path": ctx.db_path,
            "store_kind": ctx.store_kind,
            "version": VERSION,
        },
        "defaults": _env_defaults(ctx),
        "overridable": list(EDITABLE_SETTINGS),
        "prompt_versions_available": _prompt_versions_available(),
        "api_key_set": bool(api_key),
        "api_key_hint": _mask_key(api_key),
    }


def _handle_settings_get() -> Tuple[int, dict, bytes]:
    return _json_response(200, _settings_payload(get_context()))


def _handle_settings_put(headers: Any, body: Any) -> Tuple[int, dict, bytes]:
    ctx = get_context()
    data = _json_body(body)
    if not isinstance(data, dict) or not data:
        return _error(400, "请求体必须是非空 JSON 对象", fields={"body": "必须是非空 JSON 对象"})

    fields: Dict[str, str] = {}
    normalized: Dict[str, Any] = {}
    for key, value in data.items():
        if key in READONLY_SETTINGS:
            fields[key] = "只读字段，不可修改"
            continue
        if key not in EDITABLE_SETTINGS:
            fields[key] = "未知设置项"
            continue
        ok, clean, error = validate_setting(key, value)
        if not ok:
            fields[key] = error
            continue
        normalized[key] = clean
    if fields:
        return _error(400, "设置校验失败", fields=fields)

    for key, value in normalized.items():
        _save_setting(ctx, key, value)
    payload = _settings_payload(ctx)
    payload.update({"ok": True, "applied": True})
    return _json_response(200, payload)


def _handle_settings_reset() -> Tuple[int, dict, bytes]:
    ctx = get_context()
    cleared = _clear_settings(ctx)
    payload = _settings_payload(ctx)
    payload.update({"ok": True, "cleared": cleared, "applied": True})
    return _json_response(200, payload)


def _handle_settings_test_llm() -> Tuple[int, dict, bytes]:
    """用当前生效设置发一次最小请求；离线模式直接返回，不发任何网络请求（§11.2）。"""
    ctx = get_context()
    try:
        config = ctx.config()
    except Exception as exc:
        return _error(500, "读取生效配置失败", detail=f"{type(exc).__name__}: {exc}")

    if config.is_offline():
        return _json_response(
            200,
            {
                "ok": True,
                "mode": "offline",
                "model": config.model,
                "latency_ms": 0,
                "error": None,
                "note": "当前为离线规则引擎模式，未调用外部服务",
            },
        )

    started = time.time()
    try:
        from contract_review.llm import build_client

        client = build_client(config)
        result = client.generate(
            "你是连通性测试应答器，只回复 pong。",
            "ping",
            agent_name="设置面板连通性测试",
            prompt_version="v1.0",
            max_tokens=16,
            timeout=min(20.0, float(getattr(config, "agent_timeout", 60.0) or 60.0)),
        )
        latency = int((time.time() - started) * 1000)
        text = str(getattr(result, "text", "") or "")
        return _json_response(
            200,
            {
                "ok": True,
                "mode": "llm",
                "model": config.model,
                "latency_ms": latency,
                "error": None,
                "note": f"模型已响应（{len(text)} 字符）",
            },
        )
    except Exception as exc:
        latency = int((time.time() - started) * 1000)
        return _json_response(
            200,
            {
                "ok": False,
                "mode": "llm",
                "model": config.model,
                "latency_ms": latency,
                "error": f"{type(exc).__name__}: {exc}",
                "note": None,
            },
        )


# ---------------------------------------------------------------------------
# HTTP 工具
# ---------------------------------------------------------------------------
def _json_bytes(payload: Any) -> bytes:
    return json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")


def _json_response(status: int, payload: Any, extra: Optional[dict] = None) -> Tuple[int, dict, bytes]:
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    }
    if extra:
        headers.update(extra)
    return status, headers, _json_bytes(payload)


def _error(status: int, message: str, **extra: Any) -> Tuple[int, dict, bytes]:
    payload = {"error": message, "status": status}
    payload.update(extra)
    return _json_response(status, payload)


def _header(headers: Any, name: str) -> str:
    """大小写不敏感地取请求头（headers 可为 dict 或 [(k,v)]）。"""
    if not headers:
        return ""
    if isinstance(headers, dict):
        for key, value in headers.items():
            if str(key).lower() == name.lower():
                return str(value)
        return ""
    for pair in headers:
        try:
            key, value = pair
        except Exception:
            continue
        if str(key).lower() == name.lower():
            return str(value)
    return ""


def _normalize_query(query: Any) -> Dict[str, str]:
    """query 可为 None / dict[str,str] / dict[str,list] / 'a=1&b=2'。"""
    if not query:
        return {}
    if isinstance(query, str):
        return {k: v[0] for k, v in parse_qs(query, keep_blank_values=True).items()}
    if isinstance(query, dict):
        out: Dict[str, str] = {}
        for key, value in query.items():
            if isinstance(value, (list, tuple)):
                out[str(key)] = str(value[0]) if value else ""
            else:
                out[str(key)] = "" if value is None else str(value)
        return out
    return {}


def _body_bytes(body: Any) -> bytes:
    if body is None:
        return b""
    if isinstance(body, bytes):
        return body
    if isinstance(body, bytearray):
        return bytes(body)
    if isinstance(body, str):
        return body.encode("utf-8")
    return bytes(body)


def _json_body(body: Any) -> dict:
    raw = _body_bytes(body)
    if not raw:
        return {}
    try:
        parsed = json.loads(raw.decode("utf-8-sig"))
    except Exception:
        return {}
    return parsed if isinstance(parsed, dict) else {}


# ---------------------------------------------------------------------------
# multipart 解析（stdlib email）
# ---------------------------------------------------------------------------
def _fix_filename(name: str) -> str:
    """浏览器常把 UTF-8 文件名当 latin-1 发出来，这里尽力还原中文名。"""
    if not name:
        return name
    try:
        return name.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return name


def parse_multipart(content_type: str, body: bytes) -> Tuple[Dict[str, str], List[dict]]:
    """返回 (普通字段, 文件列表)。文件项：{"field","filename","content"}。"""
    from email import policy
    from email.parser import BytesParser

    fields: Dict[str, str] = {}
    files: List[dict] = []
    if "multipart/form-data" not in (content_type or "").lower():
        return fields, files
    raw = (
        b"Content-Type: "
        + content_type.encode("latin-1", "replace")
        + b"\r\nMIME-Version: 1.0\r\n\r\n"
        + body
    )
    try:
        message = BytesParser(policy=policy.default).parsebytes(raw)
    except Exception:
        return fields, files
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition") or ""
        filename = part.get_filename()
        payload = part.get_payload(decode=True) or b""
        if filename:
            files.append(
                {"field": str(name), "filename": _fix_filename(str(filename)), "content": payload}
            )
        elif name:
            charset = part.get_content_charset() or "utf-8"
            try:
                fields[str(name)] = payload.decode(charset, "replace")
            except LookupError:
                fields[str(name)] = payload.decode("utf-8", "replace")
    return fields, files


# ---------------------------------------------------------------------------
# 文本获取（loaders 可用时走 loaders，否则纯文本直读）
# ---------------------------------------------------------------------------
def _decode_text(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def _suffix_of(filename: str) -> str:
    return Path(filename or "").suffix.lower()


def extract_text(filename: str, data: bytes, tmp_dir: Path) -> Tuple[str, List[str], List[str], bool]:
    """把上传字节流转成合同文本。返回 (text, warnings, errors, needs_ocr)。不抛异常。"""
    suffix = _suffix_of(filename)
    if suffix in TEXT_SUFFIXES or not suffix:
        return _decode_text(data), [], [], False
    if _load_document is None:
        return (
            "",
            [],
            [
                f"文件加载器（contract_review.loaders）尚未就绪，无法解析 {suffix or '该'} 文件；"
                "请改用粘贴文本或 .txt/.md 上传。"
            ],
            False,
        )
    tmp_dir.mkdir(parents=True, exist_ok=True)
    target = tmp_dir / f"upload_{uuid.uuid4().hex[:8]}{suffix}"
    try:
        target.write_bytes(data)
        result = _load_document(str(target))
    except Exception as exc:
        return "", [], [f"文件解析失败：{type(exc).__name__}: {exc}"], False
    finally:
        # 上传的临时文件只用于本次解析，解析完立即清理（避免 out/_uploads 无限堆积）
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
    text = getattr(result, "text", "") or ""
    warnings = [str(w) for w in (getattr(result, "warnings", None) or [])]
    errors = [str(e) for e in (getattr(result, "errors", None) or [])]
    needs_ocr = bool(getattr(result, "needs_ocr", False))
    if needs_ocr and not text.strip():
        errors.append(
            "该文件需要 OCR 且当前环境未启用：请执行 `pip install pytesseract pillow` 并安装 "
            "Tesseract-OCR 引擎（含中文语言包 chi_sim），或改用文本粘贴。"
        )
    return text, warnings, errors, needs_ocr


# ---------------------------------------------------------------------------
# 结果整形
# ---------------------------------------------------------------------------
def _agent_output(envelopes: dict, agent_name: str) -> dict:
    envelope = (envelopes or {}).get(agent_name) or {}
    output = envelope.get("output") if isinstance(envelope, dict) else None
    return output if isinstance(output, dict) else {}


def _agent_confidence(envelopes: dict, agent_name: str) -> float:
    envelope = (envelopes or {}).get(agent_name) or {}
    try:
        return float(envelope.get("confidence") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def element_rows(elements: dict) -> List[dict]:
    """把 ExtractorAgent 输出压成前端可直接渲染的表格行。"""
    elements = elements or {}
    parties = elements.get("parties") if isinstance(elements.get("parties"), dict) else {}
    rows: List[dict] = []
    for key, label in ELEMENT_FIELDS:
        entry = parties.get(key) if key in ("party_a", "party_b") else elements.get(key)
        if isinstance(entry, dict):
            value = entry.get("value")
            position = entry.get("position")
            confidence = entry.get("confidence")
            note = entry.get("note")
        elif entry is None:
            value, position, confidence, note = None, None, None, None
        else:
            value, position, confidence, note = entry, None, None, None
        rows.append(
            {
                "field": key,
                "label": label,
                "value": value if value not in (None, "") else None,
                "position": position,
                "confidence": confidence,
                "note": note,
            }
        )
    return rows


def risk_key_of(risk: dict, index: int = 0) -> str:
    clause_id = str((risk or {}).get("clause_id") or "?")
    risk_type = str((risk or {}).get("risk_type") or "?")
    return f"{clause_id}|{risk_type}|{index}"


def _fallback_cross_clause(clauses: List[dict], risks: List[dict], comparisons: List[dict]) -> dict:
    """cross_clause 模块未就绪时的极简启发式兜底（只覆盖契约 §10.5 的四类冲突）。"""
    text = "\n".join(str((c or {}).get("content") or "") for c in clauses or [])
    nodes = []
    for clause in clauses or []:
        cid = str((clause or {}).get("clause_id") or "")
        related = [r for r in risks or [] if str((r or {}).get("clause_id")) == cid]
        nodes.append(
            {
                "id": cid,
                "label": (clause or {}).get("title") or "",
                "risk_level": (related[0] or {}).get("level") if related else None,
                "risk_types": [str((r or {}).get("risk_type")) for r in related],
            }
        )
    conflicts: List[dict] = []

    def _ids(pattern: str) -> List[str]:
        return [
            str((c or {}).get("clause_id") or "")
            for c in clauses or []
            if re.search(pattern, str((c or {}).get("content") or ""))
        ]

    unlimited = _ids(r"无限责任|不设上限|不受.{0,4}限制")
    capped = _ids(r"赔偿上限|不超过.{0,10}(万元|%|百分之)|以.{0,8}为限")
    if unlimited and capped:
        conflicts.append(
            {
                "clauses": [unlimited[0], capped[0]],
                "type": "赔偿上限矛盾",
                "description": f"{unlimited[0]} 约定无限责任，{capped[0]} 又约定赔偿上限",
                "severity": "高",
                "legal_basis": "《民法典》第584条",
                "suggestion": "统一为有上限的赔偿条款，删除无限责任表述",
            }
        )
    litigate = _ids(r"人民法院|诉讼")
    arbitrate = _ids(r"仲裁")
    if litigate and arbitrate:
        conflicts.append(
            {
                "clauses": [litigate[0], arbitrate[0]],
                "type": "争议解决冲突",
                "description": "诉讼管辖与仲裁条款并存，争议解决方式不唯一",
                "severity": "高",
                "legal_basis": "《仲裁法》第5条",
                "suggestion": "二者择一，保留仲裁或诉讼并删除另一条",
            }
        )
    auto_renew = _ids(r"自动续约|自动顺延|视为续约")
    fixed_term = _ids(r"有效期为|合同期限|自.{0,10}起至")
    if auto_renew and fixed_term:
        conflicts.append(
            {
                "clauses": [auto_renew[0], fixed_term[0]],
                "type": "期限矛盾",
                "description": "固定期限与自动续约并存，期满后法律状态不明确",
                "severity": "中",
                "legal_basis": "《民法典》第470条",
                "suggestion": "明确续约需双方书面确认，或删除自动续约条款",
            }
        )
    confidential = _ids(r"保密")
    ip_owner = _ids(r"知识产权.{0,10}(归|属于)")
    if confidential and ip_owner and confidential[0] != ip_owner[0]:
        conflicts.append(
            {
                "clauses": [confidential[0], ip_owner[0]],
                "type": "保密与知识产权归属冲突",
                "description": "保密期限与成果归属分别约定，成果使用范围可能与保密义务冲突",
                "severity": "中",
                "legal_basis": "《民法典》第509条",
                "suggestion": "在保密条款中排除知识产权成果的正常使用，并明确归属",
            }
        )
    edges = [
        {"source": c["clauses"][0], "target": c["clauses"][1], "kind": "risk_conflict", "reason": c["description"]}
        for c in conflicts
    ]
    return {
        "nodes": nodes,
        "edges": edges,
        "conflicts": conflicts,
        "summary": {"node_count": len(nodes), "edge_count": len(edges), "conflict_count": len(conflicts)},
        "source": "webapp.fallback",
        "note": "contract_review.cross_clause 尚未就绪，此处为内置极简启发式兜底（仅四类冲突）。",
    }


def analyze_cross_clause(clauses: List[dict], risks: List[dict], comparisons: List[dict]) -> dict:
    if _analyze_cross_clause is not None:
        try:
            result = _analyze_cross_clause(clauses, risks, comparisons)
            if isinstance(result, dict):
                result.setdefault("source", "contract_review.cross_clause")
                return result
        except Exception as exc:
            DEPENDENCIES["notes"].append(f"cross_clause.analyze 执行失败，改用内置兜底：{type(exc).__name__}: {exc}")
    return _fallback_cross_clause(clauses, risks, comparisons)


def trace_summary(trace: Sequence[dict]) -> List[dict]:
    keys = ("seq", "state", "agent", "status", "duration", "attempts", "degraded", "parallel_batch", "error")
    return [{k: item.get(k) for k in keys} for item in (trace or []) if isinstance(item, dict)]


# ---------------------------------------------------------------------------
# 报告（HTML 可直接打印为 PDF）
# ---------------------------------------------------------------------------
PRINT_ONLY_STYLE = """
  @page { size: A4; margin: 16mm; }
  @media print { .no-print { display: none !important; } }
  .print-btn { position: fixed; right: 24px; top: 20px; background: #2f5cff; color: #fff;
               border: 0; border-radius: 6px; padding: 10px 18px; font-size: 14px; cursor: pointer;
               box-shadow: 0 2px 10px rgba(0, 0, 0, .18); z-index: 9; }
"""

PRINT_STYLE = PRINT_ONLY_STYLE + """
  body { font-family: "Microsoft YaHei", "PingFang SC", "Helvetica Neue", Arial, sans-serif;
         line-height: 1.7; color: #1f2430; max-width: 900px; margin: 0 auto; padding: 24px; }
  h1 { border-bottom: 3px solid #2f5cff; padding-bottom: 8px; }
  h2 { margin-top: 28px; border-left: 5px solid #2f5cff; padding-left: 10px; }
  table { border-collapse: collapse; width: 100%; margin: 12px 0; }
  th, td { border: 1px solid #cfd6e4; padding: 6px 9px; text-align: left; vertical-align: top; }
  th { background: #eef2ff; }
  code, pre { background: #f5f7fb; border-radius: 4px; padding: 2px 5px; }
  pre { padding: 10px; overflow-x: auto; }
"""

PRINT_BUTTON = (
    '<button class="print-btn no-print" onclick="window.print()">打印 / 保存为 PDF</button>'
)

# 报告右上角品牌标识。放在**服务层**注入而不是审核引擎里：
# 引擎契约 §3.2 要求"确定性、不读文件"，让它去读 logo 图片会破坏该约束；
# 报告的品牌呈现属于展示层职责，由 Web 服务注入最合适（CLI 生成的独立 HTML 不含此图）。
REPORT_LOGO_STYLE = """
  .report-logo { width: 56px; height: 56px; float: right; margin: 0 0 8px 16px; }
  @media print { .report-logo { width: 48px; height: 48px; } }
"""
REPORT_LOGO = '<img src="/static/logo.png" alt="合同智能审核系统" class="report-logo">'


def _esc(text: Any) -> str:
    return (
        str(text if text is not None else "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _inline(text: str) -> str:
    out = _esc(text)
    out = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", out)
    out = re.sub(r"`([^`]+)`", r"<code>\1</code>", out)
    return out


def _render_table(rows: List[str]) -> str:
    body = [r for r in rows if not re.match(r"^\s*\|[\s:|-]+\|\s*$", r)]
    if not body:
        return ""
    html = ["<table>"]
    for index, row in enumerate(body):
        cells = [c.strip() for c in row.strip().strip("|").split("|")]
        tag = "th" if index == 0 else "td"
        html.append("<tr>" + "".join(f"<{tag}>{_inline(c)}</{tag}>" for c in cells) + "</tr>")
    html.append("</table>")
    return "\n".join(html)


def markdown_to_html(markdown: str) -> str:
    """极简 Markdown → HTML（标题/列表/表格/粗体/行内代码/代码块），无第三方依赖。"""
    out: List[str] = []
    table_buf: List[str] = []
    in_list = False
    in_code = False
    in_svg = False
    for line in (markdown or "").splitlines():
        stripped = line.rstrip()
        if stripped.strip().startswith("```"):
            if table_buf:
                out.append(_render_table(table_buf))
                table_buf = []
            if in_list:
                out.append("</ul>")
                in_list = False
            in_code = not in_code
            out.append("<pre><code>" if in_code else "</code></pre>")
            continue
        if in_code:
            out.append(_esc(stripped))
            continue
        # 原始 SVG 块逐行原样输出：既不包 <p>（会让浏览器跳出 SVG 上下文），也不转义。
        if in_svg:
            out.append(stripped)
            if "</svg>" in stripped:
                in_svg = False
            continue
        if stripped.lstrip().startswith("<svg"):
            out.append(stripped)
            in_svg = "</svg>" not in stripped
            continue
        if stripped.lstrip().startswith("|") and stripped.count("|") >= 2:
            table_buf.append(stripped)
            continue
        if table_buf:
            out.append(_render_table(table_buf))
            table_buf = []
        heading = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if heading:
            if in_list:
                out.append("</ul>")
                in_list = False
            level = len(heading.group(1))
            out.append(f"<h{level}>{_inline(heading.group(2))}</h{level}>")
            continue
        bullet = re.match(r"^\s*[-*+]\s+(.*)$", stripped)
        if bullet:
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{_inline(bullet.group(1))}</li>")
            continue
        if in_list:
            out.append("</ul>")
            in_list = False
        if not stripped.strip():
            continue
        out.append(f"<p>{_inline(stripped)}</p>")
    if table_buf:
        out.append(_render_table(table_buf))
    if in_list:
        out.append("</ul>")
    if in_code:
        out.append("</code></pre>")
    return "\n".join(out)


def _inject_print_support(html: str) -> str:
    """给"已经是完整文档"的报告注入 A4 打印规则、品牌 logo 与打印按钮（不覆盖其原有样式）。"""
    style = f"<style>{PRINT_ONLY_STYLE}{REPORT_LOGO_STYLE}</style>"
    lowered = html.lower()
    if "</head>" in lowered:
        index = lowered.rindex("</head>")
        html = html[:index] + style + html[index:]
    else:
        html = style + html
    match = re.search(r"<body[^>]*>", html, re.IGNORECASE)
    if match:
        html = html[: match.end()] + REPORT_LOGO + PRINT_BUTTON + html[match.end():]
    else:
        html = REPORT_LOGO + PRINT_BUTTON + html
    return html


_SVG_BLOCK_RE = re.compile(r"<svg\b.*?</svg>", re.S)


def repair_svg_paragraphs(html: str) -> str:
    """剥离 <svg> 块内被 Markdown 转换器误加的 <p> / </p>。

    背景（真实缺陷）：早期 ``_markdown_to_html`` 只判断 ``startswith("<svg")``，
    导致 SVG 的后续每一行都被包成 ``<p>``；浏览器在 ``<svg>`` 内遇到 HTML 元素 ``<p>``
    会**跳出 SVG 上下文**，``<rect>``/``<text>`` 随即失效——图表变成"标签竖排、柱子消失"。

    报告 HTML 是**审核时存库**的，所以历史记录里仍是坏结构；此函数在返回报告时就地修复，
    幂等且只影响 SVG 块，不触碰报告其它内容。
    """
    if not html or "<svg" not in html:
        return html

    def _fix(match: "re.Match[str]") -> str:
        block = match.group(0)
        # 仅当 <p> 紧跟着 SVG 子元素时才剥离，避免误删正常段落
        block = re.sub(
            r"<p>\s*(?=<(?:text|rect|g|path|circle|line|polygon|polyline|tspan|/svg))",
            "",
            block,
        )
        block = block.replace("</p>", "")
        # 旧报告没有 viewBox：缺它时 SVG 只按固定像素渲染，A4 打印（约 672px 可用宽）或窄窗口
        # 下不会缩放，图表右侧会被裁掉。这里按 width/height 补 viewBox + max-width。
        if "viewBox=" not in block:
            head = re.match(r"<svg\b[^>]*>", block)
            if head:
                tag = head.group(0)
                w = re.search(r'width="(\d+)"', tag)
                h = re.search(r'height="(\d+)"', tag)
                if w and h:
                    extra = f' viewBox="0 0 {w.group(1)} {h.group(1)}"'
                    if "max-width" not in tag:
                        extra += ' style="max-width:100%;height:auto"'
                    block = tag[:-1].rstrip() + extra + ">" + block[len(tag):]
        return block

    return _SVG_BLOCK_RE.sub(_fix, html)


def ensure_html_document(html: Optional[str], markdown: str, title: str, review_id: str) -> str:
    """保证返回的是一份完整 HTML 文档，可直接在浏览器打开并 Ctrl+P 存 PDF。"""
    if html and "<html" in html.lower():
        return _inject_print_support(repair_svg_paragraphs(html))
    body = repair_svg_paragraphs(html or markdown_to_html(markdown))
    return (
        "<!DOCTYPE html>\n<html lang=\"zh-CN\">\n<head>\n"
        '<meta charset="utf-8">\n'
        f"<title>{_esc(title)}</title>\n"
        f"<style>{PRINT_STYLE}{REPORT_LOGO_STYLE}</style>\n</head>\n<body>\n"
        f"{REPORT_LOGO}{PRINT_BUTTON}\n"
        f'<div class="meta no-print" style="color:#66708a;font-size:12px">审核编号：{_esc(review_id)}</div>\n'
        f"{body}\n</body>\n</html>\n"
    )


# ---------------------------------------------------------------------------
# 审核执行
# ---------------------------------------------------------------------------
def _resolve_template(template_id: str, store: Any) -> Tuple[Optional[List[dict]], Optional[Tuple[int, dict, bytes]]]:
    """返回 (标准条款列表, 错误响应)。template_id 为空 → (None, None) 用引擎默认模板。"""
    if not template_id or template_id in ("default", "builtin"):
        if STANDARD_CLAUSES_PATH.exists():
            try:
                raw = json.loads(STANDARD_CLAUSES_PATH.read_text(encoding="utf-8"))
                items = raw.get("standard_clauses") if isinstance(raw, dict) else raw
                if isinstance(items, list):
                    return [i for i in items if isinstance(i, dict)], None
            except Exception:
                return None, None
        return None, None
    row = None
    try:
        row = store.get_template(template_id)
    except Exception as exc:
        return None, _error(500, "读取模板失败", detail=f"{type(exc).__name__}: {exc}")
    if not row:
        return None, _error(404, f"模板不存在：{template_id}")
    clauses = row.get("clauses")
    if not isinstance(clauses, list):
        return None, _error(500, "模板结构异常：clauses 应为数组")
    return [c for c in clauses if isinstance(c, dict)], None


def run_review(text: str, filename: str, template_id: str, ctx: WebContext) -> Tuple[int, dict, bytes]:
    store = ctx.store
    standard_clauses, error = _resolve_template(template_id, store)
    if error is not None:
        return error
    try:
        orchestrator = ctx.build_orchestrator()
    except Exception as exc:
        return _error(
            503,
            "审核引擎当前不可用，无法执行审核",
            detail=f"{type(exc).__name__}: {exc}",
            hint="离线引擎（contract_review/offline_engine.py）或模型客户端尚未就绪；"
            "可先用 GET /api/capabilities 查看依赖状态。",
        )
    # 审核编号需在跑之前生成：它同时作为本次运行的落盘目录名
    review_id = time.strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:6]
    run_dir = ROOT / "out" / "web_runs" / review_id
    try:
        result = orchestrator.run(
            text,
            filename=filename,
            standard_clauses=standard_clauses,
            out_dir=str(run_dir),  # 与 CLI 一致：落盘 01..09 / report.md|html / trace.json / run_summary.json
        )
    except Exception as exc:  # 总控自身兜底，这里再兜一层，保证 HTTP 层不 500 空转
        return _error(500, "审核执行异常", detail=f"{type(exc).__name__}: {exc}")

    envelopes = dict(result.envelopes or {})
    risk_output = _agent_output(envelopes, C.AGENT_RISK) if C else {}
    extractor_output = _agent_output(envelopes, C.AGENT_EXTRACTOR) if C else {}
    comparator_output = _agent_output(envelopes, C.AGENT_COMPARATOR) if C else {}
    compliance_output = _agent_output(envelopes, C.AGENT_COMPLIANCE) if C else {}
    reporter_output = _agent_output(envelopes, C.AGENT_REPORTER) if C else {}
    parser_output = _agent_output(envelopes, C.AGENT_PARSER) if C else {}

    clauses = [c for c in (parser_output.get("clauses") or []) if isinstance(c, dict)]
    risks = [r for r in (risk_output.get("risks") or []) if isinstance(r, dict)]
    comparisons = [c for c in (comparator_output.get("comparisons") or []) if isinstance(c, dict)]
    for index, risk in enumerate(risks):
        risk["risk_key"] = risk_key_of(risk, index)

    risk_summary = risk_output.get("risk_summary") if isinstance(risk_output.get("risk_summary"), dict) else {}
    report_md = reporter_output.get("report_markdown") or ""
    report_html_raw = reporter_output.get("report_html") or ""
    cross_clause = analyze_cross_clause(clauses, risks, comparisons)

    created_at = _now()
    prompt_versions = {}
    if C is not None:
        for name, envelope in envelopes.items():
            if isinstance(envelope, dict) and envelope.get("prompt_version"):
                prompt_versions[name] = envelope["prompt_version"]

    payload = {
        "review_id": review_id,
        "filename": filename,
        "state": result.state,
        "contract_type": result.contract_type,
        "mode": result.mode,
        "created_at": created_at,
        "template_id": template_id or "default",
        "config": orchestrator.config.to_dict(),  # 生效配置快照（与 run_summary.json 的 config 同源；api_key 已掩码）
        "run_dir": result.out_dir,
        "confidence": _agent_confidence(envelopes, C.AGENT_CLASSIFIER) if C else 0.0,
        "elements": element_rows(extractor_output),
        "extractor": extractor_output,
        "risks": risks,
        "risk_summary": risk_summary,
        "comparisons": comparisons,
        "comparison_summary": {
            "missing_count": comparator_output.get("missing_count"),
            "deviated_count": comparator_output.get("deviated_count"),
        },
        "compliance": compliance_output,
        "cross_clause": cross_clause,
        "issues": list(result.issues or []),
        "warnings": list(result.warnings or []),
        "trace_summary": trace_summary(result.trace or []),
        "trace": list(result.trace or []),
        "envelopes": envelopes,
        "redo_count": result.redo_count,
        "prompt_versions": prompt_versions,
        "revise_history": [],
    }

    report_html = ensure_html_document(
        report_html_raw,
        report_md,
        f"合同审核报告 - {filename}",
        review_id,
    )
    payload["report_html"] = report_html

    try:
        store.save_review(
            review_id,
            filename,
            result.contract_type,
            result.mode,
            prompt_versions,
            risk_summary,
            report_md,
            report_html,
            payload,
            result.state,
            created_at,
        )
    except Exception as exc:
        payload["warnings"].append(f"结果持久化失败（内存仍可访问）：{type(exc).__name__}: {exc}")

    return _json_response(
        200,
        {
            "review_id": review_id,
            "state": result.state,
            "contract_type": result.contract_type,
            "risk_summary": risk_summary,
            "report_url": f"/api/review/{review_id}/report?format=html",
            "mode": result.mode,
            "warnings": list(result.warnings or []),
        },
    )


# ---------------------------------------------------------------------------
# 记录读取（兼容真实 Store 与内存兜底的行结构）
# ---------------------------------------------------------------------------
def _row_payload(row: dict) -> dict:
    payload = row.get("payload")
    if isinstance(payload, dict):
        return payload
    if isinstance(payload, str) and payload.strip():
        try:
            parsed = json.loads(payload)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return {}


def load_review(review_id: str, ctx: WebContext) -> Optional[dict]:
    try:
        row = ctx.store.get_review(review_id)
    except Exception:
        return None
    if not row:
        return None
    record = _row_payload(row)
    record.setdefault("review_id", row.get("review_id") or review_id)
    for key in ("filename", "contract_type", "state", "created_at", "mode"):
        if row.get(key) is not None and not record.get(key):
            record[key] = row.get(key)
    if not record.get("risk_summary") and isinstance(row.get("risk_summary"), dict):
        record["risk_summary"] = row["risk_summary"]
    if not record.get("report_md") and isinstance(row.get("report_md"), str):
        record["report_md"] = row["report_md"]
    if not record.get("report_html") and isinstance(row.get("report_html"), str):
        record["report_html"] = row["report_html"]
    return record


def _list_rows(limit: int, ctx: WebContext) -> List[dict]:
    try:
        rows = ctx.store.list_reviews(limit=limit)
    except Exception:
        return []
    items: List[dict] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        record = _row_payload(row)
        items.append(
            {
                "review_id": row.get("review_id") or record.get("review_id"),
                "filename": row.get("filename") or record.get("filename"),
                "contract_type": row.get("contract_type") or record.get("contract_type"),
                "state": row.get("state") or record.get("state"),
                "risk_summary": row.get("risk_summary") or record.get("risk_summary") or {},
                "created_at": row.get("created_at") or record.get("created_at"),
            }
        )
    return items


def _feedback_items(
    review_id: Optional[str], ctx: WebContext, record: Optional[dict] = None
) -> List[dict]:
    """review_id 为 None/空串时返回全部标注（契约 §10.3：None 表示不过滤）。

    与审核记录 payload 中留存的标注合并：Store 未持久化 ``error_type`` /
    ``suggested_keywords``（或读取旧库数据）时，详情页仍能看到显式采集值。
    """
    try:
        items = ctx.store.list_feedback(review_id or None)
    except Exception:
        items = []
    items = [i for i in (items or []) if isinstance(i, dict)]
    if not review_id:
        return items
    if record is None:
        record = load_review(review_id, ctx)
    extra = [i for i in ((record or {}).get("feedback") or []) if isinstance(i, dict)]
    if not extra:
        return items
    if not items:
        return extra
    by_id = {str(i.get("id")): i for i in extra if i.get("id") is not None}
    merged: List[dict] = []
    for item in items:
        saved = by_id.get(str(item.get("id")))
        if saved:
            item = dict(item)
            for key in ("error_type", "suggested_keywords", "note", "risk_key"):
                if not item.get(key) and saved.get(key):
                    item[key] = saved[key]
        merged.append(item)
    return merged


def _safe_call(fn, *args, **kwargs) -> Tuple[bool, Any, str]:
    try:
        return True, fn(*args, **kwargs), ""
    except Exception as exc:
        return False, None, f"{type(exc).__name__}: {exc}"


# ---------------------------------------------------------------------------
# 静态资源
# ---------------------------------------------------------------------------
STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".json": "application/json; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
}


def _static_response(rel_path: str) -> Tuple[int, dict, bytes]:
    safe = (rel_path or "index.html").lstrip("/").replace("\\", "/")
    if safe.startswith("static/"):
        safe = safe[len("static/"):]
    target = (STATIC_DIR / safe).resolve()
    try:
        target.relative_to(STATIC_DIR.resolve())
    except ValueError:
        return _error(403, "非法路径")
    if not target.is_file():
        return _error(404, f"静态资源不存在：{safe}")
    suffix = target.suffix.lower()
    headers = {
        "Content-Type": STATIC_TYPES.get(suffix, "application/octet-stream"),
        "Cache-Control": "no-cache",
    }
    return 200, headers, target.read_bytes()


# ---------------------------------------------------------------------------
# 路由
# ---------------------------------------------------------------------------
def _handle_review_post(query: dict, headers: Any, body: Any) -> Tuple[int, dict, bytes]:
    raw = _body_bytes(body)
    if len(raw) > MAX_BODY_BYTES:
        return _error(413, "请求体过大", limit=MAX_BODY_BYTES)
    content_type = _header(headers, "Content-Type")
    ctx = get_context()
    text = ""
    filename = "pasted_text.txt"
    template_id = ""
    warnings: List[str] = []

    if "multipart/form-data" in content_type.lower():
        fields, files = parse_multipart(content_type, raw)
        template_id = (fields.get("template_id") or "").strip()
        text = (fields.get("text") or "").strip()
        if files:
            upload = files[0]
            filename = upload["filename"] or "upload.txt"
            extracted, warns, errors, needs_ocr = extract_text(
                filename, upload["content"], ROOT / "out" / "_uploads"
            )
            warnings.extend(warns)
            if errors or not extracted.strip():
                # 契约增量（lead 裁决）：空文本 / 需 OCR 缺依赖 → 422，不把空文本送进流水线
                return _error(
                    422,
                    "无法从上传文件中提取到合同文本"
                    + ("（该文件需要 OCR）" if needs_ocr else ""),
                    details=errors or ["文件解析结果为空"],
                    filename=filename,
                    needs_ocr=needs_ocr,
                    hint="可改用粘贴文本，或安装对应依赖（.pdf → pip install pypdf；图片 → pytesseract + Tesseract chi_sim）。",
                )
            text = extracted
    elif "application/json" in content_type.lower() or raw.strip().startswith(b"{"):
        data = _json_body(raw)
        text = str(data.get("text") or "").strip()
        filename = str(data.get("filename") or "pasted_text.txt")
        template_id = str(data.get("template_id") or "").strip()
    else:
        # 容错：裸文本 body
        text = _body_bytes(body).decode("utf-8", "replace").strip()

    template_id = template_id or (query.get("template_id") or "")
    if not text:
        return _error(400, "缺少合同内容：请上传文件或粘贴合同文本")

    status, resp_headers, resp_body = run_review(text, filename, template_id, ctx)
    if status == 200:
        try:
            payload = json.loads(resp_body.decode("utf-8"))
            payload["warnings"] = list(payload.get("warnings") or []) + warnings
            resp_body = _json_bytes(payload)
        except Exception:
            pass
    return status, resp_headers, resp_body


def _normalize_keywords(value: Any) -> List[str]:
    """接受 list / 逗号分隔字符串 / 中文顿号分隔字符串 → 去空去重的字符串列表。"""
    if value is None:
        return []
    if isinstance(value, str):
        raw = re.split(r"[,，、;；\s]+", value)
    elif isinstance(value, (list, tuple)):
        raw = []
        for item in value:
            raw.extend(re.split(r"[,，、;；]+", str(item)))
    else:
        raw = [str(value)]
    out: List[str] = []
    for item in raw:
        text = item.strip()
        if text and text not in out:
            out.append(text)
    return out


def _add_feedback(
    ctx: WebContext,
    review_id: str,
    risk_key: str,
    risk_type: str,
    level: str,
    verdict: str,
    note: str,
    error_type: str,
    keywords: List[str],
) -> Tuple[bool, Any, str, int]:
    """写入反馈。适配 Store.add_feedback 的新旧签名，ValueError → 400。"""
    store = ctx.store
    created_at = _now()
    try:
        feedback_id = store.add_feedback(
            review_id, risk_key, risk_type, level, verdict, note, created_at,
            error_type=error_type, suggested_keywords=keywords,
        )
        return True, feedback_id, "", 200
    except TypeError:
        pass  # Store 尚未支持 error_type/suggested_keywords（契约增量未落地）→ 回退旧签名
    except ValueError as exc:
        return False, None, str(exc), 400
    except Exception as exc:
        return False, None, f"{type(exc).__name__}: {exc}", 500
    try:
        feedback_id = store.add_feedback(
            review_id, risk_key, risk_type, level, verdict, note, created_at
        )
        return True, feedback_id, "Store.add_feedback 尚未支持 error_type/suggested_keywords，本次仅写入基础字段", 200
    except ValueError as exc:
        return False, None, str(exc), 400
    except Exception as exc:
        return False, None, f"{type(exc).__name__}: {exc}", 500


def _handle_feedback_post(review_id: str, body: Any) -> Tuple[int, dict, bytes]:
    data = _json_body(body)
    ctx = get_context()
    record = load_review(review_id, ctx)
    if record is None:
        return _error(404, f"审核记录不存在：{review_id}")

    risk_key = str(data.get("risk_key") or "").strip()
    risk_type = str(data.get("risk_type") or "").strip()
    level = str(data.get("level") or "").strip()
    note = str(data.get("note") or "").strip()
    error_type = str(data.get("error_type") or "").strip()
    keywords = _normalize_keywords(data.get("suggested_keywords"))
    verdict_raw = str(data.get("verdict") or "").strip().lower()
    verdict = {"correct": "correct", "wrong": "wrong", "正确": "correct", "错误": "wrong"}.get(verdict_raw, "")
    if not verdict:
        return _error(400, "verdict 必须为 correct|wrong（或 正确|错误）")
    if not risk_key:
        if not risk_type:
            return _error(400, "缺少 risk_key 或 risk_type")
        risk_key = f"{data.get('clause_id') or '?'}|{risk_type}"
    if error_type and error_type not in ERROR_TYPES:
        return _error(
            400,
            f"error_type 必须为 {'/'.join(ERROR_TYPES)} 之一",
            received=error_type,
        )
    if verdict == "wrong" and not error_type:
        return _error(
            400,
            "标注为「错误」时必须选择错误类型（漏报/误报/等级错误/建议不合适），"
            "反馈学习 Agent 依赖该字段分类生成规则更新建议",
            allowed=list(ERROR_TYPES),
        )
    if verdict == "correct" and error_type:
        return _error(400, "verdict='correct' 时不应提供 error_type")
    if verdict == "wrong" and not note and not risk_key:
        return _error(400, "标注为错误时需提供 note 或 risk_key 说明")

    ok, feedback_id, err, status = _add_feedback(
        ctx, review_id, risk_key, risk_type, level, verdict, note, error_type, keywords
    )
    if not ok:
        if status >= 500:
            return _error(status, "反馈写入失败", detail=err)
        extra: Dict[str, Any] = {"allowed": list(ERROR_TYPES)}
        return _error(status, err or "反馈标注非法", **extra)

    entry = {
        "id": feedback_id,
        "review_id": review_id,
        "risk_key": risk_key,
        "risk_type": risk_type,
        "level": level,
        "verdict": verdict,
        "note": note,
        "error_type": error_type,
        "suggested_keywords": keywords,
        "created_at": _now(),
    }
    payload_feedback = record.get("feedback")
    if not isinstance(payload_feedback, list):
        payload_feedback = []
    payload_feedback.append(entry)
    record["feedback"] = payload_feedback
    _persist_payload(record, ctx)
    items = _feedback_items(review_id, ctx, record)
    response = {
        "ok": True,
        "feedback_id": feedback_id,
        "review_id": review_id,
        "verdict": verdict,
        "error_type": error_type,
        "suggested_keywords": keywords,
        "risk_key": risk_key,
        "total": len(items),
        "feedback": items,
    }
    if err:
        response["warning"] = err
    return _json_response(200, response)


def _persist_payload(record: dict, ctx: WebContext) -> None:
    """把更新后的 payload 回写（真实 Store 无 update 接口时忽略失败）。"""
    review_id = record.get("review_id")
    if not review_id:
        return
    row = None
    try:
        row = ctx.store.get_review(review_id)
    except Exception:
        row = None
    if not isinstance(row, dict):
        return
    saver = getattr(ctx.store, "update_payload", None)
    if callable(saver):
        _safe_call(saver, review_id, record)
        return
    # 通用兜底：用 save_review 覆盖（真实 Store 若为 INSERT OR REPLACE 即生效）
    try:
        ctx.store.save_review(
            review_id,
            record.get("filename") or "",
            record.get("contract_type"),
            record.get("mode") or "",
            record.get("prompt_versions") or {},
            record.get("risk_summary") or {},
            record.get("report_md") or "",
            record.get("report_html") or "",
            record,
            record.get("state") or "",
            record.get("created_at") or _now(),
        )
    except Exception:
        pass


def _handle_revise(body: Any) -> Tuple[int, dict, bytes]:
    data = _json_body(body)
    review_id = str(data.get("review_id") or "").strip()
    request_text = str(data.get("request") or "").strip()
    if not review_id or not request_text:
        return _error(400, "需要 review_id 与 request")
    ctx = get_context()
    record = load_review(review_id, ctx)
    if record is None:
        return _error(404, f"审核记录不存在：{review_id}")

    clauses = []
    envelopes = record.get("envelopes") if isinstance(record.get("envelopes"), dict) else {}
    if C is not None:
        clauses = ((envelopes.get(C.AGENT_PARSER) or {}).get("output") or {}).get("clauses") or []
    if not clauses:
        return _error(409, "该审核记录缺少条款切分结果，无法生成修改建议")

    history = record.get("revise_history") if isinstance(record.get("revise_history"), list) else []
    version = len(history) + 1
    try:
        from contract_review.agents import build_agent

        client = _build_client(ctx)
        agent = build_agent(C.AGENT_REVISER, client, ctx.config())
        envelope = agent.run({"clauses": clauses, "version": version, "user_request": request_text})
    except Exception as exc:
        return _error(
            503,
            "多轮修改建议 Agent 当前不可用",
            detail=f"{type(exc).__name__}: {exc}",
            hint="需 contract_review.offline_engine（离线）或配置 API Key（LLM）。",
        )

    output = envelope.get("output") if isinstance(envelope, dict) else {}
    entry = {
        "version": version,
        "request": request_text,
        "created_at": _now(),
        "status": (envelope or {}).get("status"),
        "output": output if isinstance(output, dict) else {},
        "errors": (envelope or {}).get("errors") or [],
    }
    history.append(entry)
    record["revise_history"] = history
    _persist_payload(record, ctx)
    return _json_response(
        200,
        {
            "review_id": review_id,
            "version": version,
            "status": entry["status"],
            "reviser": entry["output"],
            "history": history,
        },
    )


def _build_client(ctx: WebContext) -> Any:
    from contract_review.llm import build_client

    return build_client(ctx.config())


def _handle_templates_get(ctx: WebContext) -> Tuple[int, dict, bytes]:
    templates: List[dict] = []
    if STANDARD_CLAUSES_PATH.exists():
        try:
            raw = json.loads(STANDARD_CLAUSES_PATH.read_text(encoding="utf-8"))
            items = raw.get("standard_clauses") if isinstance(raw, dict) else raw
            count = len([i for i in items if isinstance(i, dict)]) if isinstance(items, list) else 0
            if count:
                templates.append(
                    {
                        "template_id": "default",
                        "name": "内置标准条款（data/standard_clauses.json）",
                        "clause_count": count,
                        "source": "builtin",
                        "created_at": "",
                    }
                )
        except Exception:
            pass
    ok, rows, err = _safe_call(ctx.store.list_templates)
    if ok and isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict):
                continue
            item = dict(row)
            item.setdefault("template_id", item.get("id") or "")
            item.setdefault("name", item.get("template_id") or "")
            item["source"] = "store"
            templates.append(item)
    return _json_response(200, {"templates": templates, "store": ctx.store_kind, "error": err or None})


def _handle_templates_post(headers: Any, body: Any) -> Tuple[int, dict, bytes]:
    ctx = get_context()
    raw = _body_bytes(body)
    content_type = _header(headers, "Content-Type")
    payload: dict = {}
    upload_name = ""
    if "multipart/form-data" in content_type.lower():
        fields, files = parse_multipart(content_type, raw)
        payload.update({k: v for k, v in fields.items() if k != "clauses"})
        if "clauses" in fields:
            try:
                payload["clauses"] = json.loads(fields["clauses"])
            except Exception:
                return _error(400, "字段 clauses 不是合法 JSON")
        if files and "clauses" not in payload:
            upload = files[0]
            upload_name = Path(upload["filename"] or "").stem
            try:
                parsed = json.loads(upload["content"].decode("utf-8-sig"))
            except Exception as exc:
                return _error(400, "模板文件不是合法 JSON", detail=f"{type(exc).__name__}: {exc}")
            if isinstance(parsed, dict):
                payload.update(parsed)
            elif isinstance(parsed, list):
                payload["clauses"] = parsed
    else:
        payload = _json_body(raw)

    template_id = str(payload.get("template_id") or payload.get("id") or upload_name or "").strip()
    name = str(payload.get("name") or upload_name or template_id).strip()
    clauses = payload.get("clauses")
    if not clauses and isinstance(payload.get("standard_clauses"), list):
        clauses = payload["standard_clauses"]
    if not template_id:
        return _error(400, "缺少 template_id（可在 JSON 中提供，或作为文件名/表单字段传入）")
    if not isinstance(clauses, list) or not clauses:
        return _error(400, "clauses 必须是非空数组")
    if not all(isinstance(c, dict) for c in clauses):
        return _error(400, "clauses 的每一项都必须是对象")

    ok, _, err = _safe_call(ctx.store.save_template, template_id, name, clauses)
    if not ok:
        return _error(500, "模板保存失败", detail=err)
    return _json_response(
        200, {"ok": True, "template_id": template_id, "name": name, "clause_count": len(clauses)}
    )


def _read_export_file(path: str) -> dict:
    """读回导出文件（JSON 对象）；失败返回 {}。"""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _handle_feedback_export() -> Tuple[int, dict, bytes]:
    """导出反馈并**以导出文件为准**回报条数（D-5：Store 已按 (review_id, risk_key) 去重）。

    历史缺陷：``count`` 曾取自 ``list_feedback()`` 的原始行数（追加语义，含被去重的旧标注），
    于是"文件里 1 条、HTTP 说 2 条"，用户与前端看到的与文件不一致。
    """
    ctx = get_context()
    target = FEEDBACK_DIR / "feedback_export.json"
    ok, path, err = _safe_call(ctx.store.export_feedback_json, str(target))
    if not ok:
        return _error(500, "反馈导出失败", detail=err)

    exported = _read_export_file(path or str(target))
    items = exported.get("items") if isinstance(exported.get("items"), list) else []
    manifest = exported.get("manifest") if isinstance(exported.get("manifest"), dict) else {}
    count = manifest.get("total_exported")
    if not isinstance(count, int):
        count = len(items)
    total_raw = manifest.get("total_raw")
    if not isinstance(total_raw, int):
        total_raw = count
    deduplicated = manifest.get("deduplicated")
    if not isinstance(deduplicated, int):
        deduplicated = max(0, total_raw - count)

    return _json_response(
        200,
        {
            "ok": True,
            "path": path,
            "count": count,
            "total_raw": total_raw,
            "deduplicated": deduplicated,
            "manifest": manifest,
            "format": "契约 §5.4（{items:[{risk_type,verdict,error_type,sample,clause_id,note,suggested_keywords}]}）",
            "hint": "该文件即 FeedbackAgent 的 user_feedback 输入；可 POST /api/feedback/learn 触发学习。",
        },
    )


def _handle_feedback_learn() -> Tuple[int, dict, bytes]:
    ctx = get_context()
    target = FEEDBACK_DIR / "feedback_export.json"
    if not target.exists():
        return _error(404, "尚无反馈导出文件，请先 POST /api/feedback/export")
    try:
        items = json.loads(target.read_text(encoding="utf-8"))
    except Exception as exc:
        return _error(500, "反馈文件读取失败", detail=f"{type(exc).__name__}: {exc}")
    feedback_items = items.get("items") if isinstance(items, dict) else items
    if not feedback_items:
        return _error(400, "反馈为空，无法学习")
    try:
        from contract_review.agents import build_agent

        client = _build_client(ctx)
        agent = build_agent(C.AGENT_FEEDBACK, client, ctx.config())
        envelope = agent.run({"user_feedback": feedback_items})
    except Exception as exc:
        return _error(
            503,
            "反馈学习 Agent 当前不可用",
            detail=f"{type(exc).__name__}: {exc}",
            hint="需 contract_review.offline_engine（离线）或配置 API Key（LLM）。",
        )
    return _json_response(
        200,
        {
            "ok": True,
            "consumed": len(feedback_items),
            "source_file": str(target),
            "status": (envelope or {}).get("status"),
            "feedback": (envelope or {}).get("output") or {},
        },
    )


def _handle_metrics() -> Tuple[int, dict, bytes]:
    if not METRICS_PATH.exists():
        return _error(
            404,
            "尚未生成评测指标",
            hint="先运行 python -m contract_review.cli evaluate（或 tools 下的评测脚本）生成 out/eval/metrics.json",
            expected_path=str(METRICS_PATH),
        )
    try:
        data = json.loads(METRICS_PATH.read_text(encoding="utf-8"))
    except Exception as exc:
        return _error(500, "指标文件解析失败", detail=f"{type(exc).__name__}: {exc}")
    return _json_response(200, data)


def _dispatch(method: str, path: str, query: Dict[str, str], headers: Any, body: Any) -> Tuple[int, dict, bytes]:
    ctx = get_context()

    if path in ("/", "/index.html", "/static/index.html"):
        return _static_response("index.html")
    if path.startswith("/static/"):
        return _static_response(path)
    if path == "/favicon.ico":
        return _static_response("favicon.svg")

    if path == "/api/health":
        try:
            effective = _CONTEXT.effective_mode()
            model = _CONTEXT.config().model
        except Exception:
            effective, model = ("offline" if _CONTEXT.offline else "llm"), ""
        mode = "离线规则引擎模式" if effective == "offline" else f"LLM 模式（{model}）"
        return _json_response(200, {"status": "ok", "mode": mode, "version": VERSION})
    if path == "/api/capabilities":
        return _json_response(200, capabilities())
    if path == "/api/settings":
        if method == "GET":
            return _handle_settings_get()
        if method == "PUT":
            return _handle_settings_put(headers, body)
        return _error(405, "请使用 GET/PUT /api/settings")
    if path == "/api/settings/reset":
        if method == "POST":
            return _handle_settings_reset()
        return _error(405, "请使用 POST /api/settings/reset")
    if path == "/api/settings/test-llm":
        if method == "POST":
            return _handle_settings_test_llm()
        return _error(405, "请使用 POST /api/settings/test-llm")
    if path == "/api/metrics":
        return _handle_metrics()
    if path == "/api/reviews":
        limit = int(query.get("limit") or 50) if str(query.get("limit") or "50").isdigit() else 50
        return _json_response(200, {"reviews": _list_rows(limit, ctx), "store": ctx.store_kind})
    if path == "/api/review":
        if method == "POST":
            return _handle_review_post(query, headers, body)
        return _error(405, "请使用 POST /api/review 提交审核")
    if path == "/api/revise":
        if method == "POST":
            return _handle_revise(body)
        return _error(405, "请使用 POST /api/revise")
    if path == "/api/templates":
        if method == "GET":
            return _handle_templates_get(ctx)
        if method == "POST":
            return _handle_templates_post(headers, body)
        return _error(405, "请使用 GET/POST /api/templates")
    if path == "/api/feedback/export":
        if method == "POST":
            return _handle_feedback_export()
        return _error(405, "请使用 POST /api/feedback/export")
    if path == "/api/feedback/learn":
        if method == "POST":
            return _handle_feedback_learn()
        return _error(405, "请使用 POST /api/feedback/learn")

    match = re.match(r"^/api/review/([^/]+)$", path)
    if match:
        review_id = unquote(match.group(1))
        record = load_review(review_id, ctx)
        if record is None:
            return _error(404, f"审核记录不存在：{review_id}")
        record["feedback"] = _feedback_items(review_id, ctx, record)
        record.setdefault("report_url", f"/api/review/{review_id}/report?format=html")
        record.setdefault("report_url_md", f"/api/review/{review_id}/report?format=md")
        return _json_response(200, record)

    match = re.match(r"^/api/review/([^/]+)/report$", path)
    if match:
        review_id = unquote(match.group(1))
        record = load_review(review_id, ctx)
        if record is None:
            return _error(404, f"审核记录不存在：{review_id}")
        fmt = (query.get("format") or "html").lower()
        if fmt in ("md", "markdown"):
            body_md = record.get("report_md") or ""
            if not body_md.strip():
                return _error(404, "该记录没有 Markdown 报告正文")
            filename = f"report_{review_id}.md"
            return 200, {
                "Content-Type": "text/markdown; charset=utf-8",
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-store",
            }, body_md.encode("utf-8")
        html = record.get("report_html") or ""
        if not html.strip():
            html = ensure_html_document(
                None, record.get("report_md") or "", f"合同审核报告 - {review_id}", review_id
            )
        else:
            # 存量报告就地修复：报告 HTML 是**审核时存库**的，早期版本生成的 HTML 里
            # SVG 被包了 <p>（浏览器会跳出 SVG 上下文 → 图表"标签竖排、柱子消失"）。
            # 引擎修好不会自动改写历史记录，因此必须在返回前修复，否则用户打开旧记录依旧异常。
            html = repair_svg_paragraphs(html)
        return 200, {
            "Content-Type": "text/html; charset=utf-8",
            "Cache-Control": "no-store",
        }, html.encode("utf-8")

    match = re.match(r"^/api/review/([^/]+)/feedback$", path)
    if match:
        review_id = unquote(match.group(1))
        if load_review(review_id, ctx) is None:
            return _error(404, f"审核记录不存在：{review_id}")
        if method == "POST":
            return _handle_feedback_post(review_id, body)
        if method == "GET":
            items = _feedback_items(review_id, ctx)
            return _json_response(200, {"review_id": review_id, "items": items, "total": len(items)})
        return _error(405, "请使用 GET/POST /api/review/{id}/feedback")

    match = re.match(r"^/api/templates/([^/]+)$", path)
    if match:
        template_id = unquote(match.group(1))
        ok, row, err = _safe_call(ctx.store.get_template, template_id)
        if ok and isinstance(row, dict):
            return _json_response(200, row)
        if template_id == "default" and STANDARD_CLAUSES_PATH.exists():
            try:
                raw = json.loads(STANDARD_CLAUSES_PATH.read_text(encoding="utf-8"))
                items = raw.get("standard_clauses") if isinstance(raw, dict) else raw
                return _json_response(
                    200, {"template_id": "default", "name": "内置标准条款", "clauses": items or []}
                )
            except Exception as exc:
                return _error(500, "内置模板解析失败", detail=f"{type(exc).__name__}: {exc}")
        return _error(404, f"模板不存在：{template_id}", detail=err or None)

    if path.startswith("/api/"):
        return _error(404, f"未知接口：{method} {path}")
    return _static_response(path.lstrip("/"))


def handle(
    method: str,
    path: str,
    query: Any = None,
    headers: Any = None,
    body_bytes: Any = None,
) -> Tuple[int, dict, bytes]:
    """框架无关的请求处理入口（契约 §10.6）。

    :param method: HTTP 方法，大小写不敏感
    :param path: 请求路径；若带 ``?`` 会自动拆分查询串
    :param query: ``dict[str,str]`` / ``dict[str,list]`` / ``"a=1&b=2"`` / ``None``
    :param headers: ``dict`` 或 ``[(k, v)]``，大小写不敏感
    :param body_bytes: ``bytes`` 或 ``str``
    :returns: ``(status, headers, body_bytes)``
    """
    try:
        method = str(method or "GET").upper()
        raw_path = str(path or "/")
        if "?" in raw_path:
            raw_path, _, inline_query = raw_path.partition("?")
            if not query:
                query = inline_query
        parsed = urlsplit(raw_path)
        normalized_path = parsed.path or "/"
        if len(normalized_path) > 1 and normalized_path.endswith("/"):
            normalized_path = normalized_path.rstrip("/")
        normalized_query = _normalize_query(query)

        if method == "OPTIONS":
            return 204, {"Allow": "GET,POST,OPTIONS", "Content-Length": "0"}, b""

        status, resp_headers, resp_body = _dispatch(
            method, normalized_path, normalized_query, headers, body_bytes
        )
    except Exception as exc:  # 最外层兜底：HTTP 层永不抛异常
        status, resp_headers, resp_body = _error(
            500, "服务器内部错误", detail=f"{type(exc).__name__}: {exc}"
        )
    resp_headers = dict(resp_headers or {})
    resp_headers.setdefault("Content-Length", str(len(resp_body)))
    return status, resp_headers, resp_body


__all__ = [
    "VERSION",
    "handle",
    "configure",
    "reset",
    "get_context",
    "capabilities",
    "MemoryStore",
    "parse_multipart",
    "element_rows",
    "markdown_to_html",
    "ensure_html_document",
    "run_review",
]
