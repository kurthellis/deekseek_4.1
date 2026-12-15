"""HTTP API + static UI (standard library only). Thin adapter: parses requests, calls the service layer
(writes) or queries (reads), and maps domain errors to HTTP status codes.

Writes are POST/PUT and accept an `Idempotency-Key` header; the UI generates one per form submission and
reuses it on retry, so a timed-out request can be resent safely."""
from __future__ import annotations

import json
import logging
import mimetypes
import os
import re
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import db, queries, seed
from .services import DomainError, Warehouse

APP_ID = "warehouse-001-opus"
MODEL = "Claude Opus 5.5"
ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
RESET_PHRASE = "RESET DEMO"
log = logging.getLogger("warehouse")


class App:
    def __init__(self, db_path: str, workspace: str, port: int):
        self.db_path = db_path
        self.workspace = workspace
        self.port = port
        self.wh = Warehouse(db_path)
        self.reset_lock = threading.Lock()
        if workspace == "demo" and seed.is_empty(self.wh):
            seed.seed(self.wh)

    def reset_demo(self, body):
        if self.workspace != "demo":
            raise DomainError("Reset is only available in the demo workspace; live data cannot be reset from the app", "forbidden", 403)
        if (body or {}).get("confirm") != RESET_PHRASE:
            raise DomainError(f'Type "{RESET_PHRASE}" to confirm the reset', "confirmation_required")
        with self.reset_lock:
            conn = db.connect(self.db_path)
            try:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    db.drop_all(conn)
                    for stmt in db._split(db.MIGRATIONS[1] + "\n" + db._append_only_triggers()):
                        conn.execute(stmt)
                    conn.execute(f"PRAGMA user_version = {db.SCHEMA_VERSION}")
                    conn.execute("COMMIT")
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise
            finally:
                conn.close()
            seed.seed(self.wh)
        return {"reset": True}


ROUTES = []


def route(method, pattern):
    def deco(fn):
        ROUTES.append((method, re.compile("^" + pattern + "$"), fn))
        return fn
    return deco


def _q(a, k):
    v = a.get(k)
    return v if v not in ("", None) else None


# ---- reads
route("GET", r"/api/identity")(lambda app, c, m, a, b, k: {
    "app": APP_ID, "title": "Warehouse-001 — Claude Opus", "model": MODEL, "root": ROOT.as_posix(),
    "workspace": app.workspace, "port": app.port, "schema_version": db.SCHEMA_VERSION})
route("GET", r"/api/summary")(lambda app, c, m, a, b, k: queries.summary(c))
route("GET", r"/api/products")(lambda app, c, m, a, b, k: queries.products(c, a.get("q", "")))
route("GET", r"/api/products/(\d+)")(lambda app, c, m, a, b, k: queries.product_detail(c, int(m[1])))
route("GET", r"/api/locations")(lambda app, c, m, a, b, k: queries.locations(c))
route("GET", r"/api/locations/(\d+)")(lambda app, c, m, a, b, k: queries.location_detail(c, int(m[1])))
route("GET", r"/api/stock")(lambda app, c, m, a, b, k: queries.stock_by_location(c, a.get("q", "")))
route("GET", r"/api/suppliers")(lambda app, c, m, a, b, k: queries.parties(c, "supplier"))
route("GET", r"/api/customers")(lambda app, c, m, a, b, k: queries.parties(c, "customer"))
route("GET", r"/api/purchase-orders")(lambda app, c, m, a, b, k: queries.purchase_orders(c, _q(a, "status"), _q(a, "q")))
route("GET", r"/api/purchase-orders/(\d+)")(lambda app, c, m, a, b, k: queries.po_detail(c, int(m[1])))
route("GET", r"/api/sales-orders")(lambda app, c, m, a, b, k: queries.sales_orders(c, _q(a, "status"), _q(a, "q")))
route("GET", r"/api/sales-orders/(\d+)")(lambda app, c, m, a, b, k: queries.so_detail(c, int(m[1])))
route("GET", r"/api/movements")(lambda app, c, m, a, b, k: queries.movements(
    c, product_id=_q(a, "product_id"), location_id=_q(a, "location_id"), kind=_q(a, "kind"), so_id=_q(a, "so_id"),
    po_id=_q(a, "po_id"), op_id=_q(a, "op_id"), q=_q(a, "q"), limit=int(a.get("limit") or 500)))
route("GET", r"/api/ops")(lambda app, c, m, a, b, k: queries.ops(c, int(a.get("limit") or 200), _q(a, "kind")))
route("GET", r"/api/ops/(\d+)")(lambda app, c, m, a, b, k: queries.op_detail(c, int(m[1])))
route("GET", r"/api/reconciliation")(lambda app, c, m, a, b, k: queries.reconciliation(c))

