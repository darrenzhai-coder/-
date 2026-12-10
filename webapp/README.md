# webapp · 合同智能审核系统 Web 可视化界面

对应命题 A24 硬性要求：**提供 Web 可视化界面，支持用户上传合同、查看审核结果、导出报告、反馈标注（用于模型优化）**。
接口逐字实现 `docs/接口契约.md` **§10.6**（冻结契约）。

## 1. 启动

```bash
# 零第三方依赖（默认 stdlib http.server），必须在无 fastapi 环境可跑
python -m webapp.server --port 8000
# 浏览器打开 http://127.0.0.1:8000/
```

| 参数 | 说明 |
|---|---|
| `--host` | 监听地址，默认 `127.0.0.1`（Docker 中用 `0.0.0.0`） |
| `--port` | 端口，默认 `8000` |
| `--db` | SQLite 路径，默认 `out/app.db` |
| `--offline` / `--llm` | 默认 `--offline`（离线规则引擎，无需 API Key）；`--llm` 走真实模型 |
| `--fastapi` | 用 fastapi + uvicorn 适配层（需 `pip install fastapi uvicorn`）；未安装时打印明确错误并以退出码 2 结束，不会静默降级 |
| `--quiet` | 不打印启动横幅 |

两条 HTTP 路径共享同一个 `webapp.api.handle`，行为一致。

## 2. 架构

```
webapp/
  api.py     # 与框架无关的纯函数处理器 handle(method, path, query, headers, body_bytes)
             #   -> (status, headers, body_bytes)；不启动服务器即可被 unittest 直接调用
  server.py  # 默认 stdlib http.server（ThreadingHTTPServer）；--fastapi 启用 ASGI 适配层
  static/    # 自包含 SPA：index.html + app.js + style.css（原生 JS/CSS，无 CDN、无构建步骤）
  README.md
```

`api.py` 无任何第三方依赖：multipart 用 stdlib `email` 解析，存储用 stdlib `sqlite3`（或内存兜底），
静态资源直接读文件。

## 3. HTTP 接口（契约 §10.6）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/` | SPA 首页 || GET | `/api/health` | `{"status":"ok","mode":"...","version":"..."}` |
| POST | `/api/review` | multipart（字段 `file`，可选 `template_id`）或 JSON `{"text","filename","template_id"}`；同步执行审核 |
| GET | `/api/reviews` | 审核记录列表（`?limit=` 可选） |
| GET | `/api/review/{id}` | 完整结果：`envelopes`、`issues`、`cross_clause`、`trace_summary` + 前端友好的 `elements`/`risks`/`comparisons`/`compliance` |
| GET | `/api/review/{id}/report?format=html\|md` | 报告正文；HTML 为完整文档，浏览器可直接打印为 PDF |
| POST | `/api/review/{id}/feedback` | `{"risk_key","risk_type","level","verdict":"correct\|wrong","note","error_type","suggested_keywords"}`；`verdict="wrong"` 时 `error_type` 必填，否则 400 |
| POST | `/api/revise` | `{"review_id","request"}` → ReviserAgent 输出 |
| GET/POST | `/api/templates` | 列出/上传企业标准条款模板 |
| GET | `/api/metrics` | 读取 `out/eval/metrics.json`（不存在 → 404 + 提示先跑 evaluate）；生成命令：`python -m contract_review.cli evaluate` 或 `python tools/evaluate.py` |

