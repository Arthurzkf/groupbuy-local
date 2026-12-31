"""只读核对。所有关键字段来自明确的输入角色，禁止按行号、姓名或地址猜单。"""
import re
from collections import Counter, defaultdict
from dataclasses import dataclass

from schema import SNAPSHOT, Row, amount, normalize


def group(rows, key):
    index = defaultdict(list)
    for row in rows:
        if row[key]:
            index[row[key]].append(row)
    return index


def unique(rows):
    return rows[0] if len(rows) == 1 else None


def problem(row):
    words = " ".join(row[k] for k in ("payment_status", "order_status", "note", "shipping"))
    return any(t in words for t in ("取消", "退款", "退回", "退货", "争议", "异常", "改地址", "重复", "缺货"))


@dataclass
class Decision:
    order: Row
    suggestion: str
    facts: str
    paid: bool
    tracking: str
    factory: bool
    receipt: bool
    problems: list[str]
    reviewer: str
    transaction: str


def reconcile(data):
    orders = data["orders"]
    indexes = {role: group(rows, "order_id") for role, rows in data.items()}
    ids = indexes["orders"]
    tx = defaultdict(set)
    tracks = defaultdict(set)
    names = defaultdict(set)
    for r in orders:
        names[r["buyer_id"]].add(r["buyer_name"])
    for role, rows in data.items():
        for r in rows:
            if role in ("bill", "review", "orders") and r["transaction_id"]:
                tx[normalize(r["transaction_id"])].add(r["order_id"])
            if r["tracking"]:
                tracks[normalize(r["tracking"])].add(r["order_id"])
    repeated = {role: Counter(normalize(r[key]) for r in data[role] if r[key])
                for role, key in [("returns", "tracking"), ("bill", "transaction_id"),
                                  ("review", "transaction_id")]}
    unlinked = {s["buyer_id"] for s in data["returns"] if
                len(ids.get(s["order_id"], [])) != 1 or ids[s["order_id"]][0]["buyer_id"] != s["buyer_id"]}
    results = []
    for r in orders:
        oid, bid = r["order_id"], r["buyer_id"]
        evidence, holds = [], list(r.issues)
        bills, checks, returns = [indexes[k].get(oid, []) for k in ("bill", "review", "returns")]
        b, c, t = map(unique, (bills, checks, returns))
        if not oid or len(ids.get(oid, [])) != 1:
            holds.append("订单号缺失或重复")
        if not bid or not r["buyer_name"] or len(names[bid]) != 1:
            holds.append("买家编号或称呼缺失、同编号称呼冲突")
        if not r["item"] or not r["shipping"] or not re.fullmatch("[1-9][0-9]*", r["quantity"]):
            holds.append("商品、地址缺失或数量无效")
        if problem(r):
            holds.append("退改或其他异常")
        if r["payment_status"] not in ("", "待核对", "已收款", "已付款", "已支付", "交易成功"):
            holds.append("原收款状态待人工处理")
        if r["order_status"] not in ("", "待核对", "已付款", "待发货", "未发货", "已发货", "已签收", "已回传", "已发工厂"):
            holds.append("原订单状态待人工处理")
        due = amount(r["amount_due"])
        if due is None or due <= 0:
            holds.append("应收缺失或无效")
        if r["paid_amount"] and amount(r["paid_amount"]) != due:
            holds.append("原表实收冲突")
        if not bills and data["bill"]:
            holds.append("所给账单中无记录")
        if len(bills) > 1:
            holds.append("同单多笔账单")
        if b:
            evidence.append("账单记录 " + str(b.origin[2]))
            if b.issues or problem(b) or b["payment_status"] not in {"交易成功", "已收款", "已付款"}:
                holds.append("账单格式、状态或退改异常")
            if not b["transaction_id"] or amount(b["paid_amount"]) != due:
                holds.append("账单金额冲突或缺交易号")
            if any(b[k] and r[k] != b[k] for k in ("buyer_id", "buyer_name")):
                holds.append("账单买家冲突")
            if any(b[k] and r[k] and b[k] != r[k] for k in ("payer", "paid_at", "method")):
                holds.append("时间、付款人或方式冲突")
        transactions = {x["transaction_id"] for x in (r, b, c) if x and x["transaction_id"]}
        if len(transactions) > 1 or any(len(tx[normalize(ref)]) != 1 or any(
                repeated[role][normalize(ref)] > 1 for role in ("bill", "review")) for ref in transactions):
            holds.append("交易号冲突或复用")
        if any(k in r["note"] for k in ("待退款", "未付", "未收款")):
            holds.append("备注提示未付或退款")
        if len(checks) > 1:
            holds.append("重复确认")
        if c and (c.issues or problem(c) or any(c[k] != r[k] for k in SNAPSHOT)):
            holds.append("确认表内容与当前订单不符或异常")
        if c and c["pay_check"] not in ("", "已核款"):
            holds.append("核款决定未通过")
        approved = bool(c and c["pay_check"] == "已核款" and c["reviewer"] and c["transaction_id"])
        paid = approved and not holds
        suggestion = ("灰·异常待复核" if holds else "绿·疑似匹配" if b else "黄·待核对")
        if any("金额冲突" in s or "无记录" in s for s in holds):
            suggestion = "红·账单不符"
        if not approved:
            holds.append("未取得独立核款确认")
        if c:
            evidence.append("确认记录 " + str(c.origin[2]))
        tracking = ""
        if len(returns) > 1:
            holds.append("同单多条回传")
        if t:
            evidence.append("回传记录 " + str(t.origin[2]))
            number = t["tracking"]
            if t.issues or problem(t) or not bid or t["buyer_id"] != bid or (
                    t["buyer_name"] and t["buyer_name"] != r["buyer_name"]):
                holds.append("回传身份、格式或状态冲突")
            elif not re.fullmatch("[A-Za-z0-9][A-Za-z0-9-]*", number) or (
                    repeated["returns"][normalize(number)] != 1 or len(tracks[normalize(number)]) != 1):
                holds.append("运单无效或重复")
            elif (r["tracking"] and r["tracking"] != number) or (c and c["tracking"] and c["tracking"] != number):
                holds.append("运单与底表或确认不符")
            elif oid and len(ids.get(oid, [])) == 1 and len(names[bid]) == 1 and not r.issues:
                tracking = number
        if bid in unlinked or "" in unlinked:
            holds.append("存在无法确定归属的回传，需人工排查")
        if r["tracking"] and not t:
            holds.append("原运单待复核，缺回传")
        if c and (c["tracking"] or c["ship_check"]) and not t:
            holds.append("缺少独立回传")
        if t and (not c or c["ship_check"] != "已核发货" or c["tracking"] != tracking):
            holds.append("未取得同一运单发货确认")
        if t and r["order_status"] in ("待发货", "未发货"):
            holds.append("原表未发货与回传冲突")
        if t and t["order_status"] not in ("", "已发货", "已签收", "已回传"):
            holds.append("回传发货状态待复核")
        dispatched = r["order_status"] in ("已发货", "已签收", "已发工厂", "已回传")
        if dispatched and not t:
            holds.append("已进入履约，勿重复发厂")
        receipt = bool(paid and tracking and not holds)
        factory = bool(paid and not holds and not returns and not dispatched)
        results.append(Decision(r, suggestion, "、".join(evidence) or "无独立记录", paid, tracking,
                                factory, receipt, holds, c["reviewer"] if c else "",
                                c["transaction_id"] if c else ""))
    return results
