"""仅在安装可选 Web 依赖后运行，虚构数据和本地 Flask 客户端。"""
from contextlib import closing
import io
import re
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    from intake import create_app, LIMIT
    from PIL import Image
    from werkzeug.test import stream_encode_multipart
    from werkzeug.datastructures import FileStorage
except ModuleNotFoundError as err:
    if err.name not in ("flask", "PIL"):
        raise
    raise unittest.SkipTest("本地文件模式未安装可选 Web 依赖")


def image():
    out = io.BytesIO()
    Image.new("RGB", (32, 32), "blue").save(out, "PNG")
    return out.getvalue()


class Intake(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.db = self.base / "demo.sqlite"
        self.secret = secrets.token_urlsafe(32)
        self.app = create_app(self.db, self.secret, host="localhost")
        self.app.testing = True
        self.guest = self.app.test_client()
        self.leader = self.app.test_client()
        self.leader.get("/login")
        self.assertEqual(self.post("/login", password=self.secret).status_code, 303)
        self.assertEqual(self.leader.get("/admin").status_code, 200)

    def post(self, path, **data):
        with self.leader.session_transaction() as session:
            data["csrf"] = session["csrf"]
        return self.leader.post(path, data=data)

    def submit(self, raw=None, mime="image/png", qty="2", name="虚构甲"):
        self.guest.get("/")
        with self.guest.session_transaction() as session:
            data = dict(csrf=session["csrf"],nonce=session["nonce"],buyer_name=name,
                        shipping="模拟甲站",color="蓝",size="M",quantity=qty,
                        proof=FileStorage(io.BytesIO(image() if raw is None else raw),"mock.png",content_type=mime))
        body, _, boundary = stream_encode_multipart(data, use_tempfile=False)
        with body, data["proof"].stream:
            return self.guest.post("/", data=body.read(), content_type="multipart/form-data; boundary="+boundary)

    def order(self, name="虚构甲"):
        response = self.submit(name=name)
        self.assertEqual(response.status_code,201)
        return re.search(r"O-[0-9a-f]{16}",response.text)[0]

    def check(self, oid, tx="DEMO-P1", actual="78"):
        return self.post("/admin/check/"+oid,tx=tx,actual=actual,verified="yes")

    def export(self, kind):
        resp = self.leader.get("/admin/export/"+kind)
        self.assertEqual(resp.status_code,200)
        path = self.base / (kind+".xlsx")
        path.write_bytes(resp.data)
        return list(load_workbook(path).active.values)

    def test_access_and_private_image(self):
        oid = self.order()
        self.assertNotIn("虚构甲",self.guest.get("/").text)
        for path in ["/admin","/admin/proof/"+oid,"/admin/export/pricing",
                     "/admin/export/factory","/admin/export/review"]:
            self.assertEqual(self.guest.get(path).status_code,403)
        r = self.leader.get("/admin/proof/"+oid)
        self.assertEqual(r.mimetype,"image/jpeg")
        self.assertEqual(Image.open(io.BytesIO(r.data)).size,(32,32))
        self.assertEqual(r.headers["Cache-Control"],"no-store")
        self.assertEqual(self.leader.post("/close").status_code,403)
        self.assertEqual(self.post("/logout").status_code,303)
        self.assertEqual(self.leader.get("/admin").status_code,403)

    def test_image_and_field_validation(self):
        self.assertEqual(self.submit(b"not an image").status_code,415)
        self.assertEqual(self.submit(mime="image/jpeg").status_code,415)
        self.assertEqual(self.submit(b"a"*(LIMIT+1)).status_code,413)
        self.assertEqual(self.submit(b"x"*(LIMIT+100000)).status_code,413)
        self.assertEqual(self.submit(qty="11").status_code,400)
        self.assertEqual(self.submit(name="=2+2").status_code,400)
        self.assertEqual(len(self.export("pricing")),1)

    def test_expiry_and_closing(self):
        self.order()
        self.assertEqual(self.post("/close").status_code,303)
        self.assertEqual(self.guest.get("/").status_code,410)
        self.assertEqual(len(self.export("pricing")),2)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE campaign SET closed=0,expires=1")
        self.assertEqual(self.guest.get("/").status_code,410)
        with self.guest.session_transaction() as s:
            csrf = s["csrf"]
        self.assertEqual(self.guest.post("/",data={"csrf": csrf}).status_code,410)

    def test_login_error_and_csrf(self):
        self.guest.get("/login")
        with self.guest.session_transaction() as s:
            csrf=s["csrf"]
        for i in range(5):
            self.assertEqual(self.guest.post("/login",data=dict(password="wrong",csrf=csrf)).status_code,403)
        self.assertEqual(self.guest.post("/login",data=dict(password="wrong",csrf=csrf)).status_code,429)
        self.assertEqual(self.guest.post("/close",data=dict(csrf=csrf)).status_code,403)
        self.assertEqual(self.leader.post("/admin/check/test",data={}).status_code,403)

    def test_price_factory_and_logistics(self):
        a,b=self.order(),self.order("虚构乙")
        self.assertEqual(len(self.export("factory")),1)
        self.assertEqual(self.check(a,actual="77").status_code,409)
        self.assertEqual(self.check(a).status_code,303)
        self.assertEqual(self.check(b).status_code,409)
        factory = self.export("factory")
        self.assertEqual(len(factory),2)
        self.assertEqual(factory[0],("订单号","买家编号","商品","颜色","尺码","数量","收货信息"))
        self.assertEqual(factory[1][0],a)
        self.assertEqual(self.post("/admin/sent/"+a).status_code,303)
        self.assertEqual(len(self.export("factory")),1)
        prices=self.export("pricing")
        self.assertEqual(len(prices),3)
        self.assertEqual([r[-3] for r in prices[1:]],["待核对","人工已核款"])
        self.export("review")
        review=self.base/"review.xlsx"
        book=load_workbook(review)
        book.active["M3"]="DEMO-T1"
        book.active["N3"]="已核发货"
        book.save(review)
        returns=self.base/"ship.csv"
        returns.write_text(f"订单号,买家编号,快递单号\n{a},{factory[1][1]},DEMO-T1\n",encoding="utf-8")
        cmd=[sys.executable,"-B","-X","utf8",ROOT/"scripts/build_trial_workbench.py",
             "--input",self.base/"pricing.xlsx","--review",review,"--returns",returns,
             "--output",self.base/"final.xlsx"]
        subprocess.run(cmd,capture_output=True,check=True)
        receipt=self.base/"final_逐人回执/receipt-0001.xlsx"
        self.assertEqual(list(load_workbook(receipt).active.values),[("买家称呼","快递单号"),("虚构甲","DEMO-T1")])
