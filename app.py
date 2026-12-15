"""Warehouse-001 (Claude Sonnet) command line.

  python app.py serve [--port 9763] [--open] [--data DIR]
  python app.py reconcile [--workspace demo|live]
"""
import argparse
import json
import logging
import sys
import urllib.request
import webbrowser
from logging.handlers import RotatingFileHandler
from pathlib import Path

from warehouse import APP_ID, APP_TITLE, DEFAULT_PORT, reconcile
from warehouse.db import read_snapshot
from warehouse.server import ROOT, Server


def running_copy(url):
    """True only if this very checkout already answers on the port."""
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url + "/api/identity", timeout=3) as response:
            found = json.load(response)
        return found.get("app") == APP_ID and found.get("root") == ROOT.as_posix()
    except Exception:
        return False


def serve(args):
    url = f"http://127.0.0.1:{args.port}"
    (ROOT / "logs").mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[RotatingFileHandler(ROOT / "logs" / "warehouse.log", maxBytes=1_000_000,
                                                      backupCount=2, encoding="utf-8")])
    try:
        server = Server(("127.0.0.1", args.port), args.data)
    except OSError as error:
        if running_copy(url):
            print(f"{APP_TITLE} is already running at {url}")
            if args.open:
                webbrowser.open(url)
            return 0
        print(f"Cannot use port {args.port}: {error}\nAnother program may be using it; "
              "it has not been touched. Try --port with another number.", file=sys.stderr)
        return 1
    print(f"{APP_TITLE}\n  {url}\n  data: {args.data}\nClose this window or press Ctrl+C to stop.", flush=True)
    if args.open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=APP_TITLE)
    sub = parser.add_subparsers(dest="action", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--port", type=int, default=DEFAULT_PORT)
    s.add_argument("--open", action="store_true")
    s.add_argument("--data", default=str(ROOT / "data"))
    r = sub.add_parser("reconcile")
    r.add_argument("--workspace", choices=["demo", "live"], default="demo")
    r.add_argument("--data", default=str(ROOT / "data"))
    args = parser.parse_args(argv)
    if args.action == "serve":
        return serve(args)
    path = Path(args.data) / f"{args.workspace}.db"
    if not path.exists():
        print(f"No database at {path}; start the application first.", file=sys.stderr)
        return 1
    with read_snapshot(path) as conn:
        report = reconcile.run(conn)
    for check in report["checks"]:
        print(("OK   " if check["ok"] else "FAIL ") + check["check"])
        for row in check["discrepancies"]:
            print("       ", row)
    return 0 if report["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
