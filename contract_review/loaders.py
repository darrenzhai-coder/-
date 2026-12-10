"""文档加载器（契约 §10.2 冻结接口）。

职责：把 ``.txt/.md/.docx/.pdf/图片`` 统一读成 :class:`LoadResult`，供文档解析与条款切分
Agent 使用（``LoadResult.paragraphs`` 通过 payload 键 ``paragraphs`` 下发，契约 §10.7），
OCR 后处理 Agent 通过 ``needs_ocr`` / ``ocr_used`` 判定是否进入 OCR 分支。

契约硬约束（逐字落实）：
- ``.docx`` 只用标准库 ``zipfile`` + ``xml.etree`` 解析 ``word/document.xml``，
  **不依赖 python-docx**；按 ``w:p`` 切段，``w:pStyle`` 判定 heading。
- ``.pdf`` 优先 ``pypdf``，其次 ``pdfplumber``；两者都缺失 → ``errors`` 写入安装提示
  （``pip install pypdf``）、``text=""``，**不抛异常**。
- 图片（``.png/.jpg/.jpeg/.bmp/.tif/.tiff``）``needs_ocr=True``；仅当 ``PIL`` + ``pytesseract``
  且系统存在 tesseract 可执行文件时才真正 OCR，否则 ``errors`` 给出安装提示。
- 纯文本 ``.txt/.md`` 直接读取，兼容 ``utf-8`` / ``utf-8-sig`` / ``gbk``。
- 文件不存在 / 编码失败 / 损坏 → 写入 ``errors``，返回空文本，**不抛异常**。

段落切分口径（供下游定位条款位置）：
- ``.docx``：一个 ``w:p`` 一段（段内 ``w:br`` 换行保留在 ``text`` 内）；``style`` 由
  ``w:pStyle``/``w:outlineLvl`` 判定 ``heading``，否则 ``body``。若整篇 docx 没有任何样式信息
  （真实样例 ``data/samples/sample_purchase_server.docx`` 即 0 个 pStyle/outlineLvl），
  则退化为与 ``.txt/.pdf`` 相同的行首编号启发式，并写入 ``warnings`` 说明该推断。
- ``.txt/.md/.pdf``：每个非空行一段（行是最小定位单元，条款切分 Agent 可自行合并）；
  ``style`` 由行首编号特征（``第X条``/``第X章``/``一、``）判定 ``heading``。
- ``paragraphs[i]["index"]`` 从 **1** 开始，与 ``text`` 中出现的顺序一致。
- ``text`` 中的换行统一为 ``\\n``（CRLF/CR 归一化），保留换行结构但去掉 ``\\r``，
  避免下游正则与关键词匹配被 Windows 换行符干扰。
"""

from __future__ import annotations

import os
import re
import shutil
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

__all__ = [
    "LoadResult",
    "load_document",
    "supported_suffixes",
    "is_supported",
    "TEXT_SUFFIXES",
    "DOCX_SUFFIXES",
    "PDF_SUFFIXES",
    "IMAGE_SUFFIXES",
    "PDF_INSTALL_HINT",
    "OCR_INSTALL_HINT",
]

# --- 后缀分组 ----------------------------------------------------------------
TEXT_SUFFIXES = (".txt", ".md")
DOCX_SUFFIXES = (".docx",)
PDF_SUFFIXES = (".pdf",)
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff")

SUPPORTED_SUFFIXES = TEXT_SUFFIXES + DOCX_SUFFIXES + PDF_SUFFIXES + IMAGE_SUFFIXES

PDF_INSTALL_HINT = "缺少 PDF 解析依赖：请执行 `pip install pypdf`（或 `pip install pdfplumber`）后重试"
OCR_INSTALL_HINT = (
    "缺少 OCR 依赖：请执行 `pip install pytesseract pillow`，并安装 Tesseract-OCR 引擎"
    "（需含中文语言包 chi_sim），确保 tesseract 在 PATH 中，"
    "或设置环境变量 `TESSERACT_CMD`（本程序支持）指向 tesseract 可执行文件"
)

