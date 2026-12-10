"""审核结果存储（契约 §10.3 冻结接口）。

默认后端 SQLite（标准库 ``sqlite3``），表：``reviews`` / ``feedbacks`` / ``templates``。

线程安全（契约 §10.3 要求，Web 端多线程访问）：
- 连接使用 ``check_same_thread=False``；
- 文件库**每次操作独立连接**（``with self._connect()``），并开启 ``WAL`` + ``busy_timeout``；
- 写操作与 ``:memory:`` 库由 ``threading.RLock`` 串行化；
- ``:memory:`` 无法跨连接共享，改为持有单条常驻连接（同样加锁）。

JSON 列：``reviews.prompt_versions`` / ``risk_summary`` / ``payload`` 与 ``templates.clauses``
以 ``ensure_ascii=False`` 的 JSON 文本落库，读回时自动反序列化；若库中被写入非法 JSON，
读回时**原样返回字符串**而不抛异常（不丢数据）。

``add_feedback`` 的入参约束（契约 §10.3，含裁决 D-4 扩展）：
- ``verdict`` ∈ {``correct``, ``wrong``}；为兼容契约 §5.4 的中文取值，同时接受 ``正确``/``错误``；
- ``verdict="wrong"`` 时 ``note`` 与 ``risk_key`` 不能同时为空，否则 ``ValueError``（裁决 D-5 确认）；
- ``error_type`` ∈ {``""``, ``漏报``, ``误报``, ``等级错误``, ``建议不合适``}，非法值 ``ValueError``；
- ``suggested_keywords`` 为 ``list[str]``（存 JSON），``None`` 视为 ``[]``；
- 导出时这两个显式字段优先，为空则回退解析 ``risk_key``（约定形如
  ``"漏报|第9条|kw=乙方所在地仲裁,仲裁委员会"``，即 ``错误类型|条款号|kw=建议关键词``）、
  再回退 ``note`` 关键词扫描与 ``clause_id`` 正则提取，**D-4 之前的旧库数据因此不失效**。

设置面板持久化（契约 §11.3，v1.2 追加）：
- 表 ``settings(key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL)``，
  ``value`` 存 JSON 文本，``True``/``3``/``0.2``/``"v1.1"``/``{...}`` 存取类型保真（``None`` -> ``null``）；
- 接口：``save_setting`` / ``list_settings`` / ``delete_setting`` / ``clear_settings``（冻结签名）；
- 旧库自动补表（``CREATE TABLE IF NOT EXISTS`` 随 ``_init_schema`` 执行，幂等、并发容忍）；
- ``list_settings`` 遇坏 JSON 跳过并留痕（``self.settings_load_errors`` + ``WARNING`` 日志），不整体失败；
- ``webapp.api.MemoryStore`` 需提供**同签名同语义**实现（web-dev 作用域，见契约 §11.3）。

AC-51 迁移说明见 :data:`MIGRATION_NOTES`，配套可执行 DDL 见 :func:`mysql_schema_sql` /
:func:`postgres_schema_sql`；SQLite 建表 DDL 见 :func:`schema_sql`。
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterator

_LOGGER = logging.getLogger(__name__)

__all__ = [
    "Store",
    "schema_sql",
    "mysql_schema_sql",
    "postgres_schema_sql",
    "migration_notes",
    "MIGRATION_NOTES",
    "DEFAULT_DB_PATH",
    "VERDICT_TO_CN",
    "ERROR_TYPES",
]

DEFAULT_DB_PATH = "out/app.db"

# verdict 规范值 -> 契约 §5.4 中文取值
VERDICT_TO_CN = {"correct": "正确", "wrong": "错误"}
_VERDICT_ALIASES = {"correct": "correct", "wrong": "wrong", "正确": "correct", "错误": "wrong"}

# §5.4 允许的四类 error_type
ERROR_TYPES = ["漏报", "误报", "等级错误", "建议不合适"]

# --- DDL ---------------------------------------------------------------------
_SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS reviews (
    review_id       TEXT PRIMARY KEY,
    filename        TEXT NOT NULL,
    contract_type   TEXT NOT NULL,
    mode            TEXT NOT NULL,
    prompt_versions TEXT NOT NULL DEFAULT '{}',
    risk_summary    TEXT NOT NULL DEFAULT '{}',
    report_md       TEXT NOT NULL DEFAULT '',
    report_html     TEXT NOT NULL DEFAULT '',
    payload         TEXT NOT NULL DEFAULT '{}',
    state           TEXT NOT NULL,
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS feedbacks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    review_id   TEXT NOT NULL,
    risk_key    TEXT NOT NULL DEFAULT '',
    risk_type   TEXT NOT NULL DEFAULT '',
    level       TEXT NOT NULL DEFAULT '',
    verdict     TEXT NOT NULL,
    note        TEXT NOT NULL DEFAULT '',
    error_type  TEXT NOT NULL DEFAULT '',
    suggested_keywords TEXT NOT NULL DEFAULT '[]',
    created_at  TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS templates (
    template_id TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    clauses     TEXT NOT NULL DEFAULT '[]',
    created_at  TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_reviews_created_at  ON reviews (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_feedbacks_review_id ON feedbacks (review_id);
CREATE INDEX IF NOT EXISTS idx_feedbacks_created   ON feedbacks (created_at DESC);
""".strip()

