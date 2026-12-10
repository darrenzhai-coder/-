"""tests/test_loaders.py —— .txt/.docx/.pdf/图片四条路径 + 依赖缺失时的优雅降级。

对应 docs/接口契约.md §10.2（AC-36）。
降级判据：不抛异常、errors 写入安装提示、needs_ocr 正确标记。
"""

from __future__ import annotations

import contextlib
import importlib.util
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

try:
    from contract_review.loaders import load_document, supported_suffixes

    HAS_LOADERS = True
except ImportError:
    HAS_LOADERS = False

SKIP_REASON = "contract_review.loaders 未就绪（io-dev 交付后自动启用）"

ROOT = Path(__file__).resolve().parent.parent
SAMPLES_DIR = ROOT / "data" / "samples"
DOCX_SAMPLE = SAMPLES_DIR / "sample_purchase_server.docx"
PNG_SAMPLE = SAMPLES_DIR / "sample_scan.png"
# 仓库自带的最小 PDF 夹具（由 tools/make_launchers.py 生成，722 字节）。
# 原先这里指向开发机上的一份外部 PDF 绝对路径——那会让换一台电脑时该用例**静默跳过**，
# 等于 PDF 解析路径在别人机器上从未被验证。改为自带夹具后，任何机器都能覆盖到。
# 放在 data/fixtures/ 而非 data/samples/：后者是"6 份样例合同"的语义位置，夹具不应混入。
PDF_SAMPLE = ROOT / "data" / "fixtures" / "sample_mini.pdf"
# 可选：把任意真实 PDF 的路径放进环境变量，即可额外跑一遍"大文件/长文档"用例。
EXTERNAL_PDF = Path(os.environ["CONTRACT_TEST_PDF"]) if os.environ.get("CONTRACT_TEST_PDF") else None

HAS_PYPDF = importlib.util.find_spec("pypdf") is not None
HAS_PDFPLUMBER = importlib.util.find_spec("pdfplumber") is not None
HAS_PIL = importlib.util.find_spec("PIL") is not None
HAS_PYTESSERACT = importlib.util.find_spec("pytesseract") is not None

DOCX_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:body>
    <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>采购合同</w:t></w:r></w:p>
    <w:p><w:r><w:t>第1条 标的：甲方向乙方采购服务器一台。</w:t></w:r></w:p>
    <w:p><w:pPr><w:pStyle w:val="Heading2"/></w:pPr><w:r><w:t>风险条款</w:t></w:r></w:p>
    <w:p><w:r><w:t>第2条 违约责任：乙方承担无限赔偿责任。</w:t></w:r></w:p>
  </w:body>