# --- docx (OOXML) 命名空间与样式判定 ----------------------------------------
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_W = "{%s}" % W_NS
_W_P = _W + "p"
_W_T = _W + "t"
_W_TAB = _W + "tab"
_W_BR = _W + "br"
_W_CR = _W + "cr"
_W_PPR = _W + "pPr"
_W_PSTYLE = _W + "pStyle"
_W_OUTLINE = _W + "outlineLvl"
_W_LAST_PAGE_BREAK = _W + "lastRenderedPageBreak"
_W_VAL = _W + "val"
_W_TYPE = _W + "type"

# 行首编号特征（纯文本 / PDF 的 heading 启发式）
_HEADING_LINE_RE = re.compile(
    r"^\s*(?:第\s*[一二三四五六七八九十百零〇\d]+\s*[章条节款项]"
    r"|[一二三四五六七八九十]+\s*[、.．]"
    r"|\d+\s*[、.．]\s*\S"
    r"|附\s*件|附\s*录)"
)

# 未知后缀按纯文本兜底读取时，控制字符占比上限（超过视为二进制，拒绝解码）
_CONTROL_CHAR_RATIO_LIMIT = 0.02


@dataclass
class LoadResult:
    """统一的文档加载结果（契约 §10.2，字段名/顺序冻结）。"""

    filename: str
    suffix: str
    text: str
    paragraphs: list[dict] = field(default_factory=list)
    page_count: int | None = None
    needs_ocr: bool = False
    ocr_used: bool = False
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# 公共入口
# ---------------------------------------------------------------------------
def load_document(path: str | Path) -> LoadResult:
    """加载文档并返回 :class:`LoadResult`。**任何异常都在内部被吞掉并写入 ``errors``。**"""
    raw = str(path)
    p = Path(path)
    result = LoadResult(filename=p.name or raw, suffix=p.suffix.lower(), text="")

    try:
        _dispatch(p, result)
    except Exception as exc:  # 兜底：契约要求绝不抛异常
        result.errors.append(f"加载失败（未预期异常 {type(exc).__name__}）：{exc}")
        if not result.text:
            result.text = ""
    return result


def supported_suffixes() -> dict[str, str]:
    """后缀 -> 依赖状态说明（运行时探测，供 CLI ``selftest`` / Web 上传白名单展示）。"""
    status: dict[str, str] = {}

    for suffix in TEXT_SUFFIXES:
        status[suffix] = "标准库读取，兼容 utf-8 / utf-8-sig / gbk，无需第三方依赖"

    for suffix in DOCX_SUFFIXES:
        status[suffix] = "标准库 zipfile + xml.etree 解析 word/document.xml，无需第三方依赖"

    pdf_status = _pdf_backend_status()
    for suffix in PDF_SUFFIXES:
        status[suffix] = pdf_status

    ocr_status = _ocr_backend_status()
    for suffix in IMAGE_SUFFIXES:
        status[suffix] = ocr_status

    return status


def is_supported(path_or_suffix: str | Path) -> bool:
    """判断后缀是否在支持范围内（大小写不敏感；可传路径，也可直接传 ``".pdf"``）。"""
    text = str(path_or_suffix).strip()
    if not text:
        return False
    if text.startswith(".") and "/" not in text and "\\" not in text:
        suffix = text.lower()  # 直接传后缀：Path(".pdf").suffix 会返回 ""，必须单独处理
    else:
        suffix = Path(text).suffix.lower()
    return suffix in SUPPORTED_SUFFIXES


# ---------------------------------------------------------------------------
# 分发
# ---------------------------------------------------------------------------
def _dispatch(p: Path, result: LoadResult) -> None:
    if not p.exists():
        result.errors.append(f"文件不存在：{p}")
        return
    if p.is_dir():
        result.errors.append(f"路径是目录而不是文件：{p}")
        return

    suffix = result.suffix
    if suffix in TEXT_SUFFIXES:
        _load_text(p, result)
    elif suffix in DOCX_SUFFIXES:
        _load_docx(p, result)
    elif suffix in PDF_SUFFIXES:
        _load_pdf(p, result)
    elif suffix in IMAGE_SUFFIXES:
        _load_image(p, result)
    else:
        _load_unknown(p, result)


