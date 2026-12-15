"""Loopback HTTP transport and executable entry point."""

import argparse
import csv
import io
import json
import socket
import sqlite3
import sys
import webbrowser
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import queries
from .service import Rejected, Warehouse, identifier


ROOT = Path(__file__).resolve().parent.parent
STATIC = Path(__file__).resolve().parent / "static"
APP = "warehouse-001-sol"
PORT = 9762
FILE_LIMIT = 128 * 1024
PAGE = 50


def csv_stock(records):
    def literal(value):
        if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + value
        return value

    output = io.StringIO(newline="")
    columns = ("sku", "name", "unit", "bin", "on_hand", "reserved", "available")
    writer = csv.writer(output)
    writer.writerow(columns)
    writer.writerows([literal(row[column]) for column in columns] for row in records)
    return output.getvalue().encode("utf-8-sig")


class Server(ThreadingHTTPServer):
    allow_reuse_address = False

    def __init__(self, warehouse, port=PORT, handler=None):
        self.warehouse = warehouse
        super().__init__(("127.0.0.1", port), handler or Handler)

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(15)
        return connection, address


class Handler(BaseHTTPRequestHandler):
    server_version = "Warehouse/1"
    sys_version = ""
    assets = {
        "/": ("index.html", "text/html; charset=utf-8"),
        "/app.js": ("app.js", "text/javascript; charset=utf-8"),
        "/views.js": ("views.js", "text/javascript; charset=utf-8"),
        "/forms.js": ("forms.js", "text/javascript; charset=utf-8"),
        "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    }

    @property
    def port(self):
        return self.server.server_port

    def response(self, status, payload, mime, headers=None):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(payload)

    def json(self, payload, status=200):
        self.response(status, json.dumps(payload, ensure_ascii=True).encode("ascii"), "application/json; charset=utf-8")

    def verify_local(self):
        hosts = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
        if self.headers.get("Host") not in hosts:
            raise Rejected("Use the local warehouse address.", 403)
        origin = self.headers.get("Origin")
        if origin is not None and origin != "http://" + self.headers["Host"]:
            raise Rejected("Cross-origin warehouse requests are blocked.", 403)

    def handle_call(self, action):
        try:
            self.verify_local()
            action()
        except Rejected as error:
            self.json({"error": str(error)}, error.status)
        except sqlite3.OperationalError as error:
            if getattr(error, "sqlite_errorcode", 0) & 255 in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                self.json({"error": "The database is busy. Retry with the same operation key."}, 503)
            else:
                self.log_error("Database failure: %s", error)
                self.json({"error": "A database error prevented the request. Check the server console."}, 500)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return
        except (ValueError, UnicodeError, RecursionError):
            self.json({"error": "Malformed request."}, 400)
        except Exception as error:
            self.log_error("Unexpected %s: %s", type(error).__name__, error)
            self.json({"error": "Unexpected service error. Use the same operation key if retrying."}, 500)

    def do_GET(self):
        self.handle_call(self.get)

    def do_POST(self):
        self.handle_call(self.post)

    def post(self):
        if self.path != "/api/commands":
            raise Rejected("Unknown command endpoint.", 404)
        if self.headers.get_content_type() != "application/json":
            raise Rejected("Send application/json.", 415)
        if self.headers.get("Transfer-Encoding"):
            raise Rejected("Send a fixed Content-Length.")
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= FILE_LIMIT:
            raise Rejected("The request body is missing or too large.", 413)
        body = json.loads(self.rfile.read(size).decode("utf-8"))
        result, replayed = self.server.warehouse.command(body, self.headers.get("Idempotency-Key"))
        self.json({**result, "replayed": replayed})

    def get(self):
        target = urlsplit(self.path)
        path = target.path
        if path in self.assets:
            name, mime = self.assets[path]
            self.response(200, (STATIC / name).read_bytes(), mime)
            return
        if path == "/api/identity":
            self.json({"app": APP, "root": ROOT.as_posix(), "mode": "demo" if self.server.warehouse.demo else "working",
                       "port": self.port})
            return
        params = parse_qs(target.query, keep_blank_values=True, max_num_fields=20)

        def argument(name, default=""):
            return params.get(name, [default])[0]

        def optional_id(name):
            value = argument(name)
            return identifier(int(value), name) if value else None

        def page(result):
            return {"rows": result[:PAGE], "more": len(result) > PAGE}

        query = argument("q")[:100]
        offset = max(0, min(int(argument("offset", "0")), 1_000_000))
        bin_id = optional_id("bin")
        with closing(self.server.warehouse.connect()) as db, db:
            db.execute("PRAGMA query_only = ON")
            db.execute("BEGIN")
            if path == "/api/dashboard":
                result = queries.dashboard(db)
            elif path == "/api/catalog":
                result = queries.catalog(db)
            elif path == "/api/inventory":
                result = page(queries.inventory(db, query=query, bin_id=bin_id, low=argument("low") == "1",
                                                limit=PAGE + 1, offset=offset))
            elif path.startswith("/api/inventory/"):
                result = queries.product_detail(db, identifier(int(path.rsplit("/", 1)[-1]), "Product"))
            elif path == "/api/orders":
                stage, kind = argument("stage", "all"), argument("kind")
                if stage not in queries.WORK_FILTERS or kind not in ("", "purchase", "sale"):
                    raise Rejected("Unknown order filter.")
                result = page(queries.orders(db, kind=kind, stage=stage, query=query, limit=PAGE + 1, offset=offset))
            elif path.startswith("/api/orders/"):
                result = queries.order_detail(db, identifier(int(path.rsplit("/", 1)[-1]), "Order"))
            elif path == "/api/ledger":
                result = page(queries.ledger(db, query=query, bin_id=bin_id, product_id=optional_id("product"),
                                             order_id=optional_id("order"), kind=argument("kind"),
                                             limit=PAGE + 1, offset=offset))
            elif path == "/api/reconcile":
                result = queries.reconcile(db)
            elif path == "/api/inventory.csv":
                self.response(200, csv_stock(queries.inventory_export(db)), "text/csv; charset=utf-8",
                              {"Content-Disposition": 'attachment; filename="warehouse-stock.csv"'})
                return
            else:
                raise Rejected("This warehouse page does not exist.", 404)
        self.json(result)


def main():
    parser = argparse.ArgumentParser(description="Warehouse-001 GPT Sol")
    parser.add_argument("--demo", action="store_true", help="Open the separate fictional training warehouse.")
    parser.add_argument("--open", action="store_true", help="Open the warehouse in the default browser.")
    parser.add_argument("--reset-demo", choices=["RESET-DEMO"], help="Rebuild the separate demo database.")
    args = parser.parse_args()
    if sys.version_info < (3, 11) or sqlite3.sqlite_version_info < (3, 38):
        parser.exit(1, "Warehouse-001 requires Python 3.11+ and SQLite 3.38+.\n")
    if args.reset_demo and not args.demo:
        parser.error("--reset-demo RESET-DEMO requires --demo")
    name = "demo.sqlite" if args.demo else "working.sqlite"
    warehouse = Warehouse(ROOT / ".warehouse-data" / name, demo=args.demo)
    try:
        server = Server(warehouse)
    except OSError as error:
        parser.exit(1, f"Cannot bind 127.0.0.1:{PORT}. Check for a port conflict. {error}\n")
    with server:
        warehouse.initialize(reset=bool(args.reset_demo))
        if args.reset_demo:
            print("Demo warehouse restored to the opening fixture.")
            return
        address = f"http://127.0.0.1:{PORT}/"
        print(f"Warehouse-001 GPT Sol | {'Demo' if args.demo else 'Working'} | {address}", flush=True)
        if args.open:
            webbrowser.open(address)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nWarehouse stopped.")


if __name__ == "__main__":
    main()