_MYSQL_DDL = """
CREATE TABLE IF NOT EXISTS reviews (
    review_id       VARCHAR(64)  NOT NULL,
    filename        VARCHAR(255) NOT NULL,
    contract_type   VARCHAR(64)  NOT NULL,
    mode            VARCHAR(32)  NOT NULL,
    prompt_versions JSON         NOT NULL,
    risk_summary    JSON         NOT NULL,
    report_md       LONGTEXT     NOT NULL,
    report_html     LONGTEXT     NOT NULL,
    payload         JSON         NOT NULL,
    state           VARCHAR(32)  NOT NULL,
    created_at      DATETIME     NOT NULL,
    PRIMARY KEY (review_id),
    KEY idx_reviews_created_at (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS feedbacks (
    id          BIGINT       NOT NULL AUTO_INCREMENT,
    review_id   VARCHAR(64)  NOT NULL,
    risk_key    VARCHAR(255) NOT NULL DEFAULT '',
    risk_type   VARCHAR(64)  NOT NULL DEFAULT '',
    level       VARCHAR(16)  NOT NULL DEFAULT '',
    verdict     VARCHAR(16)  NOT NULL,
    note        TEXT         NOT NULL,
    error_type  VARCHAR(16)  NOT NULL DEFAULT '',
    suggested_keywords JSON   NOT NULL,
    created_at  DATETIME     NOT NULL,
    PRIMARY KEY (id),
    KEY idx_feedbacks_review_id (review_id),
    KEY idx_feedbacks_created (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS templates (
    template_id VARCHAR(64)  NOT NULL,
    name        VARCHAR(255) NOT NULL,
    clauses     JSON         NOT NULL,
    created_at  DATETIME     NOT NULL,
    PRIMARY KEY (template_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS settings (
    `key`      VARCHAR(64) NOT NULL,
    value      JSON        NOT NULL,
    updated_at DATETIME    NOT NULL,
    PRIMARY KEY (`key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
""".strip()

_POSTGRES_DDL = """
CREATE TABLE IF NOT EXISTS reviews (
    review_id       VARCHAR(64)  PRIMARY KEY,
    filename        VARCHAR(255) NOT NULL,
    contract_type   VARCHAR(64)  NOT NULL,
    mode            VARCHAR(32)  NOT NULL,
    prompt_versions JSONB        NOT NULL,
    risk_summary    JSONB        NOT NULL,
    report_md       TEXT         NOT NULL DEFAULT '',
    report_html     TEXT         NOT NULL DEFAULT '',
    payload         JSONB        NOT NULL,
    state           VARCHAR(32)  NOT NULL,
    created_at      TIMESTAMP    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_reviews_created_at ON reviews (created_at DESC);

CREATE TABLE IF NOT EXISTS feedbacks (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    review_id   VARCHAR(64)  NOT NULL,
    risk_key    VARCHAR(255) NOT NULL DEFAULT '',
    risk_type   VARCHAR(64)  NOT NULL DEFAULT '',
    level       VARCHAR(16)  NOT NULL DEFAULT '',
    verdict     VARCHAR(16)  NOT NULL,
    note        TEXT         NOT NULL DEFAULT '',
    error_type  VARCHAR(16)  NOT NULL DEFAULT '',
    suggested_keywords JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at  TIMESTAMP    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_feedbacks_review_id ON feedbacks (review_id);
CREATE INDEX IF NOT EXISTS idx_feedbacks_created ON feedbacks (created_at DESC);

CREATE TABLE IF NOT EXISTS templates (
    template_id VARCHAR(64)  PRIMARY KEY,
    name        VARCHAR(255) NOT NULL,
    clauses     JSONB        NOT NULL,
    created_at  TIMESTAMP    NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    "key"      VARCHAR(64) NOT NULL,
    value      JSONB       NOT NULL,
    updated_at TIMESTAMP   NOT NULL,
    PRIMARY KEY ("key")
);
""".strip()