</w:document>
"""


@contextlib.contextmanager
def blocked_imports(*names):
    """把指定模块在 sys.modules 中置为 None，使 `import name` 抛 ImportError。"""
    saved = {name: sys.modules.get(name, _MISSING) for name in names}
    for name in names:
        sys.modules[name] = None
    try:
        yield
    finally:
        for name, value in saved.items():
            if value is _MISSING:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = value


class _Missing:
    pass


_MISSING = _Missing()


def write_bytes(directory, name, data):
    path = Path(directory) / name
    path.write_bytes(data)
    return path


def make_docx(directory, name="synthetic.docx"):
    path = Path(directory) / name
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?><Types '
            'xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>',
        )
        archive.writestr("word/document.xml", DOCX_XML)
    return path


def assert_paragraph_shape(case, paragraphs):
    for item in paragraphs:
        with case.subTest(index=item.get("index")):
            case.assertIn("index", item)
            case.assertIn("text", item)
            case.assertIn("style", item)
            case.assertIn(item["style"], ("heading", "body"))
            case.assertIsInstance(item["index"], int)


@unittest.skipUnless(HAS_LOADERS, SKIP_REASON)
class TextLoaderTests(unittest.TestCase):
    def test_utf8_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            content = "采购合同\n第1条 标的：甲方向乙方采购服务器一台。\n第2条 金额：人民币100万元。\n"
            path = Path(tmp) / "a.txt"
            path.write_text(content, encoding="utf-8")
            loaded = load_document(path)
            self.assertEqual(list(loaded.errors), [])
            self.assertEqual(loaded.suffix.lower(), ".txt")
            self.assertEqual(loaded.text, content)
            self.assertTrue(loaded.paragraphs)
            assert_paragraph_shape(self, loaded.paragraphs)

    def test_utf8_sig_bom_is_stripped(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bom.txt"
            path.write_text("第1条 标的：服务器。\n", encoding="utf-8-sig")
            loaded = load_document(path)
            self.assertEqual(list(loaded.errors), [])
            self.assertFalse(loaded.text.startswith("\ufeff"))
            self.assertIn("第1条", loaded.text)

    def test_gbk_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            content = "第1条 标的：甲方向乙方采购服务器一台。\n"
            path = Path(tmp) / "gbk.txt"
            path.write_bytes(content.encode("gbk"))
            loaded = load_document(path)
            self.assertEqual(list(loaded.errors), [])
            self.assertIn("甲方向乙方采购服务器", loaded.text)

    def test_markdown_is_supported(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.md"
            path.write_text("# 采购合同\n\n第1条 标的。\n", encoding="utf-8")
            loaded = load_document(path)
            self.assertEqual(list(loaded.errors), [])
            self.assertEqual(loaded.suffix.lower(), ".md")
            self.assertIn("采购合同", loaded.text)

    def test_missing_file_degrades_without_raising(self):
        with tempfile.TemporaryDirectory() as tmp:
            loaded = load_document(Path(tmp) / "不存在.txt")
            self.assertTrue(loaded.errors, "文件不存在必须写入 errors")
            self.assertEqual(loaded.text, "")

    def test_unknown_suffix_degrades_without_raising(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_bytes(tmp, "x.bin", b"\x00\x01\x02")
            loaded = load_document(path)
            self.assertTrue(loaded.errors, "不支持的格式必须写入 errors")
            self.assertEqual(loaded.text, "")

    def test_empty_file_does_not_raise(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "empty.txt"
            path.write_text("", encoding="utf-8")
            loaded = load_document(path)
            self.assertEqual(list(loaded.errors), [])
            self.assertEqual(loaded.text, "")

    def test_broken_docx_degrades_without_raising(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_bytes(tmp, "broken.docx", b"not a zip file at all")
            loaded = load_document(path)
            self.assertTrue(loaded.errors, "损坏 docx 必须写入 errors")
            self.assertEqual(loaded.text, "")

    def test_missing_file_name_and_suffix_are_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "命名.txt"
            path.write_text("第1条 标的。\n", encoding="utf-8")
            loaded = load_document(path)
            self.assertEqual(loaded.filename, "命名.txt")


@unittest.skipUnless(HAS_LOADERS, SKIP_REASON)
class DocxLoaderTests(unittest.TestCase):
    def test_synthetic_docx_paragraphs_and_headings(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_docx(tmp)
            loaded = load_document(path)
            self.assertEqual(list(loaded.errors), [], msg=f"docx 解析报错：{loaded.errors}")
            self.assertEqual(loaded.suffix.lower(), ".docx")
            self.assertIn("采购合同", loaded.text)
            self.assertIn("第1条 标的", loaded.text)
            self.assertIn("第2条 违约责任", loaded.text)
            assert_paragraph_shape(self, loaded.paragraphs)
            styles = [item["style"] for item in loaded.paragraphs if item["text"].strip()]
            self.assertIn("heading", styles, "w:pStyle=Heading1 的段落应判定为 heading")
            self.assertIn("body", styles)

    def test_docx_without_document_xml_degrades(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "no_document.docx"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("word/other.xml", "<x/>")
            loaded = load_document(path)
            self.assertTrue(loaded.errors)
            self.assertEqual(loaded.text, "")

    @unittest.skipUnless(DOCX_SAMPLE.exists(), f"docx 样例未就绪：{DOCX_SAMPLE}")
    def test_real_docx_sample(self):
        loaded = load_document(DOCX_SAMPLE)
        self.assertEqual(list(loaded.errors), [], msg=f"{loaded.errors}")
        self.assertTrue(loaded.text.strip())
        self.assertTrue(loaded.paragraphs)
        assert_paragraph_shape(self, loaded.paragraphs)


@unittest.skipUnless(HAS_LOADERS, SKIP_REASON)
class PdfLoaderTests(unittest.TestCase):
    @unittest.skipUnless(
        HAS_PYPDF or HAS_PDFPLUMBER, "本机未安装 PDF 依赖，改由降级用例覆盖"
    )
    def test_pdf_with_text_layer(self):
        """仓库自带夹具：任何机器上都必须跑（不再依赖开发机的外部文件）。"""
        self.assertTrue(PDF_SAMPLE.exists(), f"自带 PDF 夹具缺失：{PDF_SAMPLE}")
        loaded = load_document(PDF_SAMPLE)
        self.assertEqual(list(loaded.errors), [], msg=f"PDF 解析报错：{loaded.errors}")
        self.assertIn("Article 1", loaded.text)
        self.assertIsNotNone(loaded.page_count)
        self.assertFalse(loaded.needs_ocr)

    @unittest.skipUnless(
        HAS_PYPDF or HAS_PDFPLUMBER, "本机未安装 PDF 依赖，改由降级用例覆盖"
    )
    @unittest.skipUnless(
        EXTERNAL_PDF is not None and EXTERNAL_PDF.exists(),
        "未设置 CONTRACT_TEST_PDF 环境变量（可选的长文档用例）",
    )
    def test_external_long_pdf_optional(self):
        """可选：CONTRACT_TEST_PDF 指向一份长 PDF 时，验证分页与长文本提取。"""
        loaded = load_document(EXTERNAL_PDF)
        self.assertEqual(list(loaded.errors), [], msg=f"PDF 解析报错：{loaded.errors}")
        self.assertTrue(loaded.text.strip(), "PDF 有文本层却未提取到文本")
        self.assertGreater(loaded.page_count or 0, 100)
        self.assertFalse(loaded.needs_ocr)

    @unittest.skipIf(
        HAS_PYPDF or HAS_PDFPLUMBER, "本机已安装 PDF 依赖，无法覆盖缺失分支"
    )
    def test_pdf_without_backend_degrades(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_bytes(tmp, "fake.pdf", b"%PDF-1.4 fake")
            loaded = load_document(path)
            self.assertTrue(loaded.errors)
            self.assertIn("pip install", "\n".join(loaded.errors))
            self.assertEqual(loaded.text, "")

    def test_pdf_dependency_absence_is_graceful(self):
        """模拟 pypdf/pdfplumber 均不可用：不得抛异常，errors 给出安装提示。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = write_bytes(tmp, "fake.pdf", b"%PDF-1.4 fake")
            with blocked_imports("pypdf", "pdfplumber"):
                loaded = load_document(path)
            self.assertTrue(loaded.errors, "依赖缺失必须写入 errors")
            self.assertIn("pip install", "\n".join(loaded.errors))
            self.assertEqual(loaded.text, "")
            self.assertEqual(loaded.paragraphs, [])

    @unittest.skipUnless(HAS_PYPDF or HAS_PDFPLUMBER, "PDF 依赖缺失")
    def test_corrupt_pdf_degrades_without_raising(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_bytes(tmp, "corrupt.pdf", b"this is definitely not a pdf")
            loaded = load_document(path)
            self.assertTrue(loaded.errors, "损坏 PDF 必须写入 errors")
            self.assertEqual(loaded.text, "")


@unittest.skipUnless(HAS_LOADERS, SKIP_REASON)
class ImageLoaderTests(unittest.TestCase):
    def test_image_marks_needs_ocr(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_bytes(tmp, "x.png", b"\x89PNG\r\n\x1a\n")
            loaded = load_document(path)
            self.assertTrue(loaded.needs_ocr, "图片必须标记 needs_ocr=True")
            self.assertEqual(loaded.page_count, 1)
            if not (HAS_PIL and HAS_PYTESSERACT):
                self.assertTrue(loaded.errors, "OCR 依赖缺失必须写入 errors")
                self.assertIn("pip install", "\n".join(loaded.errors))
                self.assertFalse(loaded.ocr_used)

    def test_image_without_ocr_dependencies_is_graceful(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_bytes(tmp, "x.jpg", b"\xff\xd8\xff\xe0")
            with blocked_imports("PIL", "pytesseract"):
                loaded = load_document(path)
            self.assertTrue(loaded.needs_ocr)
            self.assertFalse(loaded.ocr_used)
            self.assertEqual(loaded.text, "")
            joined = "\n".join(loaded.errors)
            self.assertIn("pip install", joined)

    @unittest.skipUnless(PNG_SAMPLE.exists(), f"图片样例未就绪：{PNG_SAMPLE}")
    def test_real_scan_sample_is_graceful(self):
        loaded = load_document(PNG_SAMPLE)
        self.assertTrue(loaded.needs_ocr)
        self.assertTrue(loaded.warnings or loaded.errors, "未执行 OCR 时必须留下说明")
        if not loaded.ocr_used:
            self.assertTrue(loaded.errors or loaded.warnings)


@unittest.skipUnless(HAS_LOADERS, SKIP_REASON)
class SupportedSuffixTests(unittest.TestCase):
    def test_supported_suffixes_shape(self):
        status = supported_suffixes()
        self.assertIsInstance(status, dict)
        self.assertTrue(status)
        for suffix, description in status.items():
            with self.subTest(suffix=suffix):
                self.assertTrue(suffix.startswith("."))
                self.assertIsInstance(description, str)
                self.assertTrue(description.strip())

    def test_contract_suffixes_are_covered(self):
        status = supported_suffixes()
        for suffix in (".txt", ".md", ".docx", ".pdf", ".png", ".jpg"):
            with self.subTest(suffix=suffix):
                self.assertIn(suffix, status)


if __name__ == "__main__":
    unittest.main()
