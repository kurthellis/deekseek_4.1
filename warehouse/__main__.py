"""python -m warehouse [--workspace demo|live] [--port 9764] [--no-browser]"""
from __future__ import annotations

import argparse
import logging
import socket
import sys
import webbrowser
from pathlib import Path

from .server import ROOT, serve

DEFAULT_PORT = 9764


def main(argv=None):
    ap = argparse.ArgumentParser(prog="warehouse", description="Warehouse-001 (Claude Opus) local server")
    ap.add_argument("--workspace", choices=["demo", "live"], default="demo",
                    help="demo: seeded fixture data, resettable. live: your working data, never auto-seeded or reset.")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--data-dir", default=str(ROOT / "data"))
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args(argv)

    data = Path(a.data_dir)
    (data / "logs").mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.FileHandler(data / "logs" / "server.log", encoding="utf-8"), logging.StreamHandler()])

    with socket.socket() as s:
        if s.connect_ex((a.host, a.port)) == 0:
            print(f"Port {a.port} is already in use. If Warehouse-001 is already running, open http://{a.host}:{a.port}/ ;"
                  " otherwise another program owns the port. Not starting a second copy.", file=sys.stderr)
            return 3

    db_path = str(data / f"warehouse-{a.workspace}.db")
    app, httpd = serve(db_path, a.workspace, a.host, a.port)
    url = f"http://{a.host}:{a.port}/"
    logging.info("Warehouse-001 (Opus) %s workspace at %s, database %s", a.workspace, url, db_path)
    if not a.no_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