**扩展接口**（不改变上述冻结契约，供前端使用）：

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/capabilities` | 依赖探测结果（loaders/store/engine/cross_clause 是否就绪） |
| GET | `/api/review/{id}/feedback` | 该次审核的标注列表 |
| POST | `/api/feedback/export` | 导出 `out/feedback/feedback_export.json`（§5.4 格式） |
| POST | `/api/feedback/learn` | 用导出文件触发 FeedbackAgent（`user_feedback`） |
| GET | `/api/templates/{id}` | 单个模板的完整条款 |

## 3.1 设置面板（契约 §11）

顶栏「⚙ 设置」按钮打开 `#settings-panel`，可改：运行模式（离线 / 在线）、模型接入
（API Key / Base URL / 模型名 / 温度 / max_tokens）、流程与并行（超时 / 重试 / 打回上限 / 并行 /
线程数 / OCR / 合规审查）、默认提示词版本。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/settings` | `settings` / `readonly` / `defaults` / `overridable` / `prompt_versions_available` / `api_key_set` / `api_key_hint` |
| PUT | `/api/settings` | 部分更新；`api_key=""` 清除、**不传则保持不变**；非法值 → 400 + `fields` |
| POST | `/api/settings/reset` | 清除全部持久化覆盖，恢复环境变量/默认值 |
| POST | `/api/settings/test-llm` | 用当前生效设置发一次最小请求；离线模式直接返回 `ok=true` + 固定 `note`，**不发网络请求** |

**生效规则**：`有效配置 = 环境变量/默认值 ← 持久化设置覆盖`（`WebContext.config()` 已改为返回合并结果）；
`api_key` 以设置为准、缺失才回落环境变量；`mode="offline"` 时即使有 key 也强制 `Config.offline=True`。

**安全**：`GET` 绝不返回明文密钥，只给 `api_key_set` 与掩码 `api_key_hint`（如 `sk-…1234`）；
`db_path` / `store_kind` / `version` 只读，写入返回 400。

**持久化**：走 `Store.save_setting/list_settings/delete_setting/clear_settings`（SQLite `settings` 表）；
若这些方法缺失（或 Store 本身降级为内置 `MemoryStore`），`getattr` 探测后回落到进程内 dict 并在
`GET /api/capabilities` 的 `notes` 里给出说明，**不会**因 AttributeError 崩溃。

**审核产物**：Web 端每次审核会把 `01..09_*.json` / `report.md|html` / `trace.json` / `run_summary.json`
落到 `out/web_runs/<review_id>/`（与 CLI 一致，便于复核"这次用的到底是什么配置"）；
审核详情里另附 `config` 快照与 `run_dir`。

## 4. 优雅降级（集成期依赖可能尚未就绪，均不抛异常）

| 缺失模块 | 行为 | 页面提示 |
|---|---|---|
| `contract_review.loaders` | 只接受粘贴文本与 `.txt/.md/.csv/.json` 直读；`.docx/.pdf/图片` 返回 400 + 安装提示 | 顶部黄色横幅 |
| `contract_review.store` | 改用进程内 `MemoryStore`（实现同一方法集），重启即失 | 顶部黄色横幅 + 存储徽标 |
| `contract_review.cross_clause` | 用 `webapp/api.py` 内置极简启发式兜底（仅契约 §10.5 四类冲突），结果带 `source: "webapp.fallback"` 标记 | 冲突区来源徽标 |
| `contract_review.offline_engine`（或 LLM 客户端） | `POST /api/review` 返回 **503** + 原因 + `hint`；页面不崩，提示引擎未就绪 | 顶部红色横幅 |

`GET /api/capabilities` 可随时查看当前依赖状态；`GET /api/health` 保持契约的三键结构不变。

## 5. 反馈标注 → 持久化 → 反馈学习（模型优化闭环）

1. **标注**：风险表格每行有「正确 / 错误」按钮、**错误类型下拉**（漏报 / 误报 / 等级错误 / 建议不合适，`verdict=wrong` 时必填）
   与「建议补充关键词」（逗号分隔），点「保存」；
2. **持久化**：`POST /api/review/{id}/feedback` → `Store.add_feedback(review_id, risk_key, risk_type, level, verdict, note, created_at, error_type, suggested_keywords)`，
   写入 `feedbacks` 表（`error_type` / `suggested_keywords` 为契约增量 D-4 的显式字段）；`risk_key` 形如 `第8条|无限责任|0`，可与风险条目一一对应回放。
   非法标注（verdict 非枚举、`wrong` 缺 `error_type`、`error_type` 非法）由 `Store` 抛 `ValueError`，接口统一转 **HTTP 400**；
3. **导出**：`POST /api/feedback/export` → `Store.export_feedback_json("out/feedback/feedback_export.json")`，
   输出契约 **§5.4** 结构 `{"items":[{risk_type,verdict,error_type,sample,clause_id,note,suggested_keywords}]}`，
   `error_type` 优先取显式采集值（缺省才回退 note/risk_key 解析）；
4. **消费**：`POST /api/feedback/learn` 把该文件作为 `user_feedback` 交给 `FeedbackAgent`（payload 键按 §4 为 `user_feedback`），
   返回 `feedback_summary` / `error_patterns` / `rule_updates` —— 即"标注 → 规则/提示词优化"的落地入口；
   页面「触发反馈学习 Agent」按钮直接展示返回的 JSON。

同一份 JSON 也是 CLI `feedback` 子命令的输入，因此 Web 标注与命令行反馈共享同一条数据通路。

## 5.1 上传失败的错误码

| 场景 | 状态码 | 说明 |
|---|---|---|
| 未提供任何内容（空文本 / 空 JSON） | 400 | `缺少合同内容` |
| 文件解析失败 / 解析后文本为空 / `needs_ocr=True` 但 OCR 依赖缺失 | **422** | 返回 `details`（loaders 的 errors）、`needs_ocr`、`hint`；**不会**把空文本送进流水线跑出一份空报告 |
| 审核引擎未就绪 | 503 | 见 §4 降级表 |
| 模板不存在 | 404 | `template_id` 未注册 |

上传的临时文件在解析完成后立即删除，`out/_uploads/` 不会堆积。

## 6. Docker

```bash
docker compose up --build          # http://127.0.0.1:8000/
```

`Dockerfile` 基于 `python:3.13-slim`，**不安装任何第三方包即可启动**（stdlib 后端）。
如需 `.pdf` 解析或 OCR，取消 `Dockerfile` 中注释的可选安装行（`pypdf` / `tesseract-ocr`）。

## 7. 自测（不启动服务器）

`api.handle` 是纯函数，可直接断言：

```python
from webapp import api
api.configure(db_path=":memory:")
status, headers, body = api.handle("GET", "/api/health", {}, {}, b"")
assert status == 200 and b'"status": "ok"' in body
```

需要真实 HTTP 时：`python -m webapp.server --port 8000` 后 `curl http://127.0.0.1:8000/api/health`。

## 8. 已知限制

- 上传为**同步**执行审核（契约 §10.6 要求）；LLM 模式下大合同可能触发网关超时，建议离线模式或前端超时调优。
- 反馈标注无删除/撤回接口（契约未定义）；重复保存同一 `risk_key` 会追加新记录，`export_feedback_json` 全量导出。
- `cross_clause` 兜底实现只覆盖契约四类冲突，且为关键词启发式，精度低于 `contract_review.cross_clause`；
  该模块就绪后自动切换，无需改前端。
- 内存兜底 Store 不持久化，仅用于 `contract_review.store` 未就绪的开发期。