# ---------------------------------------------------------------------------
# 纯文本 / 未知后缀兜底
# ---------------------------------------------------------------------------
def _decode_text(data: bytes) -> tuple[str, str, list[str]]:
    """按 BOM 优先的 utf-8-sig / utf-8 / gbk 顺序解码，返回 (text, encoding, errors)。"""
    errors: list[str] = []
    if not data:
        return "", "", errors
    # 只有真的带 BOM 才报 utf-8-sig，避免把普通 utf-8 文件误报为带 BOM
    candidates = ("utf-8-sig", "utf-8", "gbk") if data.startswith(b"\xef\xbb\xbf") else (
        "utf-8",
        "gbk",
    )
    for encoding in candidates:
        try:
            return data.decode(encoding), encoding, errors
        except UnicodeDecodeError:
            continue
    errors.append("编码失败：文件不是 utf-8 / utf-8-sig / gbk 中的任何一种编码")
    return "", "", errors


def _load_text(p: Path, result: LoadResult) -> None:
    data = p.read_bytes()
    text, encoding, errors = _decode_text(data)
    result.errors.extend(errors)
    if encoding and encoding != "utf-8":
        result.warnings.append(f"文本以 {encoding} 解码")
    if not text and not errors:
        result.warnings.append("文件为空（0 字节或全为空白）")
    result.text = _normalize_newlines(text)
    result.paragraphs = _paragraphs_from_text(result.text)


def _load_unknown(p: Path, result: LoadResult) -> None:
    """未知后缀：按纯文本尽力读取，控制字符过多则判定为二进制并放弃。"""
    data = p.read_bytes()
    text, encoding, errors = _decode_text(data)
    if errors:
        result.errors.extend(errors)
        result.errors.append(f"不支持的后缀 {result.suffix or '(无后缀)'}，且无法按文本解码")
        return
    control = sum(1 for ch in text if ord(ch) < 32 and ch not in "\r\n\t")
    ratio = control / max(len(text), 1)
    if ratio > _CONTROL_CHAR_RATIO_LIMIT:
        result.errors.append(
            f"不支持的后缀 {result.suffix or '(无后缀)'}，且内容疑似二进制（控制字符占比 {ratio:.1%}）"
        )
        return
    result.warnings.append(
        f"不支持的后缀 {result.suffix or '(无后缀)'}，已按纯文本尽力读取（编码 {encoding}）"
    )
    result.text = _normalize_newlines(text)
    result.paragraphs = _paragraphs_from_text(result.text)


def _normalize_newlines(text: str) -> str:
    """统一换行为 ``\\n``（保留换行结构，去掉 Windows/老 Mac 的 ``\\r``，便于下游正则匹配）。"""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _paragraphs_from_text(text: str) -> list[dict]:
    paragraphs: list[dict] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        paragraphs.append(
            {
                "index": len(paragraphs) + 1,
                "text": stripped,
                "style": "heading" if _HEADING_LINE_RE.match(stripped) else "body",
            }
        )
    return paragraphs


# ---------------------------------------------------------------------------
# .docx（stdlib：zipfile + xml.etree）
# ---------------------------------------------------------------------------
def _load_docx(p: Path, result: LoadResult) -> None:
    try:
        with zipfile.ZipFile(p) as zf:
            names = set(zf.namelist())
            if "word/document.xml" not in names:
                result.errors.append(
                    "docx 损坏：压缩包内缺少 word/document.xml（可能不是 .docx，或文件已损坏）"
                )
                return
            document_xml = zf.read("word/document.xml")
    except zipfile.BadZipFile:
        result.errors.append("docx 损坏：不是有效的 zip 包（BadZipFile）")
        return

    try:
        root = ET.fromstring(document_xml)
    except ET.ParseError as exc:
        result.errors.append(f"docx 损坏：word/document.xml 解析失败（{exc}）")
        return

    paragraphs: list[dict] = []
    lines: list[str] = []
    page_breaks = 0
    styled: list[tuple[ET.Element, str]] = []

    for para in root.iter(_W_P):
        text = _docx_paragraph_text(para)
        page_breaks += _docx_page_break_count(para)
        if not text.strip():
            continue
        styled.append((para, text))

    # 契约要求 w:pStyle 判 heading；真实样例可能整篇没有任何样式信息
    # （data/samples/sample_purchase_server.docx 即 0 个 pStyle/outlineLvl），
    # 此时退化为与 .txt/.pdf 相同的行首编号启发式，否则 style 字段对该文件毫无信息量。
    style_info_present = any(_docx_has_style_info(para) for para, _ in styled)

    for para, text in styled:
        if _docx_is_heading(para):
            style = "heading"
        elif not style_info_present and _HEADING_LINE_RE.match(text):
            style = "heading"
        else:
            style = "body"
        paragraphs.append({"index": len(paragraphs) + 1, "text": text, "style": style})
        lines.append(text)

    result.text = "\n".join(lines)
    result.paragraphs = paragraphs

    if styled and not style_info_present:
        result.warnings.append(
            "docx 未提供 w:pStyle/w:outlineLvl，heading 由行首编号特征（第X条/第X章/一、）推断"
        )

    if page_breaks:
        result.page_count = page_breaks + 1
        result.warnings.append("docx 无固定分页，page_count 由文档内分页符估算")
    else:
        result.page_count = None

    if not paragraphs:
        result.warnings.append("docx 中未解析到任何非空段落文本")