MIGRATION_NOTES = """\
AC-51 SQLite -> MySQL / PostgreSQL 迁移说明
===========================================

1. 建表 DDL
   - MySQL      : `mysql_schema_sql()`（InnoDB / utf8mb4，保证中文与 emoji 可存）
   - PostgreSQL : `postgres_schema_sql()`（JSONB / TIMESTAMP）
   - 差异点：SQLite 无 VARCHAR 长度限制与原生 JSON 类型，DDL 中的 TEXT 在
     MySQL 侧按列宽升级为 VARCHAR(255)/LONGTEXT，在 PostgreSQL 侧升级为 VARCHAR(n)/TEXT/JSONB。
   - `feedbacks.error_type`（VARCHAR(16)）与 `feedbacks.suggested_keywords`
     （MySQL JSON / PostgreSQL JSONB，默认 `'[]'::jsonb`）为裁决 D-4 新增列；
     MySQL 8.0.13 以下 JSON 列不支持 DEFAULT，建表后由应用层始终显式写入 `'[]'`。

2. 主键与自增
   - `feedbacks.id`：SQLite `INTEGER PRIMARY KEY AUTOINCREMENT` ->
     MySQL `BIGINT AUTO_INCREMENT` -> PostgreSQL `BIGINT GENERATED ALWAYS AS IDENTITY`。
   - `reviews.review_id` / `templates.template_id`：TEXT 主键 -> VARCHAR(64) 主键。

3. 占位符与参数风格（改连接层即可，SQL 语句本身不变）
   - SQLite      : `?`
   - MySQL       : `%s`（mysql-connector / PyMySQL）
   - PostgreSQL  : `%s`（psycopg）或 `%(name)s`（psycopg2 具名参数）

4. UPSERT 语法（本模块 `save_review` / `save_template` 用 SQLite 的
   `ON CONFLICT(...) DO UPDATE SET ...`）
   - MySQL      : `... ON DUPLICATE KEY UPDATE col = VALUES(col)`
   - PostgreSQL : 语法与 SQLite 一致（`ON CONFLICT (...) DO UPDATE SET ... EXCLUDED.col`）

5. 时间列
   - 本模块以 ISO 8601 字符串（`YYYY-MM-DDTHH:MM:SS`）写入 `created_at`，
     迁到 MySQL/PostgreSQL 的 DATETIME/TIMESTAMP 列时用 `str_to_date` /
     `to_timestamp(created_at, 'YYYY-MM-DD"T"HH24:MI:SS')` 转换，或改由应用层写入 `datetime` 对象。

6. JSON 列
   - SQLite 以 TEXT 存 JSON；MySQL 用 JSON、PostgreSQL 用 JSONB 后可用原生路径查询，
     例如 `payload -> '$.risk_summary'`（MySQL）/ `payload -> 'risk_summary'`（PostgreSQL）。

7. 并发与事务
   - SQLite 依赖 WAL + `busy_timeout`；MySQL/PostgreSQL 改用连接池
     （`PooledDB` / `psycopg_pool`）并把 `Store._connect` 换成池的取还连接，其余方法逻辑不变。

8. 迁移步骤
   a) 用 `mysql_schema_sql()` / `postgres_schema_sql()` 在目标库建表；
   b) 逐行读 `reviews` / `feedbacks` / `templates`（本模块 `get_review` / `list_feedback`
      / `list_templates` 可直接复用），把 JSON 文本列解析成对象后按目标占位符批量插入；
   c) 校验行数与主键唯一性，再切换 `Store` 的连接实现。

9. 旧库补列（D-4 新增列）
   - SQLite：`Store.__init__` 会自动执行 `_migrate_schema`，对已存在的 `feedbacks`
     表补 `error_type` / `suggested_keywords` 两列（幂等，不丢数据）；
   - MySQL / PostgreSQL：等价语句为
     `ALTER TABLE feedbacks ADD COLUMN error_type VARCHAR(16) NOT NULL DEFAULT '';`
     `ALTER TABLE feedbacks ADD COLUMN suggested_keywords JSON NOT NULL;`（PostgreSQL 用 JSONB，
     默认 `'[]'::jsonb`），存量行 `suggested_keywords` 需回填为 `'[]'`。

10. settings 表（契约 §11.3 设置面板持久化）
   - SQLite 建表语句已并入 `schema_sql()`：`settings(key TEXT PRIMARY KEY, value TEXT NOT NULL,
     updated_at TEXT NOT NULL)`，`value` 存 **JSON 文本**（`json.dumps(..., ensure_ascii=False)`）；
   - 旧库自动补表：`Store.__init__` 的 `executescript(_SQLITE_DDL)` 用
     `CREATE TABLE IF NOT EXISTS settings` 建表，无需单独 ALTER；
   - MySQL 等价 DDL（**`key` 是 MySQL 保留字，必须反引号**）：
     CREATE TABLE IF NOT EXISTS settings (`key` VARCHAR(64) NOT NULL, value JSON NOT NULL,
     updated_at DATETIME NOT NULL, PRIMARY KEY (`key`)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
   - PostgreSQL 等价 DDL（`key` 非保留字，仍建议加双引号避免歧义）：
     CREATE TABLE IF NOT EXISTS settings ("key" VARCHAR(64) NOT NULL, value JSONB NOT NULL,
     updated_at TIMESTAMP NOT NULL, PRIMARY KEY ("key"));
   - UPSERT：MySQL 用 `ON DUPLICATE KEY UPDATE value = VALUES(value), updated_at = VALUES(updated_at)`；
     PostgreSQL 与 SQLite 同为 `ON CONFLICT ("key") DO UPDATE SET ... EXCLUDED....`；
   - 类型保真：`true/false`、整数、浮点、字符串、对象均按 JSON 原样存取（`True` 与 `1` 不混淆）；
     迁移到 MySQL/PG 的 JSON/JSONB 列后可直接用原生路径查询，如 `value -> '$.mode'`。
"""


