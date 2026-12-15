"""将可证明同源的分组求和编译为原生引用。不能证明一致时保留原有受限运算结果。"""

from openpyxl.utils import get_column_letter, quote_sheetname
from openpyxl.worksheet.worksheet import Worksheet

from toolkits.office.contracts import Cell
from toolkits.office.spreadsheet_values import Table


def link_sums(
    generated: list[tuple[Worksheet, Table]],
    definitions: list[dict],
    expected: dict[str, dict[str, Cell]],
) -> None:
    """仅链接明确引用的输出表或唯一同源明细，写入后还须与独立计算结果逐单元格核对。"""
    for index, (sheet, table) in enumerate(generated):
        ops = definitions[index].get("operations", [])
        if not ops or ops[0]["type"] != "group" or any(op["type"] != "formula" for op in ops[1:]):
            continue
        source = definitions[index]["source"]
        choices = [
            pair
            for i, pair in enumerate(generated[:index])
            if source == "output:" + pair[0].title
            or (
                source == definitions[i]["source"]
                and all(op["type"] == "formula" for op in definitions[i].get("operations", []))
            )
        ]
        if len(choices) != 1:
            continue
        detail, raw = choices[0]
        by = ops[0]["by"]
        # Excel 条件匹配忽略大小写，数字文本、通配符、空值及比较符的语义也可能不同。
        if len(by) != 1 or not raw.rows or len(raw.rows) * len(table.rows) > 100000:
            continue
        key = by[0]
        key_index = raw.column(key)
        labels = {row[key_index] for row in raw.rows}
        if any(
            not isinstance(label, str)
            or not label.strip()
            or label != label.strip()
            or not label[0].isalpha()
            or len(label) > 150
            or any(ch in label for ch in "*?~")
            for label in labels
        ):
            continue
        if len({str(label).casefold() for label in labels}) != len(labels):
            continue

        def span(column: str, src: Table = raw, name: str = detail.title) -> str:
            col = get_column_letter(src.column(column) + 1)
            return f"{quote_sheetname(name)}!${col}$2:${col}${len(src.rows) + 1}"

        criterion = get_column_letter(table.column(key) + 1)
        for group in ops[0]["aggregates"]:
            if group["operation"] != "sum":
                continue
            value_col = raw.column(group["column"])
            if any(
                row[value_col] is None or isinstance(row[value_col], (bool, str))
                for row in raw.rows
            ):
                continue
            dest = table.column(group["as"])
            for number, row in enumerate(table.rows, 2):
                cell = sheet.cell(number, dest + 1)
                cell.value = f"=SUMIF({span(key)},{criterion}{number},{span(group['column'])})"
                expected[sheet.title][cell.coordinate] = row[dest]