def _docx_paragraph_text(para: ET.Element) -> str:
    """按文档顺序拼接 w:t / w:tab / w:br，忽略域代码(w:instrText)与删除文本(w:delText)。"""
    parts: list[str] = []
    for node in para.iter():
        tag = node.tag
        if tag == _W_T:
            parts.append(node.text or "")
        elif tag == _W_TAB:
            parts.append("\t")
        elif tag in (_W_BR, _W_CR):
            parts.append("\n")
    return "".join(parts).strip()


def _docx_page_break_count(para: ET.Element) -> int:
    count = 0
    for node in para.iter():
        if node.tag == _W_LAST_PAGE_BREAK:
            count += 1
        elif node.tag == _W_BR and node.get(_W_TYPE) == "page":
            count += 1
    return count


def _docx_style_info(para: ET.Element) -> tuple[str, str]:
    """返回 ``(pStyle 值, outlineLvl 值)``（缺失为空串）。"""
    ppr = para.find(_W_PPR)
    if ppr is None:
        return "", ""
    pstyle = ppr.find(_W_PSTYLE)
    outline = ppr.find(_W_OUTLINE)
    return (
        (pstyle.get(_W_VAL) or "").strip() if pstyle is not None else "",
        (outline.get(_W_VAL) or "").strip() if outline is not None else "",
    )


def _docx_has_style_info(para: ET.Element) -> bool:
    """段落是否带任何可用于判 heading 的样式信息（pStyle / outlineLvl）。"""
    style_val, outline_val = _docx_style_info(para)
    return bool(style_val or outline_val)


def _docx_is_heading(para: ET.Element) -> bool:
    """w:pStyle 判定 heading（契约要求），w:outlineLvl 作为补充。"""
    style_val, outline_val = _docx_style_info(para)
    if style_val:
        low = style_val.lower()
        # Word 英文版 Heading1/heading 1；中文版样式 id 可能为 "标题 1" 或纯数字 "1"
        if low.startswith("heading") or low.startswith("标题"):
            return True
        if re.fullmatch(r"[1-9]", low):
            return True
    if outline_val.isdigit() and int(outline_val) < 9:  # outlineLvl 9 == 正文
        return True
    return False


