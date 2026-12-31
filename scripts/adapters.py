"""本地文件适配器。自定义实现只产生表格和来源，不能写入确认状态。"""
import csv
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from openpyxl import load_workbook


@dataclass(frozen=True)
class Table:
    source: str
    sheet: str
    headers: tuple[str, ...]
    rows: list[tuple[int, tuple[object, ...]]]


class Adapter(Protocol):
    def read(self, path: Path, sheet: str | None = None) -> Table: ...


def table(path, sheet, values):
    items = [(i, tuple(r)) for i, r in enumerate(values, 1)
             if any(v is not None and str(v).strip() for v in r)]
    if len(items) < 2:
        raise ValueError(f"{path.name} 缺少表头或数据")
    header = tuple("" if x is None else str(x) for x in items[0][1])
    data = []
    for number, row in items[1:]:
        if len(row) > len(header):
            raise ValueError(f"{path.name} 第 {number} 行超出表头，检查列数或引号")
        data.append((number, row + (None,) * (len(header) - len(row))))
    return Table(path.name, sheet, header, data)


class CSVAdapter:
    def read(self, path, sheet=None):
        if sheet not in (None, "CSV"):
            raise ValueError("CSV 只有 CSV 页")
        with path.open(encoding="utf-8-sig", newline="") as stream:
            return table(path, "CSV", csv.reader(stream, strict=True))


class ExcelAdapter:
    def read(self, path, sheet=None):
        wb = load_workbook(path, read_only=True, data_only=False, keep_links=False)
        try:
            if sheet is None and len(wb.sheetnames) == 1:
                sheet = wb.sheetnames[0]
            if sheet not in wb.sheetnames:
                raise ValueError(f"{path.name} 请明确指定工作表，候选 {wb.sheetnames}")
            return table(path, sheet, wb[sheet].values)
        finally:
            wb.close()


ADAPTERS: dict[str, Adapter] = {"csv": CSVAdapter(), "xlsx": ExcelAdapter()}


def read_file(path, sheet=None, adapter="auto"):
    key = path.suffix.lower()[1:] if adapter == "auto" else adapter
    if key not in ADAPTERS:
        raise ValueError("未知格式，请使用 UTF-8 CSV、XLSX 或注册本地适配器")
    return ADAPTERS[key].read(path, sheet)