def schema_sql() -> str:
    """返回 SQLite 建表 DDL（契约 §10.3 要求）。"""
    return _SQLITE_DDL


def mysql_schema_sql() -> str:
    """返回 MySQL 建表 DDL（AC-51 迁移用）。"""
    return _MYSQL_DDL


def postgres_schema_sql() -> str:
    """返回 PostgreSQL 建表 DDL（AC-51 迁移用）。"""
    return _POSTGRES_DDL


def migration_notes() -> str:
    """返回 MySQL/PostgreSQL 迁移说明文本（AC-51 迁移用）。"""
    return MIGRATION_NOTES


# --- 内部工具 ----------------------------------------------------------------
def _now() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _dumps(value: Any) -> str:
    return json.dumps(value if value is not None else {}, ensure_ascii=False)


def _dumps_setting(value: Any) -> str:
    """``settings.value`` 专用序列化：``None`` -> ``"null"`` 原样保真。

    不能用 :func:`_dumps`——它把 ``None`` 变成 ``{}``，会让设置项 ``None`` 与空对象混淆。
    """
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"value 必须可 JSON 序列化，收到 {type(value).__name__}：{exc}"
        ) from exc


def _loads(raw: Any, default: Any) -> Any:
    """宽松反序列化：非法 JSON 原样返回字符串，避免读取即崩。"""
    if raw is None:
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return raw


_CLAUSE_ID_RE = re.compile(r"第\s*[一二三四五六七八九十百零〇\d]+\s*[条章节款项]")
_KW_RE = re.compile(r"(?:kw|keywords|关键词)\s*[:=：]\s*([^|]+)", re.IGNORECASE)

# error_type 允许取值：空串（未标注）+ 契约 §5.4 四类
_ERROR_TYPE_CHOICES = ("",) + tuple(ERROR_TYPES)

# D-4 之后新增的列 -> 旧库补列 DDL（CREATE TABLE IF NOT EXISTS 不会给已存在的表加列）
_LATE_COLUMNS = {
    "error_type": "ALTER TABLE feedbacks ADD COLUMN error_type TEXT NOT NULL DEFAULT ''",
    "suggested_keywords": (
        "ALTER TABLE feedbacks ADD COLUMN suggested_keywords TEXT NOT NULL DEFAULT '[]'"
    ),
}

# 建表/补列在同进程内串行化：多个线程各自 new Store() 时避免 DDL 互相撞锁
_SCHEMA_LOCK = threading.Lock()
_SCHEMA_RETRIES = 5


def _init_schema(conn: sqlite3.Connection) -> list[str]:
    """建表 + 补列；对 ``database is locked``（跨进程/多实例竞争）做有限重试。"""
    for attempt in range(_SCHEMA_RETRIES):
        try:
            conn.executescript(_SQLITE_DDL)
            return _migrate_schema(conn)
        except sqlite3.OperationalError as exc:
            message = str(exc).lower()
            if ("locked" not in message and "busy" not in message) or attempt == _SCHEMA_RETRIES - 1:
                raise
            time.sleep(0.05 * (attempt + 1))
    return []


