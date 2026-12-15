"""Stdlib HTTP server: JSON API + static single-page UI + CSV export + health identity."""

import argparse
import json
import os
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from . import adjustments, catalog, db as dbm, ledger, operations, purchasing, reporting, returns, sales
from .common import handle_integrity_error
from .errors import AppError, NotFoundError, ValidationError
from .fixture import FIXTURE_VERSION, seed_if_empty

APP_ID = "warehouse-002-sonnet-rescue"
APP_TITLE = "Warehouse-002 — Sonnet Rescue"
APP_MODEL = "DeepSeek 4.1 Flash, repaired by Claude Sonnet 5.5"
APP_VERSION = "1.1.0"
DEFAULT_PORT = 9765
LOOPBACK_NAMES = ("127.0.0.1", "localhost", "::1")
DEFAULT_HOST = "127.0.0.1"
BASE_DIR = dbm.BASE_DIR
WEB_DIR = os.path.join(BASE_DIR, "web")
DEFAULT_DATA_DIR = os.path.join(BASE_DIR, "data")

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".json": "application/json; charset=utf-8",
}


def default_db_path(data_dir=None):
    return os.path.join(data_dir or DEFAULT_DATA_DIR, "warehouse.db")


class WarehouseServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False  # surface port conflicts instead of silently sharing a port

    def __init__(self, addr, handler, db_path):
        self.db_path = db_path
        super().__init__(addr, handler)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Warehouse002/" + APP_VERSION

    def log_message(self, fmt, *args):  # concise access log on stderr (launcher redirects to logs/)
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    # ------------------------------------------------------------ responses
    def _send(self, status, body, content_type, extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status, payload):
        self._send(status, json.dumps(payload, ensure_ascii=False), "application/json; charset=utf-8")

    def _error(self, exc):
        self._json(exc.status, {"error": exc.to_dict()})

    def _read_json(self):
        raw = self._body or b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValidationError("Request body must be valid UTF-8 JSON.", code="INVALID_JSON")
        if not isinstance(data, dict):
            raise ValidationError("Request body must be a JSON object.", code="INVALID_BODY")
        return data

    def _static(self, path):
        rel = "index.html" if path == "/" else path.lstrip("/")
        if rel.startswith("static/"):
            rel = rel[len("static/"):]
        full = os.path.normpath(os.path.join(WEB_DIR, unquote(rel)))
        if not (full == WEB_DIR or full.startswith(WEB_DIR + os.sep)) or not os.path.isfile(full):
            return False
        ext = os.path.splitext(full)[1].lower()
        with open(full, "rb") as fh:
            body = fh.read()
        self._send(200, body, CONTENT_TYPES.get(ext, "application/octet-stream"))
        return True

    # ------------------------------------------------------------ request guards
    def _consume_body(self):
        """Read the whole body up front so a rejected request cannot corrupt a kept-alive connection."""
        self._body = b""
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            raise ValidationError("Chunked request bodies are not supported.", code="INVALID_BODY")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > 2_000_000:
            self.close_connection = True
            raise ValidationError("Request body is too large or its length is invalid.", code="BODY_TOO_LARGE")
        self._body = self.rfile.read(length) if length else b""

    def _check_origin(self):
        """Refuse DNS-rebinding and cross-site writes; the app has no login to protect it."""
        host = (self.headers.get("Host") or "").strip().lower()
        if self.server.server_address[0] in LOOPBACK_NAMES:
            name = host[1:].split("]")[0] if host.startswith("[") else host.split(":")[0]
            if name not in LOOPBACK_NAMES:
                raise AppError("This server only answers local requests.", code="FORBIDDEN_HOST", status=403)
        if self.command not in ("POST", "PUT"):
            return
        origin = self.headers.get("Origin")
        if origin and origin.lower() != "http://" + host:
            raise AppError("Cross-site requests are not allowed.", code="FORBIDDEN_ORIGIN", status=403)
        if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
            raise AppError("Send Content-Type: application/json.", code="UNSUPPORTED_MEDIA_TYPE", status=415)

    @staticmethod
    def _int_query(query, key, default):
        try:
            value = int(query.get(key) or default)
        except ValueError:
            value = -1
        if not 0 <= value <= 1_000_000_000:
            raise ValidationError("Parameter '%s' must be a non-negative integer." % key, code="INVALID_FILTER")
        return value

    # ------------------------------------------------------------ verbs
    def do_GET(self):
        self._guard(self._handle_get)

    def do_POST(self):
        self._guard(self._handle_post)

    def do_PUT(self):
        self._guard(self._handle_put)

    def _guard(self, fn):
        try:
            self._consume_body()
            self._check_origin()
            fn()
        except AppError as exc:
            self._error(exc)
        except Exception as exc:  # unexpected: log trace locally, return generic error
            sys.stderr.write("Unhandled error for %s %s:\n" % (self.command, self.path))
            traceback.print_exc(file=sys.stderr)
            try:
                self._json(500, {"error": {"code": "INTERNAL_ERROR",
                                           "message": "Unexpected server error. See the server log."}})
            except Exception:
                pass

    def _parse_path(self):
        parsed = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(parsed.query, keep_blank_values=True).items()}
        parts = [unquote(p) for p in parsed.path.split("/") if p]
        return parsed.path, parts, query

    @staticmethod
    def _ident(raw):
        if not raw.isdecimal() or len(raw) > 9 or int(raw) < 1:
            raise NotFoundError("No record with id '%s'." % raw, code="NOT_FOUND")
        return int(raw)

    def _health(self):
        return {
            "status": "ready", "app": APP_ID, "id": APP_ID, "title": APP_TITLE,
            "model": APP_MODEL, "version": APP_VERSION, "port": self.server.server_address[1],
            "root": BASE_DIR.replace("\\", "/"), "pid": os.getpid(),
            "database": "sqlite", "schema_version": dbm.schema_version(self.server.db_path),
            "fixture_version": FIXTURE_VERSION, "time": dbm.utcnow(),
        }

    def _handle_get(self):
        dbp = self.server.db_path
        path, parts, q = self._parse_path()
        if not parts or parts[0] != "api":
            if path == "/favicon.ico":
                return self._send(204, b"", "image/x-icon")
            if self._static(path):
                return
            return self._json(404, {"error": {"code": "NOT_FOUND", "message": "No such page."}})
        parts = parts[1:]
        if parts == ["health"]:
            return self._json(200, self._health())
        if parts == ["summary"]:
            return self._json(200, reporting.dashboard_summary(dbp))
        if parts == ["reconcile"]:
            return self._json(200, reporting.reconcile(dbp))
        if parts == ["master"]:
            return self._json(200, {
                "products": catalog.list_products(dbp), "locations": catalog.list_locations(dbp),
                "suppliers": catalog.list_suppliers(dbp), "customers": catalog.list_customers(dbp),
                "return_policy": returns.RESTOCK_POLICY, "app": self._health()})
        if parts == ["products"]:
            return self._json(200, catalog.list_products(dbp, search=q.get("search"),
                                                         low_only=q.get("low") == "1"))
        if len(parts) == 2 and parts[0] == "products":
            return self._json(200, catalog.get_product(dbp, self._ident(parts[1])))
        if parts == ["locations"]:
            return self._json(200, catalog.list_locations(dbp))
        if len(parts) == 2 and parts[0] == "locations":
            return self._json(200, catalog.get_location(dbp, self._ident(parts[1])))
        if parts == ["suppliers"]:
            return self._json(200, catalog.list_suppliers(dbp))
        if parts == ["customers"]:
            return self._json(200, catalog.list_customers(dbp))
        if parts == ["purchase-orders"]:
            return self._json(200, purchasing.list_purchase_orders(
                dbp, status=q.get("status"), search=q.get("search"), queue=q.get("queue")))
        if len(parts) == 2 and parts[0] == "purchase-orders":
            return self._json(200, purchasing.get_purchase_order(dbp, self._ident(parts[1])))
        if parts == ["sales-orders"]:
            return self._json(200, sales.list_sales_orders(
                dbp, status=q.get("status"), search=q.get("search"), queue=q.get("queue")))
        if len(parts) == 2 and parts[0] == "sales-orders":
            return self._json(200, sales.get_sales_order(dbp, self._ident(parts[1])))
        if parts == ["shipments"]:
            oid = q.get("order_id")
            return self._json(200, returns.list_shipments(
                dbp, order_id=self._ident(oid) if oid else None, returnable_only=q.get("returnable") == "1"))
        if len(parts) == 2 and parts[0] == "shipments":
            return self._json(200, returns.get_shipment(dbp, self._ident(parts[1])))
        if parts == ["returns"]:
            return self._json(200, returns.list_returns(dbp))
        if parts == ["transfers"]:
            return self._json(200, operations.list_transfers(dbp, limit=self._int_query(q, "limit", 100)))
        if parts == ["adjustments"]:
            return self._json(200, adjustments.list_adjustments(dbp, limit=self._int_query(q, "limit", 100)))
        if parts == ["movements"]:
            return self._json(200, ledger.list_movements(
                dbp, product_id=q.get("product_id"), location_id=q.get("location_id"),
                movement_type=q.get("type"), limit=self._int_query(q, "limit", 300),
                offset=self._int_query(q, "offset", 0)))
        if parts == ["export", "stock.csv"]:
            return self._send(200, ledger.export_stock_csv(dbp), "text/csv; charset=utf-8",
                              {"Content-Disposition": 'attachment; filename="warehouse-stock.csv"'})
        if parts == ["export", "movements.csv"]:
            return self._send(200, ledger.export_movements_csv(dbp), "text/csv; charset=utf-8",
                              {"Content-Disposition": 'attachment; filename="warehouse-movements.csv"'})
        return self._json(404, {"error": {"code": "NOT_FOUND", "message": "Unknown API endpoint."}})

    def _handle_post(self):
        dbp = self.server.db_path
        _, parts, _ = self._parse_path()
        if not parts or parts[0] != "api":
            return self._json(404, {"error": {"code": "NOT_FOUND", "message": "Unknown endpoint."}})
        parts = parts[1:]
        if parts == ["products"]:
            return self._json(200, catalog.create_product(dbp, self._read_json()))
        if parts == ["locations"]:
            return self._json(200, catalog.create_location(dbp, self._read_json()))
        if parts == ["suppliers"]:
            return self._json(200, catalog.create_supplier(dbp, self._read_json()))
        if parts == ["customers"]:
            return self._json(200, catalog.create_customer(dbp, self._read_json()))
        if parts == ["purchase-orders"]:
            return self._json(200, purchasing.create_purchase_order(dbp, self._read_json()))
        if len(parts) == 3 and parts[0] == "purchase-orders":
            pid = self._ident(parts[1])
            if parts[2] == "post":
                return self._json(200, purchasing.post_purchase_order(dbp, pid))
            if parts[2] == "receive":
                return self._json(200, purchasing.receive_purchase_order(dbp, pid, self._read_json()))
            if parts[2] == "cancel":
                return self._json(200, purchasing.cancel_purchase_order(dbp, pid, self._read_json()))
        if parts == ["sales-orders"]:
            return self._json(200, sales.create_sales_order(dbp, self._read_json()))
        if len(parts) == 3 and parts[0] == "sales-orders":
            oid = self._ident(parts[1])
            if parts[2] == "post":
                return self._json(200, sales.post_sales_order(dbp, oid))
            if parts[2] == "allocate":
                return self._json(200, sales.allocate_sales_order(dbp, oid, self._read_json()))
            if parts[2] == "ship":
                return self._json(200, sales.ship_sales_order(dbp, oid, self._read_json()))
            if parts[2] == "cancel":
                return self._json(200, sales.cancel_sales_order(dbp, oid, self._read_json()))
        if parts == ["returns"]:
            return self._json(200, returns.create_return(dbp, self._read_json()))
        if parts == ["transfers"]:
            return self._json(200, operations.transfer_stock(dbp, self._read_json()))
        if parts == ["adjustments"]:
            return self._json(200, adjustments.adjust_stock(dbp, self._read_json()))
        if parts == ["reset-demo"]:
            data = self._read_json()
            return self._json(200, reporting.reset_demo(dbp, data.get("confirm"),
                                                        backups_dir=os.path.join(os.path.dirname(dbp), "backups")))
        return self._json(404, {"error": {"code": "NOT_FOUND", "message": "Unknown API endpoint."}})

    def _handle_put(self):
        dbp = self.server.db_path
        _, parts, _ = self._parse_path()
        if len(parts) == 3 and parts[0] == "api" and parts[1] == "products":
            return self._json(200, catalog.update_product(dbp, self._ident(parts[2]), self._read_json()))
        if len(parts) == 3 and parts[0] == "api" and parts[1] == "purchase-orders":
            return self._json(200, purchasing.update_purchase_order(dbp, self._ident(parts[2]), self._read_json()))
        if len(parts) == 3 and parts[0] == "api" and parts[1] == "sales-orders":
            return self._json(200, sales.update_sales_order(dbp, self._ident(parts[2]), self._read_json()))
        return self._json(404, {"error": {"code": "NOT_FOUND", "message": "Unknown API endpoint."}})

    # RUNNER


