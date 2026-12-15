"""Optional Edge smoke test with an isolated browser profile and fictional SQLite data."""

import argparse
import os
import subprocess
import tempfile
import threading
from pathlib import Path

from warehouse.__main__ import Handler, Server, STATIC
from warehouse.service import Warehouse


SCRIPT = Path(__file__).with_name("browser_smoke.js")


class SmokeHandler(Handler):
    shipment_response_lost = False

    def response(self, status, payload, mime, headers=None):
        if self.command == "POST" and status == 200 and b'"shipments"' in payload and not self.shipment_response_lost:
            # Drop one committed response so the real UI has to retry its saved request.
            type(self).shipment_response_lost = True
            self.close_connection = True
            return
        super().response(status, payload, mime, headers)

    def get(self):
        if self.path == "/smoke":
            page = (STATIC / "index.html").read_text(encoding="utf-8")
            page = page.replace("</body>", '<script src="/smoke.js" type="module"></script></body>')
            self.response(200, page.encode(), "text/html; charset=utf-8")
        elif self.path == "/smoke.js":
            self.response(200, SCRIPT.read_bytes(), "text/javascript; charset=utf-8")
        else:
            super().get()


def edge_path(explicit):
    if explicit:
        return Path(explicit)
    for root in ("ProgramFiles(x86)", "ProgramFiles"):
        if os.environ.get(root):
            path = Path(os.environ[root]) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if path.is_file():
                return path
    raise SystemExit("Edge was not detected. Pass --edge with the browser executable path.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--edge")
    options = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="warehouse-browser-", ignore_cleanup_errors=True) as temp:
        warehouse = Warehouse(Path(temp) / "smoke.sqlite", demo=True)
        warehouse.initialize()
        with Server(warehouse, port=0, handler=SmokeHandler) as server:
            server_thread = threading.Thread(target=server.serve_forever, daemon=True)
            server_thread.start()
            try:
                browser = subprocess.run([str(edge_path(options.edge)), "--headless=new", "--disable-gpu", "--no-first-run",
                                          "--disable-background-networking", f"--user-data-dir={Path(temp) / 'profile'}",
                                          "--virtual-time-budget=30000", "--dump-dom",
                                          f"http://127.0.0.1:{server.server_port}/smoke"],
                                         capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
            finally:
                server.shutdown()
                server_thread.join()
    status = next((line.strip() for line in browser.stdout.splitlines() if 'id="smoke-result"' in line), "")
    if browser.returncode or 'data-result="passed"' not in status:
        print(status or "The renderer did not produce a result.")
        print(browser.stderr[-2500:])
        raise SystemExit(1)
    print(status)


if __name__ == "__main__":
    main()
