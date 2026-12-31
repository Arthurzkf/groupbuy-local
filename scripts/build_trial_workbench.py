"""离线开团工作台。输入均只读，输出必须使用新名称。"""
import argparse
import csv
import json
from collections import Counter, defaultdict
from pathlib import Path
from zipfile import BadZipFile

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from adapters import ADAPTERS, read_file
from schema import NEEDED, REVIEW, SNAPSHOT, convert, label
from workflow import reconcile

COLORS = {"灰": "DFE4EA", "绿": "CCF1E0", "黄": "FFF0BF", "红": "FFDAD9"}


def grid(book, name, headers, rows, draft=False):
    ws = book.create_sheet(name)
    ws.freeze_panes = "A2"
    if draft:
        ws.oddFooter.center.text = "仅供复核，请勿直接发送"
    for i, row in enumerate([headers, *rows], 1):
        for j, v in enumerate(row, 1):
            if isinstance(v, str) and len(v) > 32767:
                raise ValueError("超出 Excel 单元格长度，未截断数据")
            cell = ws.cell(i, j, v)
            if isinstance(v, str):
                cell.data_type = "s"
            if i == 1:
                cell.fill = PatternFill("solid", fgColor="184661")
                cell.font = Font(color="FFFFFF", bold=True)
                ws.column_dimensions[get_column_letter(j)].width = 38 if v in ("收货信息", "收货地址", "问题", "匹配依据", "数据质量") else 21
            elif j <= len(headers) and headers[j-1] == "机器初判" and v and v[0] in COLORS:
                cell.fill = PatternFill("solid", fgColor=COLORS[v[0]])
            elif j <= len(headers) and headers[j-1] == "数据质量" and v:
                cell.fill = PatternFill("solid", fgColor=COLORS["红"])
    ws.auto_filter.ref = ws.dimensions


def new_book():
    book = Workbook()
    book.remove(book.active)
    return book


