# tools/ —— 辅助脚本

面向**验收、复现与维护**的命令行脚本。都不参与审核主流程，全部仅依赖标准库
（`evaluate.py` 会调用主程序，但不引入第三方包）。

| 脚本 | 作用 | 用法 | 退出码 |
|---|---|---|---|
| [`evaluate.py`](evaluate.py) | **命题指标评测**：读金标 + 运行结果 → `out/eval/metrics.json` / `metrics.md`（分类准确率、要素 micro/macro F1、风险召回·精准·F1、`clause_mismatch`） | `python tools/evaluate.py --samples data/samples --out out/eval --offline` | 0 成功；3 = 金标或运行结果缺失（**不写假指标**） |
| [`export_json_schema.py`](export_json_schema.py) | 导出 11 个 Agent 的**标准 JSON Schema**（`schemas/*.schema.json` + `index.json`），供嵌入 Prompt、外部校验（Pydantic / jsonschema）或前端表单生成 | `python tools/export_json_schema.py --out schemas` | 0 |
| [`gen_dataset_doc.py`](gen_dataset_doc.py) | 由 `dataprep/registry.py` 的台账**重新生成** `docs/数据集使用方案.md` 的表格部分，保证文档与台账不漂移 | `python tools/gen_dataset_doc.py` | 0 |
| [`make_launchers.py`](make_launchers.py) | 生成跨端启动脚本（`.bat` 必须 **CRLF**、`start.sh` 必须 **LF**）与仓库自带的 PDF 测试夹具 `data/fixtures/sample_mini.pdf` | `python tools/make_launchers.py` | 0；1 = PDF 夹具校验失败 |
| [`make_logo_assets.py`](make_logo_assets.py) | 把根目录 `logo.png` 处理成各场景尺寸：`webapp/static/logo.png`(256)、`webapp/static/favicon.png`(64)、`docs/assets/logo.png`(384)；自动裁白、**补边而非裁剪**（避免切掉 C/R 边缘）、调色板量化压缩体积 | `python tools/make_logo_assets.py` | 0；1 = 找不到源 logo |
| [`selfcheck_eval.py`](selfcheck_eval.py) | 评测模块的口径自测（契约 §10.4 / §10.5），输出原始证据 | `python tools/selfcheck_eval.py` | 0 全通过 |

## 为什么 `make_launchers.py` 要用脚本生成而不是手写文件

两个纯文本工具做不到的事：

1. **行尾**：`cmd.exe` 解析 `goto` 与括号块依赖 **CRLF**，而文本编辑器/写入工具默认给 LF，
   LF-only 的 `.bat` 在部分 Windows 上会错行；`start.sh` 反过来必须是 LF，否则 Linux 报
   `bad interpreter: /usr/bin/env bash^M`。
2. **PDF 夹具**：手写 PDF 需要正确的 xref 字节偏移，脚本里用代码算出偏移量最可靠。

## 相关文档

- 使用者视角：[`../docs/submission/05_系统使用说明.md`](../docs/submission/05_系统使用说明.md) §3.11
- 指标口径：[`../contract_review/evaluation.py`](../contract_review/evaluation.py) 的模块 docstring
- 评测结果：[`../out/eval/metrics.json`](../out/eval/metrics.json)