# ---------------------------------------------------------------------------
# .pdf（优先 pypdf，其次 pdfplumber）
# ---------------------------------------------------------------------------
def _load_pdf(p: Path, result: LoadResult) -> None:
    pages: list[str] | None = None
    engine = ""
    attempted: list[str] = []

    try:
        import pypdf  # type: ignore
    except ImportError:
        pypdf = None  # type: ignore

    if pypdf is not None:
        attempted.append("pypdf")
        try:
            pages = _extract_with_pypdf(p)
            engine = f"pypdf {getattr(pypdf, '__version__', '?')}"
        except Exception as exc:
            result.errors.append(f"pypdf 解析失败（{type(exc).__name__}）：{exc}")

    if pages is None:
        try:
            import pdfplumber  # type: ignore
        except ImportError:
            pdfplumber = None  # type: ignore
        if pdfplumber is not None:
            attempted.append("pdfplumber")
            try:
                pages = _extract_with_pdfplumber(p, pdfplumber)
                engine = f"pdfplumber {getattr(pdfplumber, '__version__', '?')}"
            except Exception as exc:
                result.errors.append(f"pdfplumber 解析失败（{type(exc).__name__}）：{exc}")

    if pages is None:
        if not attempted:
            # 两个引擎都不可导入：安装提示（契约 §10.2 明确要求）
            result.errors.append(PDF_INSTALL_HINT)
        else:
            # 引擎可用但读不动：是文件问题，不能误报成“缺依赖”
            result.errors.append(
                f"PDF 解析失败：已尝试 {'、'.join(attempted)}，均无法读取该文件"
                "（文件可能已损坏、加密或格式异常）"
            )
        result.text = ""
        result.paragraphs = []
        result.page_count = None
        result.needs_ocr = False
        return

    result.page_count = len(pages)
    if engine:
        result.warnings.append(f"PDF 解析引擎：{engine}")

    text = "\n".join(page for page in pages)
    result.text = text
    result.paragraphs = _paragraphs_from_text(text)

    empty_pages = [i + 1 for i, page in enumerate(pages) if not page.strip()]
    if not text.strip():
        result.needs_ocr = True
        result.warnings.append("PDF 无可提取文本层，建议走 OCR 分支（needs_ocr=True）")
    elif empty_pages:
        head = ", ".join(str(i) for i in empty_pages[:5])
        more = "" if len(empty_pages) <= 5 else f" 等 {len(empty_pages)} 页"
        result.warnings.append(f"以下页面无文本层（可能是扫描件）：{head}{more}")


def _extract_with_pypdf(p: Path) -> list[str]:
    import pypdf  # type: ignore

    reader = pypdf.PdfReader(str(p))
    if getattr(reader, "is_encrypted", False):
        try:
            reader.decrypt("")  # 空口令尝试
        except Exception:
            pass
    return [(page.extract_text() or "") for page in reader.pages]


def _extract_with_pdfplumber(p: Path, module) -> list[str]:
    with module.open(str(p)) as pdf:
        return [(page.extract_text() or "") for page in pdf.pages]


def _pdf_backend_status() -> str:
    try:
        import pypdf  # type: ignore

        return f"pypdf {getattr(pypdf, '__version__', '?')}（已安装，可用）"
    except ImportError:
        pass
    try:
        import pdfplumber  # type: ignore

        return f"pdfplumber {getattr(pdfplumber, '__version__', '?')}（已安装，可用）"
    except ImportError:
        pass
    return f"不可用：{PDF_INSTALL_HINT}"


# ---------------------------------------------------------------------------
# 图片（OCR）
# ---------------------------------------------------------------------------
def _load_image(p: Path, result: LoadResult) -> None:
    result.needs_ocr = True
    result.page_count = 1

    try:
        from PIL import Image  # type: ignore
    except ImportError:
        Image = None  # type: ignore
        result.errors.append("缺少 Pillow：请执行 `pip install pillow`")

    try:
        import pytesseract  # type: ignore
    except ImportError:
        pytesseract = None  # type: ignore
        result.errors.append(
            "缺少 pytesseract：请执行 `pip install pytesseract`，"
            "并安装 Tesseract-OCR 引擎（需含中文语言包 chi_sim）"
        )

    if Image is None or pytesseract is None:
        result.warnings.append(
            f"未执行 OCR，已标记 needs_ocr=True 交由 OCR 后处理 Agent 处理。{OCR_INSTALL_HINT}"
        )
        return

    resolved = _resolve_tesseract_cmd(pytesseract)
    try:
        version = pytesseract.get_tesseract_version()
    except Exception as exc:
        result.errors.append(
            f"未检测到 Tesseract 可执行文件（{type(exc).__name__}）：{exc}；{OCR_INSTALL_HINT}"
        )
        result.warnings.append("未执行 OCR，已标记 needs_ocr=True")
        return

    try:
        with Image.open(p) as image:
            text = pytesseract.image_to_string(image, lang="chi_sim+eng")
        result.ocr_used = True
        result.text = text or ""
        result.paragraphs = _paragraphs_from_text(result.text)
        result.warnings.append(
            f"OCR 引擎：tesseract {version}（lang=chi_sim+eng，cmd={resolved or 'PATH'}）"
        )
        if not result.text.strip():
            result.warnings.append("OCR 未识别出任何文本")
    except Exception as exc:
        result.errors.append(f"OCR 失败（{type(exc).__name__}）：{exc}")
        result.warnings.append("未执行 OCR，已标记 needs_ocr=True")


