"""统一订单 schema v1。只对表头做兼容归一化，不模糊合并标识符。"""
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal

from adapters import Table

# 每个字段的首个名称用于表格展示。标准英文名也可直接用作表头。
FIELDS = {
    "order_id": ["订单号", "订单编号", "接龙号", "订单号/接龙号"],
    "buyer_id": ["买家编号", "客户编号", "买家ID", "顾客编号"],
    "buyer_name": ["买家称呼", "买家昵称", "客户昵称", "昵称"],
    "item": ["商品", "款号/商品", "货号", "商品名称"],
    "variant": ["规格", "商品规格"],
    "color": ["颜色"], "size": ["尺码"],
    "quantity": ["数量", "件数"],
    "shipping": ["收货信息", "收货信息（整段粘贴）", "收货地址"],
    "recipient": ["收货人", "收件人"], "phone": ["手机号", "收货电话"],
    "region": ["省市区"], "address": ["详细地址"],
    "amount_due": ["应收金额", "应收"], "paid_amount": ["已收金额", "实收金额", "实收"],
    "payment_status": ["收款状态", "付款状态", "支付状态"],
    "order_status": ["订单状态", "发货状态"], "evidence": ["付款凭证", "付款截图"],
    "method": ["付款方式"], "payer": ["付款人姓名/转账备注", "付款人"],
    "paid_at": ["付款时间"], "transaction_id": ["交易号", "交易流水号"],
    "tracking": ["快递单号", "运单号", "物流单号"], "carrier": ["承运商", "快递公司"],
    "source": ["来源", "渠道"], "note": ["备注", "额外备注", "异常/备注"],
    "pay_check": ["核款确认"], "ship_check": ["发货确认"], "reviewer": ["复核人"],
}
SNAPSHOT = ["order_id", "buyer_id", "buyer_name", "item", "variant", "color", "size",
            "quantity", "shipping", "amount_due"]
REVIEW = SNAPSHOT + ["transaction_id", "pay_check", "tracking", "ship_check", "reviewer"]
NEEDED = {
    "orders": ["order_id", "buyer_id"],
    "bill": ["order_id", "transaction_id", "paid_amount", "payment_status"],
    "returns": ["order_id", "buyer_id", "tracking"],
    "review": REVIEW,
}
IDENTIFIERS = {"order_id", "buyer_id", "transaction_id", "tracking", "phone"}


def text(value):
    return "" if value is None else str(value).strip()


def normalize(s):
    return "".join(unicodedata.normalize("NFKC", s).split()).casefold()


def amount(x):
    v = unicodedata.normalize("NFKC", x).removeprefix("¥").removesuffix("元").strip()
    if re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]{1,2})?", v):
        return Decimal(v.replace(",", ""))


def label(key):
    return FIELDS[key][0]


@dataclass
class Row:
    values: dict[str, str]
    origin: tuple[str, str, int]
    issues: list[str]

    def __getitem__(self, key):
        return self.values[key]


def convert(table: Table, role: str, custom: dict):
    lookup = {normalize(a): k for k, names in FIELDS.items() for a in [k, *names]}
    if not isinstance(custom, dict) or any(k not in table.headers or v not in FIELDS for k, v in custom.items()):
        raise ValueError(f"{role} 映射须为实际原列名到标准字段的字典")
    cols = [custom.get(h, lookup.get(normalize(h))) for h in table.headers]
    counts = Counter(cols)
    missing = [k for k in NEEDED[role] if not counts[k]]
    if missing:
        raise ValueError(f"{role} 缺少表头 {missing}，请检查映射")
    mapping = [[role, table.source, table.sheet, h, key or "",
                "未映射" if not key else "重复，待核" if counts[key] > 1 else "已映射"]
               for h, key in zip(table.headers, cols)]
    rows = []
    for number, cells in table.rows:
        values = dict.fromkeys(FIELDS, "")
        issues = []
        for field, cell in zip(cols, cells):
            if not field:
                continue
            if counts[field] > 1:
                if "重复列 " + field not in issues:
                    issues.append("重复列 " + field)
                continue
            value = text(cell)
            if field in IDENTIFIERS and value:
                if not isinstance(cell, str) or value in {"无", "-", "未知", "暂无"} or re.search(r"\s", value):
                    issues.append(label(field) + "须用有效文本")
            if value.startswith("="):
                issues.append("公式须转为核实过的值")
            values[field] = value
        if not values["shipping"] and all(values[k] for k in ("recipient", "phone", "region", "address")):
            values["shipping"] = " ".join(values[k] for k in ("recipient", "phone", "region", "address"))
        rows.append(Row(values, (table.source, table.sheet, number), issues))
    return rows, mapping