def report(args):
    paths = {"orders": args.input, "review": args.review, "bill": args.bill, "returns": args.returns}
    inputs = [p.resolve() for p in paths.values() if p]
    if len(inputs) != len(set(inputs)):
        raise ValueError("订单、账单、内部确认和物流回传须使用独立文件")
    rules = json.loads(args.mapping.read_text(encoding="utf-8-sig")) if args.mapping else {}
    if not isinstance(rules, dict) or not set(rules).issubset(NEEDED):
        raise ValueError("字段映射应按 orders、bill、review、returns 分组")
    rows, tables, mapping = {}, {}, []
    for role, path in paths.items():
        if not path:
            rows[role] = []
            continue
        sheet = args.sheet if role == "orders" else getattr(args, role + "_sheet")
        tab = read_file(path, sheet, args.adapter if role == "orders" else "auto")
        tables[role] = tab
        rows[role], log = convert(tab, role, rules.get(role, {}))
        mapping.extend(log)

    results = reconcile(rows)
    destination = args.output
    if destination.suffix.lower() != ".xlsx":
        raise ValueError("输出应为新 .xlsx 文件")
    book = new_book()
    outputs = {destination: book}
    folder = destination.with_name(destination.stem + "_逐人回执")
    if folder.exists():
        raise ValueError("逐人回执目录已存在，请更换输出名")
    receipt_files = {}
    groups = defaultdict(list)
    for d in results:
        if d.receipt:
            groups[d.order["buyer_id"]].append([d.order["buyer_name"], d.tracking])
    for i, (buyer, items) in enumerate(groups.items(), 1):
        name = f"receipt-{i:04d}.xlsx"
        receipt_files[buyer] = name
        receipt = new_book()
        grid(receipt, "回执草稿", ["买家称呼", "快递单号"], items)
        outputs[folder / name] = receipt

    def separate(name, headers, data):
        other = new_book()
        grid(other, name, headers, data, True)
        outputs[destination.with_name(destination.stem + "_" + name + ".xlsx")] = other

    factory_keys = ["order_id", "buyer_id", "item", "variant", "color", "size", "quantity", "shipping"]
    separate("工厂单_待核对", list(map(label, factory_keys)),
             [[d.order[k] for k in factory_keys] for d in results if d.factory])
    separate("人工确认模板", list(map(label, REVIEW)),
             [[d.order[k] if k in SNAPSHOT else "" for k in REVIEW] for d in results])
    headers = ["源文件", "源工作表", "源记录", *map(label, SNAPSHOT), "渠道", "原收款状态", "原订单状态", "原付款凭证",
               "机器初判", "匹配依据", "核款结果", "复核人", "确认交易号", "物流定位", "处理", "回执文件", "数据质量"]
    values, exceptions = [], []
    for d in results:
        r = d.order
        stage = "逐人回执草稿" if d.receipt else "工厂待核对" if d.factory else "人工复核"
        values.append([*r.origin, *[r[k] for k in SNAPSHOT], r["source"], r["payment_status"], r["order_status"],
                       r["evidence"], d.suggestion, d.facts, "人工已核款" if d.paid else "待核对", d.reviewer,
                       d.transaction, d.tracking, stage, receipt_files.get(r["buyer_id"], "") if d.receipt else "",
                       "、".join(d.problems)])
        exceptions.extend([["orders", *r.origin, r["order_id"], msg] for msg in d.problems])
    counts = Counter(d.order["order_id"] for d in results)
    for role in ("bill", "returns", "review"):
        for r in rows[role]:
            if not r["order_id"] or counts[r["order_id"]] != 1:
                exceptions.append([role, *r.origin, r["order_id"], "未关联唯一订单，请人工检查"])
            for message in r.issues:
                exceptions.append([role, *r.origin, r["order_id"], message])
    grid(book, "订单表", headers, values)
    grid(book, "异常复核", ["角色", "源文件", "源工作表", "源记录", "订单号", "问题"], exceptions)
    grid(book, "字段映射", ["角色", "源文件", "源工作表", "原列", "标准字段", "结果"], mapping)
    grid(book, "物流核对", ["订单号", "买家编号", "定位运单", "回执状态", "问题"],
         [[d.order["order_id"], d.order["buyer_id"], d.tracking, "待逐人核查" if d.receipt else "暂缓",
           "、".join(d.problems)] for d in results])
    grid(book, "使用说明", ["阶段", "操作"], [
        ["内部", "仅团主使用本簿。机器初判和历史状态不能代替核款。原始页为选中表的文本快照。"],
        ["复核", "另存人工确认模板，逐笔核实后填交易号、核款确认、复核人。物流需另核快递单号与发货确认。"],
        ["重跑", "带原始输入、确认表、账单与回传，用新的输出名运行。检查异常与草稿，程序不发送。"]])
    for role, tab in tables.items():
        grid(book, "原始_" + role, ["源记录", *tab.headers],
             [[n, *["" if x is None else str(x) for x in cells]] for n, cells in tab.rows])
    if any(p.exists() for p in outputs):
        raise ValueError("已有同名输出，拒绝覆盖。请更换输出名")
    if args.output.resolve() in inputs:
        raise ValueError("拒绝覆盖输入")
    for path, workbook in outputs.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            workbook.save(stream)
    print(f"订单 {len(results)}，核款 {sum(d.paid for d in results)}，工厂草稿 {sum(d.factory for d in results)}，"
          f"回执 {len(groups)} 人 {sum(d.receipt for d in results)} 单，异常条目 {len(exceptions)}。仅供复核。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path("trial_workbench.xlsx"))
    parser.add_argument("--sheet")
    parser.add_argument("--mapping", type=Path, help="按输入角色配置原始表头到标准字段的 JSON 映射")
    parser.add_argument("--adapter", choices=["auto", *ADAPTERS], default="auto")
    for role in ("bill", "review", "returns"):
        parser.add_argument("--" + role, type=Path)
        parser.add_argument("--" + role + "-sheet")
    try:
        report(parser.parse_args())
    except (ValueError, OSError, csv.Error, BadZipFile) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