def _migrate_schema(conn: sqlite3.Connection) -> list[str]:
    """为已存在的旧库补齐后加的列，返回实际补上的列名（幂等）。

    并发构造两个 ``Store`` 时可能同时判定“列缺失”，后到的 ``ALTER`` 会报
    ``duplicate column name``，此处按“已存在”处理，避免启动竞态。
    """
    existing = {row[1] for row in conn.execute("PRAGMA table_info(feedbacks)")}
    added: list[str] = []
    for column, ddl in _LATE_COLUMNS.items():
        if column in existing:
            continue
        try:
            conn.execute(ddl)
            added.append(column)
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc).lower():
                raise
    return added


def _derive_clause_id(risk_key: str, note: str) -> str:
    for source in (risk_key, note):
        match = _CLAUSE_ID_RE.search(source or "")
        if match:
            return match.group(0).replace(" ", "")
    return ""


def _derive_error_type(risk_key: str, note: str, verdict: str) -> str:
    for source in (risk_key, note):
        for candidate in ERROR_TYPES:
            if candidate in (source or ""):
                return candidate
    # 用户未引用系统已识别风险项（risk_key 为空）却判定为错误 -> 视为漏报
    if verdict == "wrong" and not (risk_key or "").strip():
        return "漏报"
    return ""


def _derive_keywords(risk_key: str, note: str) -> list[str]:
    for source in (risk_key, note):
        match = _KW_RE.search(source or "")
        if match:
            parts = re.split(r"[,，、;；/|]", match.group(1))
            return [part.strip() for part in parts if part.strip()]
    return []