# ---- writes (all through the service layer)
W = lambda name: (lambda app, c, m, a, b, k: getattr(app.wh, name)(b, k))
WI = lambda name: (lambda app, c, m, a, b, k: getattr(app.wh, name)(int(m[1]), b, k))
route("POST", r"/api/products")(W("create_product"))
route("PUT", r"/api/products/(\d+)")(WI("update_product"))
route("POST", r"/api/locations")(W("create_location"))
route("POST", r"/api/suppliers")(lambda app, c, m, a, b, k: app.wh.create_party("supplier", b, k))
route("POST", r"/api/customers")(lambda app, c, m, a, b, k: app.wh.create_party("customer", b, k))
route("POST", r"/api/purchase-orders")(W("create_po"))
route("PUT", r"/api/purchase-orders/(\d+)")(WI("update_po"))
route("POST", r"/api/purchase-orders/(\d+)/issue")(WI("issue_po"))
route("POST", r"/api/purchase-orders/(\d+)/receive")(WI("receive_po"))
route("POST", r"/api/purchase-orders/(\d+)/close")(WI("close_po"))
route("POST", r"/api/sales-orders")(W("create_so"))
route("PUT", r"/api/sales-orders/(\d+)")(WI("update_so"))
route("POST", r"/api/sales-orders/(\d+)/confirm")(WI("confirm_so"))
route("POST", r"/api/sales-orders/(\d+)/allocate")(WI("allocate_so"))
route("POST", r"/api/sales-orders/(\d+)/release")(WI("release_so"))
route("POST", r"/api/sales-orders/(\d+)/ship")(WI("ship_so"))
route("POST", r"/api/sales-orders/(\d+)/cancel")(WI("cancel_so"))
route("POST", r"/api/returns")(W("post_return"))
route("POST", r"/api/transfers")(W("transfer"))
route("POST", r"/api/adjustments")(W("adjust"))
route("POST", r"/api/admin/reset")(lambda app, c, m, a, b, k: app.reset_demo(b))


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        server_version = "Warehouse001/1.0"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            log.info("%s %s", self.address_string(), fmt % args)

        def _send(self, status, body: bytes, ctype="application/json; charset=utf-8", extra=None):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, status, obj):
            self._send(status, json.dumps(obj, default=str).encode())

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def do_PUT(self):
            self._dispatch("PUT")

        def _dispatch(self, method):
            url = urlparse(self.path)
            args = {k: v[-1] for k, v in parse_qs(url.query).items()}
            path = url.path
            if method == "GET" and path.startswith("/api/export/"):
                return self._export(path[len("/api/export/"):].removesuffix(".csv"), args)
            if method == "GET" and not path.startswith("/api/"):
                return self._static(path)
            body = None
            if method in ("POST", "PUT"):
                if self.headers.get("Origin") and urlparse(self.headers["Origin"]).hostname not in ("127.0.0.1", "localhost"):
                    return self._json(403, {"error": "cross-origin writes are refused", "code": "forbidden"})
                n = int(self.headers.get("Content-Length") or 0)
                if n > 1_000_000:
                    return self._json(413, {"error": "request too large"})
                raw = self.rfile.read(n) if n else b"{}"
                try:
                    body = json.loads(raw or b"{}")
                except json.JSONDecodeError:
                    return self._json(400, {"error": "invalid JSON body", "code": "invalid"})
            key = self.headers.get("Idempotency-Key")
            for m_, rx, fn in ROUTES:
                if m_ != method:
                    continue
                mt = rx.match(path)
                if not mt:
                    continue
                conn = db.connect(app.db_path)
                try:
                    result = fn(app, conn, mt, args, body, key)
                    return self._json(200, result)
                except DomainError as e:
                    return self._json(e.status, {"error": str(e), "code": e.code})
                except Exception as e:  # unexpected: log with traceback, report without internals
                    log.error("unhandled error on %s %s: %s\n%s", method, path, e, traceback.format_exc())
                    return self._json(500, {"error": "Internal error; nothing was posted. See server log.", "code": "internal"})
                finally:
                    conn.close()
            return self._json(404, {"error": f"no route {method} {path}", "code": "not_found"})

        def _export(self, name, args):
            if name not in queries.EXPORTS:
                return self._json(404, {"error": "unknown export"})
            fn, cols = queries.EXPORTS[name]
            conn = db.connect(app.db_path)
            try:
                text = queries.to_csv(fn(conn, args), cols)
            finally:
                conn.close()
            self._send(200, text.encode("utf-8-sig"), "text/csv; charset=utf-8",
                       {"Content-Disposition": f'attachment; filename="warehouse-{name}.csv"'})

        def _static(self, path):
            rel = "index.html" if path in ("/", "") else path.lstrip("/")
            target = (WEB / rel).resolve()
            if WEB.resolve() not in target.parents or not target.is_file():
                target = WEB / "index.html"
            ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript",):
                ctype += "; charset=utf-8"
            self._send(200, target.read_bytes(), ctype)

    return Handler


def serve(db_path: str, workspace: str, host: str, port: int):
    app = App(db_path, workspace, port)
    httpd = ThreadingHTTPServer((host, port), make_handler(app))
    httpd.daemon_threads = True
    return app, httpd
