"""单团临时收单参考应用。默认仅监听本机，数据与凭证存入指定私有 SQLite 文件。"""
import argparse
import getpass
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from functools import wraps
from io import BytesIO
from pathlib import Path
from threading import Lock

from flask import Flask, abort, g, redirect, render_template, request, send_file, session, url_for
from PIL import Image, ImageOps
from werkzeug.security import check_password_hash, generate_password_hash

from build_trial_workbench import grid, new_book
from schema import REVIEW, SNAPSHOT, amount, label

LIMIT = 3 * 1024 * 1024
MAX_BODY = LIMIT + 65536
MAX_ORDERS = 500
ORDER_FIELDS = SNAPSHOT + ["source", "evidence", "payment_status", "order_status", "note"]
FACTORY = ["order_id", "buyer_id", "item", "color", "size", "quantity", "shipping"]


def sanitize_image(upload):
    raw = upload.read(LIMIT + 1)
    if len(raw) > LIMIT:
        abort(413)
    try:
        with Image.open(BytesIO(raw), formats=["JPEG", "PNG"]) as im:
            if (upload.mimetype != Image.MIME.get(im.format) or im.width * im.height > 8_000_000
                    or getattr(im, "n_frames", 1) != 1):
                abort(415)
            im.verify()
        with Image.open(BytesIO(raw), formats=["JPEG", "PNG"]) as im:
            clean = ImageOps.exif_transpose(im).convert("RGB")
            clean.info.clear()
            clean.thumbnail((2000, 2000))
            buf = BytesIO()
            clean.save(buf, "JPEG", quality=88)
            if buf.tell() > LIMIT:
                abort(413)
            return buf.getvalue()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        abort(415)