def create_server(db_path, host=DEFAULT_HOST, port=0):
    """Initialize the database, seed if empty, and bind a threaded HTTP server."""
    dbm.init_db(db_path)
    seed_if_empty(db_path)
    return WarehouseServer((host, port), Handler, db_path)


def port_available(host, port):
    import socket
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((host, port))
        return True, None
    except OSError as exc:
        return False, str(exc)
    finally:
        sock.close()


def main(argv=None):
    parser = argparse.ArgumentParser(prog=APP_ID, description=APP_TITLE)
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--data-dir", default=None, help="directory holding warehouse.db (default: <repo>/data)")
    parser.add_argument("--db", default=None, help="explicit SQLite database path (overrides --data-dir)")
    parser.add_argument("--no-browser", action="store_true", help="accepted for Omni launches; server never opens a browser")
    args = parser.parse_args(argv)
    db_path = args.db or default_db_path(args.data_dir)
    free, detail = port_available(args.host, args.port)
    if not free:
        sys.stderr.write("CONFLICT: %s:%d is already in use (%s). Another process was left untouched; "
                         "choose another port or stop that process.\n" % (args.host, args.port, detail))
        return 2
    try:
        server = create_server(db_path, args.host, args.port)
    except OSError as exc:
        sys.stderr.write("CONFLICT: could not bind %s:%d (%s).\n" % (args.host, args.port, exc))
        return 2
    actual_port = server.server_address[1]
    sys.stdout.write("%s\n" % APP_TITLE)
    sys.stdout.write("Listening on http://%s:%d/  (identity: /api/health)\n" % (args.host, actual_port))
    sys.stdout.write("Database: %s (SQLite WAL, schema v%s)\n" % (db_path, dbm.SCHEMA_VERSION))
    sys.stdout.write("Press Ctrl+C to stop.\n")
    sys.stdout.flush()
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        sys.stdout.write("\nStopping Warehouse-002.\n")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
