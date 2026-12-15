"""Loopback HTTP API and static files. No business rules live here."""
import json
import logging
import os
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import APP_ID, APP_TITLE, queries, reconcile
from .commands import execute
from .common import DomainError
from .db import migrate, read_snapshot
from .seed import seed

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
STATIC = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
          "/style.css": ("style.css", "text/css")}
WORKSPACES = ("demo", "live")
RESET_PHRASE = "RESET DEMO"
log = logging.getLogger("warehouse")


class Workspaces:
    """Two separate database files. Only the demo one can ever be reset."""

    def __init__(self, data_dir):
        self.data_dir = Path(data_dir)
        self.lock = threading.RLock()
        for name in WORKSPACES:
            migrate(self.path(name))
        seed(self.path("demo"))

    def path(self, name):
        if name not in WORKSPACES:
            raise DomainError("Unknown workspace.")
        return self.data_dir / f"{name}.db"

    def reset_demo(self, phrase):
        if phrase != RESET_PHRASE:
            raise DomainError(f"Type {RESET_PHRASE} to confirm.")
        with self.lock:
            # Build the replacement aside, then copy it in with SQLite's backup API, which
            # is safe even while other connections have the demo database open.
            import sqlite3
            fresh = self.data_dir / "demo-new.db"
            for suffix in ("", "-wal", "-shm"):
                Path(f"{fresh}{suffix}").unlink(missing_ok=True)
            migrate(fresh)
            seed(fresh)
            source = sqlite3.connect(fresh)
            target = sqlite3.connect(self.path("demo"), timeout=15)
            previous = sqlite3.connect(self.data_dir / "demo-before-reset.db")
            try:
                target.backup(previous)
                source.backup(target)
            finally:
                source.close(), target.close(), previous.close()
            fresh.unlink(missing_ok=True)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows SO_REUSEADDR lets a second process steal a listening port.
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def __init__(self, address, data_dir):
        self.workspaces = Workspaces(data_dir)
        super().__init__(address, Handler)


class Handler(BaseHTTPRequestHandler):
    server_version = "Warehouse"
    timeout = 30  # a stalled client cannot hold a worker thread for ever

    def log_message(self, fmt, *args):
        log.info("%s %s", self.address_string(), fmt % args)

    def _send(self, status, body, content_type="application/json", extra=None):
        data = body if isinstance(body, bytes) else (
            body if isinstance(body, str) else json.dumps(body)).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _local(self):
        # Refuses DNS-rebinding: only loopback host names are served.
        port = self.server.server_address[1]
        return self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def _guard(self, fn):
        try:
            if not self._local():
                return self._send(403, {"error": "Use the local address."})
            fn()
        except DomainError as e:
            self._send(e.status, {"error": str(e)})
        except Exception:
            log.exception("request failed")
            self._send(500, {"error": "Unexpected server error; nothing was saved. See logs/warehouse.log."})

    def do_GET(self):
        self._guard(self._get)

    def do_POST(self):
        self._guard(self._post)

    def _get(self):
        url = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path in STATIC:
            name, kind = STATIC[url.path]
            return self._send(200, (WEB / name).read_bytes(), kind)
        if url.path == "/api/identity":
            return self._send(200, {"app": APP_ID, "title": APP_TITLE, "root": ROOT.as_posix(), "pid": os.getpid()})
        parts = url.path.strip("/").split("/")
        if parts[0] != "api" or len(parts) < 2:
            return self._send(404, {"error": "Not found."})
        ws = query.get("ws", "demo")
        resource = parts[1]
        ident = None
        if len(parts) == 3 and resource != "export":
            if not (parts[2].isdigit() and len(parts[2]) < 16):
                return self._send(404, {"error": "Not found."})
            ident = int(parts[2])
        with read_snapshot(self.server.workspaces.path(ws)) as conn:
            if resource == "export" and len(parts) == 3:
                report = parts[2].removesuffix(".csv")
                return self._send(200, queries.export_csv(conn, report), "text/csv",
                                  {"Content-Disposition": f'attachment; filename="{ws}-{report}.csv"'})
            if resource == "sales":
                result = queries.sales_detail(conn, ident) if ident else queries.sales_list(conn)
            elif resource == "purchases":
                result = queries.purchase_detail(conn, ident) if ident else queries.purchase_list(conn)
            elif resource == "stock":
                result = queries.product_detail(conn, ident) if ident else queries.stock_summary(conn)
            elif resource == "movements":
                result = queries.movements(conn, kind=query.get("kind"), search=query.get("q"))
            elif resource == "dashboard":
                result = queries.dashboard(conn)
            elif resource == "masterdata":
                result = queries.masterdata(conn)
            elif resource == "reconcile":
                result = reconcile.run(conn)
            else:
                return self._send(404, {"error": "Not found."})
        self._send(200, result)

    def _post(self):
        url = urlsplit(self.path)
        # A custom header plus JSON content type cannot be sent cross-origin without a
        # preflight, which this server never approves: that blocks CSRF from web pages.
        if self.headers.get("X-Warehouse") != "1" or \
                not (self.headers.get("Content-Type") or "").startswith("application/json"):
            return self._send(403, {"error": "Missing application request headers."})
        try:
            length = int(self.headers.get("Content-Length", ""))
            if not 0 <= length <= 200_000:
                raise ValueError
            body = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, RecursionError):
            return self._send(400, {"error": "Invalid JSON request."})
        if not isinstance(body, dict):
            return self._send(400, {"error": "Invalid JSON request."})
        if url.path == "/api/demo/reset":
            self.server.workspaces.reset_demo(body.get("confirm"))
            return self._send(200, {"reset": True})
        if not url.path.startswith("/api/commands/"):
            return self._send(404, {"error": "Not found."})
        ws = parse_qs(url.query).get("ws", ["demo"])[0]
        result, replayed = execute(self.server.workspaces.path(ws), url.path.rsplit("/", 1)[1],
                                   body, self.headers.get("Idempotency-Key"))
        self._send(200, result, extra={"Idempotency-Replayed": "true" if replayed else "false"})