def create_app(database, password, *, item="示例短袖", price="39.00", hours=24, host="127.0.0.1"):
    unit = amount(price)
    if (not unit or unit <= 0 or unit > Decimal("999999") or not 1 <= hours <= 168
            or len(password) < 16 or not item.strip() or len(item) > 80 or item.startswith("=")):
        raise ValueError("请检查价格、商品、时限或口令长度")
    local = host in {"127.0.0.1", "localhost"}
    if not local and not re.fullmatch(r"[A-Za-z0-9.-]+", host):
        raise ValueError("host 仅填经授权的 HTTPS 主机名")
    db = Path(database).resolve()
    db.parent.mkdir(exist_ok=True, parents=True, mode=0o700)
    if not db.exists():
        db.touch(mode=0o600, exist_ok=False)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.executescript("""
          CREATE TABLE IF NOT EXISTS campaign(id INTEGER PRIMARY KEY CHECK(id=1), title TEXT,
            cents INTEGER, expires INTEGER, closed INTEGER DEFAULT 0);
          CREATE TABLE IF NOT EXISTS orders(order_id TEXT PRIMARY KEY, buyer_id TEXT UNIQUE,
            buyer_name TEXT, color TEXT, size TEXT, quantity INTEGER, shipping TEXT,
            proof BLOB, created TEXT, tx TEXT UNIQUE, checked TEXT, sent INTEGER DEFAULT 0,
            nonce TEXT UNIQUE);
        """)
        conn.execute("INSERT OR IGNORE INTO campaign VALUES(1,?,?,?,0)",
                     (item, int(unit*100), int(time.time()+3600*hours)))
    app = Flask(__name__, static_folder=None)
    app.config.update(SECRET_KEY=secrets.token_bytes(32), SESSION_COOKIE_NAME="intake_session",
                      SESSION_COOKIE_SECURE=not local, SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE="Strict", TRUSTED_HOSTS=[host],
                      MAX_CONTENT_LENGTH=MAX_BODY, MAX_FORM_PARTS=12, MAX_FORM_MEMORY_SIZE=128*1024,
                      PERMANENT_SESSION_LIFETIME=timedelta(minutes=20))
    digest = generate_password_hash(password)
    sessions = {}
    attempts = {}
    gate = Lock()

    @app.before_request
    def prepare():
        g.db = sqlite3.connect(db, timeout=8)
        g.db.row_factory = sqlite3.Row
        g.c = g.db.execute("SELECT * FROM campaign WHERE id=1").fetchone()
        session.setdefault("csrf", secrets.token_urlsafe(24))
        if request.method == "POST":
            if not secrets.compare_digest(request.form.get("csrf", "").encode(), session["csrf"].encode()):
                abort(403)

    @app.teardown_request
    def release(_):
        if "db" in g:
            g.db.close()

    @app.after_request
    def protect(response):
        response.headers.update({"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                                 "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
                                 "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
                                                            "img-src 'self' data:; form-action 'self'; "
                                                            "frame-ancestors 'none'; base-uri 'none'"})
        return response

    def admin(fn):
        @wraps(fn)
        def protected(*args, **kw):
            if sessions.get(session.get("admin"), 0) <= time.time():
                abort(403)
            return fn(*args, **kw)
        return protected

    def page(view, **kw):
        return render_template("intake.html", view=view, c=g.c,
                               expires=datetime.fromtimestamp(g.c["expires"], timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
                               **kw)

    def open_for_orders():
        c = g.db.execute("SELECT * FROM campaign WHERE id=1").fetchone()
        if c["closed"] or time.time() >= c["expires"]:
            abort(410)
        if g.db.execute("SELECT COUNT(*) FROM orders").fetchone()[0] >= MAX_ORDERS:
            abort(409)

    def field(name, length):
        value = request.form.get(name, "").strip()
        if name == "shipping":
            value = " ".join(value.splitlines())
        if not value.strip() or len(value) > length or value.startswith("=") or re.search(r"[\x00-\x08\x0b-\x1f]", value):
            abort(400)
        return value

    @app.route("/", methods=["GET", "POST"])
    def submit():
        open_for_orders()
        if request.method == "GET":
            session["nonce"] = secrets.token_urlsafe(24)
            return page("form")
        if not session.get("nonce") or request.form.get("nonce") != session["nonce"]:
            abort(409)
        buyer = field("buyer_name", 32)
        shipping = field("shipping", 350)
        color, size, qty = field("color", 12), field("size", 5), field("quantity", 2)
        if color not in ("蓝", "白", "灰") or size not in ("S", "M", "L", "XL") or not re.fullmatch("[1-9]|10", qty):
            abort(400)
        files = request.files.getlist("proof")
        if len(files) != 1 or len(request.files) != 1:
            abort(400)
        proof = sanitize_image(files[0])
        oid = "O-" + secrets.token_hex(8)
        bid = "B-" + secrets.token_hex(8)
        try:
            with g.db:
                g.db.execute("BEGIN IMMEDIATE")
                open_for_orders()
                g.db.execute("""INSERT INTO orders(order_id,buyer_id,buyer_name,color,size,quantity,
                             shipping,proof,created,nonce) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                             (oid,bid,buyer,color,size,int(qty),shipping,proof,
                              datetime.now(timezone.utc).isoformat(timespec="seconds"),session["nonce"]))
        except sqlite3.IntegrityError:
            abort(409)
        session.pop("nonce", None)
        return page("done", oid=oid), 201

    @app.route("/login", methods=["GET","POST"])
    def login():
        if request.method == "GET":
            return page("login")
        now, ip = time.time(), request.remote_addr
        with gate:
            failures = [t for t in attempts.get(ip, []) if t > now-300]
            if len(failures) >= 5:
                abort(429)
            attempts[ip] = failures + [now]
        if not check_password_hash(digest, field("password", 256)):
            abort(403)
        session.clear()
        session.permanent = True
        session["admin"] = secrets.token_urlsafe(32)
        with gate:
            attempts.pop(ip, None)
            sessions.clear()
            sessions[session["admin"]] = now+1200
        return redirect(url_for("dashboard"), 303)

    @app.post("/logout")
    @admin
    def logout():
        sessions.pop(session["admin"], None)
        session.clear()
        return redirect(url_for("login"), 303)

    @app.post("/close")
    @admin
    def stop_intake():
        with g.db:
            g.db.execute("UPDATE campaign SET closed=1 WHERE id=1")
        return redirect(url_for("dashboard"), 303)

    def current():
        return [dict(r) | dict(item=g.c["title"], variant="", amount_due=f"{r['quantity']*g.c['cents']/100:.2f}",
                               source="临时收单", evidence="凭证-"+r["order_id"], payment_status="待核对",
                               order_status="已发工厂" if r["sent"] else "", note="")
                for r in g.db.execute("""SELECT order_id,buyer_id,buyer_name,color,size,quantity,
                         shipping,created,tx,checked,sent FROM orders ORDER BY rowid DESC""")]

    @app.get("/admin")
    @admin
    def dashboard():
        rows = current()
        return page("admin", orders=rows, closed=g.c["closed"] or time.time()>=g.c["expires"],
                    checked=sum(bool(r["tx"]) for r in rows))

    @app.get("/admin/proof/<oid>")
    @admin
    def attachment(oid):
        row = g.db.execute("SELECT proof FROM orders WHERE order_id=?", (oid,)).fetchone()
        if not row:
            abort(404)
        return send_file(BytesIO(row[0]), mimetype="image/jpeg", download_name="proof.jpeg", etag=False)

    @app.post("/admin/check/<oid>")
    @admin
    def check(oid):
        tx = field("tx", 64).upper()
        if not re.fullmatch("[A-Z0-9][A-Z0-9_-]*", tx) or request.form.get("verified") != "yes":
            abort(400)
        try:
            with g.db:
                g.db.execute("BEGIN IMMEDIATE")
                row = g.db.execute("SELECT quantity,tx FROM orders WHERE order_id=?", (oid,)).fetchone()
                if not row or row["tx"] or amount(field("actual", 16)) != Decimal(row["quantity"]*g.c["cents"])/100:
                    abort(409)
                g.db.execute("UPDATE orders SET tx=?,checked=? WHERE order_id=?",
                             (tx,datetime.now(timezone.utc).isoformat(timespec="seconds"),oid))
        except sqlite3.IntegrityError:
            abort(409)
        return redirect(url_for("dashboard"), 303)

    @app.post("/admin/sent/<oid>")
    @admin
    def mark_sent(oid):
        with g.db:
            if not g.db.execute("UPDATE orders SET sent=1 WHERE order_id=? AND tx IS NOT NULL AND sent=0",
                                (oid,)).rowcount:
                abort(409)
        return redirect(url_for("dashboard"), 303)

    @app.get("/admin/export/<kind>")
    @admin
    def export(kind):
        data = current()
        if kind == "pricing":
            title = "核价表"
            headers = [label(k) for k in ORDER_FIELDS] + ["单价","提交时间","核款结果","确认交易号","复核时间"]
            rows = [[r[k] for k in ORDER_FIELDS] + [g.c["cents"]/100,r["created"],
                     "人工已核款" if r["tx"] else "待核对",r["tx"],r["checked"]] for r in data]
        elif kind == "factory":
            title = "工厂单待核对"
            headers = [label(k) for k in FACTORY]
            rows = [[r[k] for k in FACTORY] for r in data if r["tx"] and not r["sent"]]
        elif kind == "review":
            title = "内部确认"
            headers = [label(k) for k in REVIEW]
            rows = [[r[k] for k in SNAPSHOT]+[r["tx"],"已核款" if r["tx"] else "","","",
                    "团长" if r["tx"] else ""] for r in data]
        else:
            abort(404)
        wb = new_book()
        grid(wb,title,headers,rows,True)
        buf = BytesIO()
        wb.save(buf)
        buf.seek(0)
        return send_file(buf, download_name=kind+".xlsx", as_attachment=True, etag=False,
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    @app.errorhandler(400)
    @app.errorhandler(403)
    @app.errorhandler(409)
    @app.errorhandler(410)
    @app.errorhandler(413)
    @app.errorhandler(415)
    @app.errorhandler(429)
    def error(e):
        if "c" not in g:
            return "请求无效", e.code
        return page("error", message={400:"请检查填写内容与凭证。",403:"权限不足或会话已过期。",
                    409:"重复操作、金额不符或已达到收单上限，请核查。",410:"本团已关闭收单。",
                    413:"文件或请求过大。",415:"请使用有效的单帧 PNG 或 JPEG。",429:"请稍后再试。"}[e.code]), e.code
    return app


def main():
    from waitress import serve
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--hours", type=int, default=24)
    parser.add_argument("--item",default="示例短袖")
    parser.add_argument("--price",default="39.00")
    parser.add_argument("--port",type=int,default=8765)
    parser.add_argument("--host-name",default="127.0.0.1",help="仅供授权 HTTPS 反向代理的主机名校验")
    args = parser.parse_args()
    password = os.environ.pop("INTAKE_ADMIN_SECRET", None) or getpass.getpass("请设置团长口令（至少 16 位，仅本次服务有效）")
    if password.strip()!=password or password.startswith("=") or len(password)>256:
        parser.error("请使用 16 至 256 位口令，避免首尾空格与等号开头")
    app = create_app(args.db,password,item=args.item,price=args.price,hours=args.hours,host=args.host_name)
    print(f"仅监听本机 127.0.0.1:{args.port}   团员入口 /   团长入口 /login",flush=True)
    serve(app,host="127.0.0.1",port=args.port,threads=4,max_request_body_size=MAX_BODY)


if __name__ == "__main__":
    main()