_TESSERACT_CANDIDATES = (
    r"C:\Program Files\Tesseract-OCR\tesseract.exe",
    r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe",
    r"%LOCALAPPDATA%\Tesseract-OCR\tesseract.exe",
    "/usr/bin/tesseract",
    "/usr/local/bin/tesseract",
    "/opt/homebrew/bin/tesseract",
)


def _ensure_tessdata_prefix() -> Optional[str]:
    r"""确保 tesseract 能找到中文语言包（chi_sim）。

    Windows 上引擎默认装在 ``C:\Program Files\Tesseract-OCR``（**无写权限**），
    因此 ``chi_sim.traineddata`` 通常只能放在用户目录；而 tesseract 只认
    ``TESSDATA_PREFIX`` 或自身 ``tessdata`` 目录。若进程继承不到该环境变量，
    就会出现"引擎与中文包都在、却识别不了中文"的假故障。这里做一次显式兜底。

    已设置 ``TESSDATA_PREFIX`` 时原样返回，不覆盖用户的选择。
    """
    existing = os.environ.get("TESSDATA_PREFIX")
    if existing:
        return existing
    for candidate in (
        os.path.expandvars(r"%LOCALAPPDATA%\Tesseract-OCR\tessdata"),
        os.path.expandvars(r"%APPDATA%\Tesseract-OCR\tessdata"),
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tessdata"),
    ):
        if candidate and os.path.isfile(os.path.join(candidate, "chi_sim.traineddata")):
            os.environ["TESSDATA_PREFIX"] = candidate
            return candidate
    return None


def _resolve_tesseract_cmd(pytesseract_module: Any) -> Optional[str]:
    """定位 Tesseract 可执行文件并写回 pytesseract。

    优先级：环境变量 ``TESSERACT_CMD`` → ``PATH``（shutil.which）→ 各平台常见安装路径。

    为什么需要它：只依赖 PATH 时，**守护进程/后台服务常常继承不到用户后来才加入的 PATH**，
    于是出现"明明装了引擎却报 TesseractNotFoundError"的假故障（本项目实测踩到）。
    显式解析可消除这类问题，也让"自定义安装位置"的用户不必改代码。

    返回命中的路径；都没找到时返回 None（调用方保持原有的优雅降级行为）。
    """
    _ensure_tessdata_prefix()
    candidates: list[str] = []
    env_cmd = os.environ.get("TESSERACT_CMD")
    if env_cmd:
        candidates.append(os.path.expandvars(env_cmd))
    which = shutil.which("tesseract")
    if which:
        candidates.append(which)
    candidates.extend(os.path.expandvars(item) for item in _TESSERACT_CANDIDATES)
    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            try:
                pytesseract_module.pytesseract.tesseract_cmd = candidate
            except Exception:  # noqa: BLE001 - 写不进去也不该让 OCR 直接失败
                pass
            return candidate
    return None


def _ocr_backend_status() -> str:
    try:
        from PIL import Image  # type: ignore  # noqa: F401

        pil = "PIL 已安装"
    except ImportError:
        pil = "PIL 未安装（pip install pillow）"

    try:
        import pytesseract  # type: ignore

        try:
            _resolve_tesseract_cmd(pytesseract)
            version = pytesseract.get_tesseract_version()
            return f"{pil}；pytesseract 已安装且 tesseract {version} 可用 → 可自动 OCR"
        except Exception:
            return f"{pil}；pytesseract 已安装但 tesseract 引擎不可用（需安装 Tesseract-OCR 并加入 PATH）"
    except ImportError:
        return f"{pil}；pytesseract 未安装 → 仅标记 needs_ocr=True，需 `pip install pytesseract`"