class Store:
    """审核记录 / 用户反馈 / 企业标准条款模板的持久化存储（契约 §10.3）。"""

    def __init__(self, db_path: str = DEFAULT_DB_PATH) -> None:
        self.db_path = str(db_path)
        self._lock = threading.RLock()
        self._memory_conn: sqlite3.Connection | None = None
        self._closed = False
        self._migrated_columns: list[str] = []
        # list_settings() 跳过坏 JSON 时留痕（契约 §11.3：坏值不能让整个调用崩）
        self.settings_load_errors: list[dict] = []

        if self.db_path == ":memory:":
            self._memory_conn = sqlite3.connect(
                ":memory:", check_same_thread=False, timeout=30.0
            )
            self._memory_conn.row_factory = sqlite3.Row
        else:
            parent = Path(self.db_path).expanduser().parent
            if str(parent) not in ("", "."):
                parent.mkdir(parents=True, exist_ok=True)

        with _SCHEMA_LOCK:
            with self._connect() as conn:
                self._migrated_columns = _init_schema(conn)

    # -- 连接管理 -------------------------------------------------------------
    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """每次操作一条独立连接（``:memory:`` 例外，用常驻连接 + 锁）。"""
        if self._closed:
            raise RuntimeError("Store 已关闭（close() 之后不可再读写）")
        if self._memory_conn is not None:
            with self._lock:
                try:
                    yield self._memory_conn
                    self._memory_conn.commit()
                except Exception:
                    self._memory_conn.rollback()
                    raise
            return

        conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=30.0)
        conn.row_factory = sqlite3.Row
        try:
            # WAL 是并发优化而非正确性前提：切换失败（如别处正持有锁）就沿用回滚日志，
            # 不能因此让读写失败。
            try:
                conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.OperationalError:
                pass
            conn.execute("PRAGMA busy_timeout=30000")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def schema_sql() -> str:
        """SQLite 建表 DDL（模块级 :func:`schema_sql` 的等价入口）。"""
        return _SQLITE_DDL

    # -- reviews --------------------------------------------------------------
    def save_review(
        self,
        review_id,
        filename,
        contract_type,
        mode,
        prompt_versions: dict,
        risk_summary: dict,
        report_md: str,
        report_html: str,
        payload: dict,
        state: str,
        created_at: str,
    ) -> None:
        """新增或覆盖一条审核记录（同 ``review_id`` 幂等更新，不删除已有反馈）。"""
        if not created_at:
            created_at = _now()
        sql = """
            INSERT INTO reviews (review_id, filename, contract_type, mode, prompt_versions,
                                 risk_summary, report_md, report_html, payload, state, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(review_id) DO UPDATE SET
                filename        = excluded.filename,
                contract_type   = excluded.contract_type,
                mode            = excluded.mode,
                prompt_versions = excluded.prompt_versions,
                risk_summary    = excluded.risk_summary,
                report_md       = excluded.report_md,
                report_html     = excluded.report_html,
                payload         = excluded.payload,
                state           = excluded.state,
                created_at      = excluded.created_at
        """
        params = (
            str(review_id),
            str(filename),
            str(contract_type),
            str(mode),
            _dumps(prompt_versions),
            _dumps(risk_summary),
            report_md or "",
            report_html or "",
            _dumps(payload),
            str(state),
            str(created_at),
        )
        with self._lock, self._connect() as conn:
            conn.execute(sql, params)

    def get_review(self, review_id: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM reviews WHERE review_id = ?", (str(review_id),)
            ).fetchone()
        return _row_to_review(row) if row is not None else None

    def list_reviews(self, limit: int = 50) -> list[dict]:
        """按 ``created_at`` 倒序列出审核记录摘要。

        摘要 = 全部列，但省略大文本列 ``report_md`` / ``report_html``（列表页不需要正文，
        需要正文时调用 :meth:`get_review`）。
        """
        limit = int(limit)
        if limit <= 0:
            return []
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT review_id, filename, contract_type, mode, prompt_versions, risk_summary,"
                " payload, state, created_at FROM reviews ORDER BY created_at DESC, rowid DESC"
                " LIMIT ?",
                (limit,),
            ).fetchall()
        return [_row_to_review(row) for row in rows]

    # -- feedbacks ------------------------------------------------------------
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
        suggested_keywords: list[str] | None = None,
    ) -> int:
        """追加一条用户反馈，返回自增主键 ``id``。

        - ``error_type`` ∈ {``""``, ``漏报``, ``误报``, ``等级错误``, ``建议不合适``}，非法值抛 ``ValueError``；
        - ``suggested_keywords`` 为建议关键词列表（存 JSON），``None`` 视为 ``[]``；
        - 两者为 **D-4 新增的显式字段**，导出时优先使用；为空时回退到 ``risk_key``/``note``
          解析（向后兼容 D-4 之前的旧库数据）。
        """
        normalized = _VERDICT_ALIASES.get(str(verdict).strip().lower()) or _VERDICT_ALIASES.get(
            str(verdict).strip()
        )
        if normalized is None:
            raise ValueError(
                f"verdict 必须是 'correct'/'wrong'（或 '正确'/'错误'），收到：{verdict!r}"
            )
        risk_key = risk_key or ""
        note = note or ""
        if normalized == "wrong" and not risk_key.strip() and not note.strip():
            raise ValueError("verdict='wrong' 时必须提供 note 或 risk_key 以说明错误原因")

        error_type = (error_type or "").strip()
        if error_type not in _ERROR_TYPE_CHOICES:
            raise ValueError(
                f"error_type 必须是 '' 或 {'/'.join(ERROR_TYPES)} 之一，收到：{error_type!r}"
            )
        if suggested_keywords is None:
            suggested_keywords = []
        if not isinstance(suggested_keywords, list) or any(
            not isinstance(keyword, str) for keyword in suggested_keywords
        ):
            raise ValueError("suggested_keywords 必须是 list[str]（None 视为 []）")
        cleaned_keywords = [keyword.strip() for keyword in suggested_keywords if keyword.strip()]

        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                "INSERT INTO feedbacks (review_id, risk_key, risk_type, level, verdict, note,"
                " created_at, error_type, suggested_keywords)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    str(review_id),
                    risk_key,
                    risk_type or "",
                    level or "",
                    normalized,
                    note,
                    created_at or _now(),
                    error_type,
                    _dumps(cleaned_keywords),
                ),
            )
            return int(cursor.lastrowid or 0)

    def list_feedback(self, review_id: str | None = None) -> list[dict]:
        """列出反馈；``review_id=None`` 时返回全部（按 ``id`` 升序）。

        ``suggested_keywords`` 自动由 JSON 反序列化为 ``list``。
        """
        with self._connect() as conn:
            if review_id is None:
                rows = conn.execute(
                    "SELECT * FROM feedbacks ORDER BY id ASC"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM feedbacks WHERE review_id = ? ORDER BY id ASC",
                    (str(review_id),),
                ).fetchall()
        return [_row_to_feedback(row) for row in rows]

    def export_feedback_json(self, path: str) -> str:
        """导出契约 §5.4 格式的反馈文件（供 FeedbackAgent 消费），返回写入路径。

        输出结构：``{"items": [{"risk_type","verdict","error_type","sample","clause_id",
        "note","suggested_keywords"}]}``，item 仅含这 7 个键。

        **去重口径（本轮新增，只作用于导出层）**：
        - 按 ``(review_id, risk_key)`` 分组，**只保留最新一条**（``created_at`` 最大；
          同一秒内多条时以自增 ``id`` 最大者为准）；
        - 理由：用户改主意会在库里留下追加记录（``add_feedback`` 保持追加语义、保留审计历史），
          若把同一标注目标的新旧记录一起导出，FeedbackAgent 会同时把旧记录计入
          ``feedback_summary.correct``、又把新记录记为 ``error_patterns``，同一份标注自相矛盾；
        - ``risk_key`` 为空的行**不参与去重**（没有标注目标，合并会误删不同风险的人工标注），
          其条数在 ``manifest.kept_without_risk_key`` 中如实报告；
        - ``add_feedback`` / ``list_feedback`` 不受影响，仍返回全部记录；
        - 去重情况写入顶层 ``manifest``（``total_raw`` / ``total_exported`` / ``deduplicated`` 等），
          **不静默丢数据**；``manifest`` 仅在库中有反馈记录时出现，因此空库导出仍是
          契约 §5.4 的空形态 ``{"items": []}``。

        其余口径：
        - ``verdict`` 映射为中文（``wrong`` -> ``错误``，``correct`` -> ``正确``）；
        - ``error_type`` / ``suggested_keywords`` 优先取 ``add_feedback`` 的显式字段（D-4），
          为空时回退到 ``risk_key``/``note`` 解析（向后兼容旧库数据）；
        - ``error_type`` 仅在 ``verdict="错误"`` 时有意义，仍无法确定时为空字符串；
        - ``sample`` 由 ``reviews.filename`` 关联得到（审核记录已删除则为空字符串）；
        - 全部反馈均导出（含 ``verdict="正确"``，裁决 D-6），消费方自行过滤
          ``verdict == "错误"`` 的条目用于学习。
        """
        target = Path(path)
        if str(target.parent) not in ("", "."):
            target.parent.mkdir(parents=True, exist_ok=True)

        with self._connect() as conn:
            # created_at 升序 + id 升序：后出现的即“更新”的标注，去重时保留它
            rows = conn.execute(
                "SELECT f.*, r.filename AS sample_filename FROM feedbacks f"
                " LEFT JOIN reviews r ON r.review_id = f.review_id"
                " ORDER BY f.created_at ASC, f.id ASC"
            ).fetchall()

        total_raw = len(rows)
        survivors: dict[int, dict] = {}
        latest_position: dict[tuple[str, str], int] = {}
        for position, row in enumerate(rows):
            record = dict(row)
            risk_key = str(record.get("risk_key") or "").strip()
            if not risk_key:
                survivors[position] = record  # 无标注目标：原样保留，不参与去重
                continue
            key = (str(record.get("review_id") or ""), risk_key)
            previous = latest_position.get(key)
            if previous is not None:
                survivors.pop(previous, None)  # 丢弃同一标注目标的旧记录
            latest_position[key] = position
            survivors[position] = record
        kept = [survivors[position] for position in sorted(survivors)]

        items = []
        for record in kept:
            verdict = record.get("verdict", "")
            risk_key = record.get("risk_key") or ""
            note = record.get("note") or ""
            stored_error_type = (record.get("error_type") or "").strip()
            stored_keywords = _loads(record.get("suggested_keywords"), [])
            if not isinstance(stored_keywords, list):
                stored_keywords = []
            stored_keywords = [
                str(keyword).strip() for keyword in stored_keywords if str(keyword).strip()
            ]
            items.append(
                {
                    "risk_type": record.get("risk_type", "") or "",
                    "verdict": VERDICT_TO_CN.get(verdict, verdict),
                    # D-4：优先用显式字段；为空则回退 risk_key/note 解析（兼容旧库数据）
                    "error_type": stored_error_type or _derive_error_type(risk_key, note, verdict),
                    "sample": record.get("sample_filename") or "",
                    "clause_id": _derive_clause_id(risk_key, note),
                    "note": note,
                    "suggested_keywords": stored_keywords or _derive_keywords(risk_key, note),
                }
            )

        payload: dict = {"items": items}
        if total_raw:
            # 空库保持契约 §5.4 空形态 {"items": []}；有记录时如实报告 N -> M
            payload["manifest"] = {
                "generated_at": _now(),
                "dedupe_key": "(review_id, risk_key)",
                "total_raw": total_raw,
                "total_exported": len(items),
                "deduplicated": total_raw - len(items),
                "kept_without_risk_key": sum(
                    1 for record in kept if not str(record.get("risk_key") or "").strip()
                ),
            }

        target.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        return str(path)

    # -- templates ------------------------------------------------------------
    def save_template(self, template_id: str, name: str, clauses: list[dict]) -> None:
        """新增或覆盖一份企业标准条款模板（``clauses`` 格式同 §5.1）。"""
        if not isinstance(clauses, list) or any(not isinstance(c, dict) for c in clauses):
            raise ValueError("clauses 必须是 list[dict]（格式同契约 §5.1 standard_clauses.json）")
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO templates (template_id, name, clauses, created_at)"
                " VALUES (?, ?, ?, ?)"
                " ON CONFLICT(template_id) DO UPDATE SET"
                " name = excluded.name, clauses = excluded.clauses, created_at = excluded.created_at",
                (str(template_id), str(name), _dumps(clauses), _now()),
            )

    def get_template(self, template_id: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM templates WHERE template_id = ?", (str(template_id),)
            ).fetchone()
        if row is None:
            return None
        template = dict(row)
        template["clauses"] = _loads(template.get("clauses"), [])
        return template

    def list_templates(self) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM templates ORDER BY created_at ASC, template_id ASC"
            ).fetchall()
        templates = []
        for row in rows:
            template = dict(row)
            template["clauses"] = _loads(template.get("clauses"), [])
            templates.append(template)
        return templates

    # -- settings（契约 §11.3，冻结签名） --------------------------------------
    def save_setting(self, key: str, value: Any) -> None:
        """写入/覆盖一个设置项（UPSERT，值按 JSON 原样保真）。

        - ``None`` 存为 JSON ``null`` 并原样读回（**不走** ``_dumps``，它会把 ``None`` 变 ``{}``）；
        - ``True`` / ``1`` 分别存为 ``true`` / ``1``，读回类型不混淆；
        - 不可 JSON 序列化的 ``value`` 抛 ``ValueError``（用户输入的合法性校验属 HTTP 层，§11.1）；
        - ``key`` 必须是非空字符串，否则 ``ValueError``。
        """
        if not isinstance(key, str) or not key.strip():
            raise ValueError(f"key 必须是非空字符串，收到：{key!r}")
        payload = _dumps_setting(value)
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)"
                " ON CONFLICT(key) DO UPDATE SET"
                " value = excluded.value, updated_at = excluded.updated_at",
                (key, payload, _now()),
            )

    def list_settings(self) -> Dict[str, Any]:
        """返回 ``{key: value}``（按 key 升序，JSON 已反序列化）。

        坏值（非法 JSON）**跳过并留痕**，不影响整体返回：写入
        ``self.settings_load_errors``（``[{key, value, error}]``）并记一条 ``WARNING`` 日志。
        """
        self.settings_load_errors = []
        with self._connect() as conn:
            rows = conn.execute("SELECT key, value FROM settings ORDER BY key ASC").fetchall()
        settings: Dict[str, Any] = {}
        for row in rows:
            key = row["key"]
            raw = row["value"]
            try:
                settings[key] = json.loads(raw)
            except (TypeError, ValueError) as exc:
                self.settings_load_errors.append({"key": key, "value": raw, "error": str(exc)})
                _LOGGER.warning(
                    "settings 表中的值不是合法 JSON，已跳过：key=%r value=%r error=%s",
                    key, raw, exc,
                )
        return settings

    def delete_setting(self, key: str) -> None:
        """删除一个设置项；不存在不报错。"""
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM settings WHERE key = ?", (str(key),))

    def clear_settings(self) -> int:
        """清空全部设置项并返回删除条数（``POST /api/settings/reset`` 用）。"""
        with self._lock, self._connect() as conn:
            before = conn.execute("SELECT COUNT(*) FROM settings").fetchone()[0]
            conn.execute("DELETE FROM settings")
        return int(before)

    # -- 生命周期 -------------------------------------------------------------
    def close(self) -> None:
        """释放资源；可重复调用。

        文件库的每次操作都是独立连接，本方法只置关闭标记；``:memory:`` 库释放常驻连接。
        关闭后再调用任何读写方法会抛 ``RuntimeError``，而不是**静默**连到一条新的空
        ``:memory:`` 库（那会导致数据无声丢失）。
        """
        with self._lock:
            if self._memory_conn is not None:
                self._memory_conn.close()
                self._memory_conn = None
            self._closed = True

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


def _row_to_review(row: sqlite3.Row) -> dict:
    review = dict(row)
    for key in ("prompt_versions", "risk_summary", "payload"):
        if key in review:
            review[key] = _loads(review[key], {})
    return review


def _row_to_feedback(row: sqlite3.Row) -> dict:
    feedback = dict(row)
    if "suggested_keywords" in feedback:
        feedback["suggested_keywords"] = _loads(feedback["suggested_keywords"], [])
    return feedback
