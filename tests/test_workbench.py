"""所有端到端测试通过 README 所列命令入口执行。"""
import csv
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook, load_workbook

ROOT = Path(__file__).resolve().parents[1]
EX = ROOT / "examples"
CLI = ROOT / "scripts" / "build_trial_workbench.py"
sys.path.insert(0, str(CLI.parent))


def read_rows(path, sheet="订单表"):
    wb = load_workbook(path)
    header, *rows = wb[sheet].values
    return [dict(zip(header, r)) for r in rows]


class LocalFiles(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.files = {role: EX / (role + ".csv") for role in ("orders", "bill", "review", "returns")}

    def edit(self, role, operation):
        with self.files[role].open(encoding="utf-8", newline="") as stream:
            data = list(csv.reader(stream))
        operation(data)
        path = self.base / (role + ".csv")
        with path.open("w", encoding="utf-8", newline="") as stream:
            csv.writer(stream).writerows(data)
        self.files[role] = path

    def call(self, *extra, stem="run", roles=("bill", "review", "returns"), fail=False):
        self.out = self.base / (stem + ".xlsx")
        cmd = [sys.executable, "-B", "-X", "utf8", CLI, "--input", self.files["orders"],
               "--mapping", EX / "mapping.json", "--output", self.out]
        for role in roles:
            cmd.extend(["--" + role, self.files[role]])
        sources = {p: p.read_bytes() for p in self.files.values()}
        run = subprocess.run([*cmd, *extra], capture_output=True, encoding="utf-8")
        self.assertEqual(run.returncode == 0, not fail, run.stderr)
        for p, data in sources.items():
            self.assertEqual(p.read_bytes(), data)
        if fail:
            return run.stderr
        return read_rows(self.out)

    def test_sample_and_individual_receipts(self):
        rows = self.call()
        self.assertEqual(len(rows), 6)
        self.assertEqual([r["核款结果"] for r in rows].count("人工已核款"), 4)
        self.assertEqual([r["物流定位"] for r in rows], ["DEMO-T1", None, "DEMO-T3", None, None, "DEMO-T6"])
        folder = self.base / "run_逐人回执"
        self.assertEqual(len(list(folder.glob("*.xlsx"))), 2)
        self.assertEqual(rows[0]["回执文件"], rows[2]["回执文件"])
        self.assertNotEqual(rows[0]["回执文件"], rows[5]["回执文件"])
        receipt = load_workbook(folder / rows[0]["回执文件"])
        self.assertEqual(receipt.sheetnames, ["回执草稿"])
        self.assertEqual(list(receipt.active.values),
                         [("买家称呼", "快递单号"), ("样例甲", "DEMO-T1"), ("样例甲", "DEMO-T3")])
        factory = load_workbook(self.base / "run_工厂单_待核对.xlsx")
        self.assertEqual(factory.sheetnames, ["工厂单_待核对"])
        self.assertEqual(list(factory.active.values)[0], ("订单号","买家编号","商品","规格","颜色","尺码","数量","收货信息"))
        self.assertEqual([r[0] for r in list(factory.active.values)[1:]], ["A-02"])
        self.assertEqual(rows[3]["核款结果"], "待核对")
        self.assertIn("金额冲突", rows[4]["数据质量"])

    def test_import_only_no_implied_payment(self):
        self.edit("orders", lambda a: a[1].__setitem__(10, "是否已付款"))
        rows = self.call(roles=())
        self.assertTrue(all(r["核款结果"] == "待核对" for r in rows))
        self.assertFalse((self.base / "run_逐人回执").exists())
        self.assertEqual(load_workbook(self.base / "run_工厂单_待核对.xlsx").active.max_row, 1)

    def test_bill_never_confirms(self):
        r = self.call(roles=("bill", "returns"))[0]
        self.assertTrue(r["机器初判"].startswith("绿"))
        self.assertEqual(r["核款结果"], "待核对")
        self.assertIsNone(r["回执文件"])

    def test_duplicate_orders(self):
        self.edit("orders", lambda a: a.append(a[1][:]))
        rows = self.call()
        self.assertEqual(len(rows), 7)
        for r in (rows[0], rows[-1]):
            self.assertIn("重复", r["数据质量"])
            self.assertIsNone(r["物流定位"])
            self.assertIsNone(r["回执文件"])

    def test_duplicate_transaction(self):
        self.edit("bill", lambda a: a[2].__setitem__(3, "DEMO-P1"))
        self.assertTrue(all(r["核款结果"] == "待核对" for r in self.call()[:2]))

    def test_conflicting_buyer_and_unlinked(self):
        self.edit("returns", lambda a: a[3].__setitem__(1, "B-乙"))
        self.edit("returns", lambda a: a.append(["X", "B-丙", "DEMO-X"]))
        rows = self.call()
        self.assertIsNone(rows[0]["物流定位"])
        self.assertEqual(rows[1]["处理"], "人工复核")
        self.assertTrue(any(r["订单号"] == "X" for r in read_rows(self.out, "异常复核")))

    def test_repeated_tracking(self):
        self.edit("returns", lambda a: a[1].__setitem__(2, "demo-t1"))
        rows = self.call()
        self.assertIsNone(rows[0]["回执文件"])
        self.assertIsNone(rows[5]["回执文件"])

    def test_repeated_review_and_stale_shipping(self):
        self.edit("review", lambda a: a.append(a[1][:]))
        self.edit("orders", lambda a: a[2].__setitem__(8, "变更地点"))
        rows = self.call()
        self.assertTrue(all(r["核款结果"] == "待核对" for r in rows[:2]))

    def test_ship_confirmation_bound_to_tracking(self):
        self.edit("review", lambda a: a[3].__setitem__(13, ""))
        self.edit("review", lambda a: a[1].__setitem__(12, "OTHER"))
        rows = self.call()
        self.assertIsNone(rows[0]["回执文件"])
        self.assertIsNone(rows[2]["回执文件"])

    def test_formula_and_duplicate_fields(self):
        self.edit("orders", lambda a: a[0].extend(["其他", "买家编号"]))
        self.edit("orders", lambda a: a[1].extend(["=2+2", "B-X"]))
        r = self.call()[0]
        self.assertIn("重复列", r["数据质量"])
        self.assertEqual(r["核款结果"], "待核对")
        original = load_workbook(self.out)["原始_orders"]
        self.assertEqual(original.cell(2, 15).data_type, "s")
        self.assertEqual(original.cell(2, 15).value, "=2+2")

    def test_refund_and_invalid_quantity(self):
        self.edit("orders", lambda a: a[1].__setitem__(10, "待退款"))
        self.edit("orders", lambda a: a[2].__setitem__(7, "0"))
        self.assertTrue(all(r["核款结果"] == "待核对" for r in self.call()[:2]))

    def test_overwrite_and_separation(self):
        self.call()
        original = self.out.read_bytes()
        self.assertIn("已存在", self.call(fail=True))
        self.assertEqual(self.out.read_bytes(), original)
        self.files["review"] = self.files["orders"]
        self.assertIn("独立文件", self.call(fail=True, stem="conflict"))

    def test_excel_all_roles_and_provenance(self):
        for k, path in self.files.items():
            wb = Workbook()
            wb.active.title = "数据"
            with path.open(encoding="utf-8", newline="") as f:
                for row in csv.reader(f):
                    wb.active.append(row)
            if k == "orders":
                wb.create_sheet("说明").append(["其他页"])
            self.files[k] = self.base / (k + ".xlsx")
            wb.save(self.files[k])
        self.assertIn("工作表", self.call(fail=True))
        row = self.call("--sheet", "数据", "--adapter", "xlsx")[0]
        self.assertEqual((row["源文件"], row["源工作表"], row["源记录"]), ("orders.xlsx", "数据", 2))
        self.assertEqual(row["物流定位"], "DEMO-T1")

    def test_excel_template_round_trip(self):
        self.call(roles=(), stem="start")
        wb = load_workbook(self.base / "start_人工确认模板.xlsx")
        sheet = wb.active
        self.assertIsNone(sheet["L3"].value)
        sheet["K3"], sheet["L3"], sheet["O3"] = "DEMO-P2", "已核款", "虚构复核"
        self.files["review"] = self.base / "edited.xlsx"
        wb.save(self.files["review"])
        rows = self.call(roles=("review",))
        self.assertEqual(rows[1]["处理"], "工厂待核对")
        self.assertEqual(sum(r["核款结果"] == "人工已核款" for r in rows), 1)

    def test_replaceable_adapter(self):
        from adapters import ADAPTERS, Table, read_file
        from schema import convert
        from workflow import reconcile
        class Memory:
            def read(self, path, sheet=None):
                return Table("virtual", "sample", ("order_id", "buyer_id", "payment_status"),
                             [(2, ("X", "001", "已付款"))])
        ADAPTERS["memory"] = Memory()
        try:
            rows, _ = convert(read_file(Path("test.memory")), "orders", {})
            self.assertEqual(rows[0]["buyer_id"], "001")
            result = reconcile(dict(orders=rows, review=[], bill=[], returns=[]))
            self.assertFalse(result[0].paid)
        finally:
            del ADAPTERS["memory"]
