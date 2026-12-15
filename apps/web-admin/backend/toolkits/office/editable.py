"""在内存副本中修改、保存并重新打开原生交付文件。原件字节和批准方案保持不变。"""

from io import BytesIO
from typing import Any

from app.infrastructure.errors import DomainError

MARK = "OfficeEditProbe"


def require(condition: object) -> None:
    if not condition:
        raise DomainError(422, "原生文档修改后未通过重开验证，请检查文字、形状或图表")


def _presentation(content: bytes) -> dict:
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    def parts(doc: Any) -> tuple[list, list, list]:
        leaves = []

        def visit(shapes: Any) -> None:
            for shape in shapes:
                if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
                    visit(shape.shapes)
                else:
                    leaves.append(shape)

        for slide in doc.slides:
            visit(slide.shapes)
        return (
            [s for s in leaves if s.has_text_frame and s.text.strip()],
            [s.chart for s in leaves if s.has_chart],
            [s for s in leaves if s.shape_type == MSO_SHAPE_TYPE.FREEFORM],
        )

    doc = Presentation(BytesIO(content))
    texts, charts, paths = parts(doc)
    require(texts)
    texts[0].text = MARK
    if paths:
        paths[0].name = MARK
        paths[0].left += 12700
        moved = paths[0].left
    if charts:
        data = CategoryChartData()
        data.categories = ["A", "B"]
        data.add_series(MARK, (2, 7))
        charts[0].replace_data(data)
    probe = BytesIO()
    doc.save(probe)
    labels, plots, vectors = parts(Presentation(probe))
    require(
        any(t.text == MARK for t in labels)
        and len(plots) == len(charts)
        and len(vectors) == len(paths)
    )
    if paths:
        require(vectors[0].name == MARK and vectors[0].left == moved)
    if charts:
        require(tuple(plots[0].series[0].values) == (2, 7))
    return {
        "slides": len(doc.slides),
        "textFrames": len(texts),
        "charts": len(charts),
        "freeforms": len(paths),
    }


def _spreadsheet(content: bytes) -> dict:
    from openpyxl import load_workbook

    def charts(book: Any) -> list:
        return [chart for sheet in book for chart in sheet._charts]

    book = load_workbook(BytesIO(content), keep_links=False)
    plots = charts(book)
    # 用附加单元格检验编辑，避免覆盖原公式或模板的合并区域。
    book.worksheets[0].cell(1, book.worksheets[0].max_column + 1, MARK)
    if plots:
        plots[0].title = MARK
    probe = BytesIO()
    book.save(probe)
    book.close()
    check = load_workbook(probe, keep_links=False)
    try:
        require(check.worksheets[0][1][-1].value == MARK)
        after = charts(check)
        require(len(after) == len(plots))
        if plots:
            require(after[0].title.tx.rich.p[0].r[0].t == MARK)
        return {"sheets": len(check.worksheets), "charts": len(plots)}
    finally:
        check.close()


def _document(content: bytes) -> dict:
    from docx import Document

    doc = Document(BytesIO(content))
    target = next((p for p in doc.paragraphs if p.text.strip()), None)
    require(target)
    if target is not None:
        target.add_run(MARK)
    probe = BytesIO()
    doc.save(probe)
    check = Document(probe)
    require(any(MARK in p.text for p in check.paragraphs) and len(check.tables) == len(doc.tables))
    return {"paragraphs": len(doc.paragraphs), "tables": len(doc.tables)}


def check_editable(filename: str, content: bytes) -> dict:
    """不调用外部应用，不执行宏，不写回重存后丢失公式缓存的临时副本。"""
    checks = {"pptx": _presentation, "docx": _document, "xlsx": _spreadsheet}
    try:
        details = checks[filename.rsplit(".", 1)[-1].lower()](content)
    except DomainError:
        raise
    except Exception as exc:
        raise DomainError(422, "无法验证原生文件可编辑性，请检查方案") from exc
    return {"reopened": True, **details}
