"""Day 1/9：PDF 解析与三表定位冒烟测试。"""
import pytest
from reportlab.pdfgen import canvas

from core.pdf_loader import ParseError, _is_toc, detect_statement_pages, extract_pages

EXPECTED_688551 = {"balance_sheet": 104, "income": 108, "cashflow": 111}
EXPECTED_159 = {"balance_sheet": 77, "income": 81, "cashflow": 85}


def _page(text, nums=0):
    words = [{"text": f"{900000 + i * 1000}", "x0": 300 + i * 60,
              "x1": 350 + i * 60, "top": 100 + i * 12, "bottom": 110 + i * 12}
             for i in range(nums)]
    return {"page": 1, "text": text, "words": words}


def test_toc_by_keyword():
    page = _page("目录页次审计报告133已审计财务报表合并及公司资产负债表141", 20)
    assert _is_toc(page) is True


def test_toc_by_dot_leader():
    page = _page("合并资产负债表…………77 合并利润表…………81", 20)
    assert _is_toc(page) is True


def test_toc_page_is_never_picked_as_statement():
    # 无「目录」字样，但标题后紧跟页码：判为目录式引用，不应被选中
    page = _page("审计报告133合并及公司资产负债表141合并及公司利润表143", 20)
    assert detect_statement_pages([page]) == {
        "balance_sheet": None, "income": None, "cashflow": None}


def test_real_statement_page_is_picked():
    page = _page("合并资产负债表2025年12月31日本集团本行2025年2024年", 30)
    assert detect_statement_pages([page])["balance_sheet"] == 1


def test_statement_pages_688551(pdf_data):
    assert detect_statement_pages(pdf_data["pages"]) == EXPECTED_688551


def test_statement_pages_159(pdf_159):
    assert detect_statement_pages(pdf_159["pages"]) == EXPECTED_159


def test_three_statements_not_empty(pdf_data):
    for key in ("balance_sheet", "income", "cashflow"):
        assert pdf_data[key] is not None
        assert len(pdf_data[key]) > 5
    assert pdf_data["meta"]["company"]
    assert pdf_data["meta"]["year"] == "2025"


def test_non_pdf_content_rejected(tmp_path):
    """扩展名为 .pdf 但内容无 %PDF- 文件头时，应在解析前被拒绝。"""
    fake = tmp_path / "fake.pdf"
    fake.write_bytes(b"<html><body>not a pdf</body></html>")
    with pytest.raises(ParseError):
        extract_pages(str(fake))


def test_corrupted_pdf_error_is_chinese(tmp_path):
    """有 %PDF- 文件头但结构损坏时，底层英文异常应包装为中文提示。"""
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"%PDF-1.4\nthis is not a valid pdf body")
    with pytest.raises(ParseError) as exc:
        extract_pages(str(bad))
    assert "PDF 解析失败" in str(exc.value)
    assert "No /Root object" not in str(exc.value)


def test_scanned_pdf_rejected_with_ocr_hint(tmp_path):
    """无文字层（只有图形）的 PDF 应明确提示扫描件/OCR，而不是静默返回空页。"""
    path = tmp_path / "scan.pdf"
    c = canvas.Canvas(str(path))
    for _ in range(2):
        c.rect(50, 50, 400, 600, fill=1)
        c.showPage()
    c.save()
    with pytest.raises(ParseError) as exc:
        extract_pages(str(path))
    assert "扫描件" in str(exc.value)
    assert "OCR" in str(exc.value)


def test_extract_pages_progress_callback(tmp_path):
    """逐页解析应回调进度，最后一页为 total/total。"""
    path = tmp_path / "text.pdf"
    c = canvas.Canvas(str(path))
    for i in range(3):
        c.drawString(72, 720, f"Financial report page {i + 1} " + "data " * 10)
        c.showPage()
    c.save()
    seen = []
    pages = extract_pages(str(path), progress_cb=lambda done, total: seen.append((done, total)))
    assert len(pages) == 3
    assert seen[-1] == (3, 3)
