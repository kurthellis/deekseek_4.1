"""Drive the real UI in headless Chrome/Edge through the README scenario.

  python tools/ui_smoke.py [--shots DIR]

Standard library only: a minimal DevTools-protocol WebSocket client. Uses its own temporary
database, browser profile and port, and stops only the two processes it starts."""
import argparse
import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
BROWSERS = [r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
            r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
            r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"]
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Page:
    def __init__(self, ws_url):
        host, rest = ws_url.removeprefix("ws://").split("/", 1)
        name, port = host.split(":")
        self.sock = socket.create_connection((name, int(port)), timeout=30)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET /{rest} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        self.buffer = b""
        while b"\r\n\r\n" not in self.buffer:
            self.buffer += self.sock.recv(4096)
        assert b" 101 " in self.buffer.split(b"\r\n")[0], self.buffer
        self.buffer = self.buffer.split(b"\r\n\r\n", 1)[1]
        self.ident, self.errors = 0, []

    def _read(self, n):
        while len(self.buffer) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise RuntimeError("browser closed the connection")
            self.buffer += chunk
        out, self.buffer = self.buffer[:n], self.buffer[n:]
        return out

    def _message(self):
        data = b""
        while True:
            first, second = self._read(2)
            size = second & 127
            if size == 126:
                size = struct.unpack(">H", self._read(2))[0]
            elif size == 127:
                size = struct.unpack(">Q", self._read(8))[0]
            data += self._read(size)
            if first & 0x80:
                return json.loads(data)

    def send(self, method, **params):
        self.ident += 1
        payload = json.dumps({"id": self.ident, "method": method, "params": params}).encode()
        size = len(payload)
        header = bytes([0x81]) + (bytes([0x80 | size]) if size < 126 else
                                  bytes([0x80 | 126]) + struct.pack(">H", size) if size < 65536 else
                                  bytes([0x80 | 127]) + struct.pack(">Q", size))
        mask = os.urandom(4)
        self.sock.sendall(header + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))
        while True:
            message = self._message()
            if message.get("method") == "Runtime.exceptionThrown":
                self.errors.append(message["params"]["exceptionDetails"])
            if message.get("method") == "Log.entryAdded" and message["params"]["entry"]["level"] == "error":
                self.errors.append(message["params"]["entry"])
            if message.get("id") == self.ident:
                if "error" in message:
                    raise RuntimeError(message["error"])
                return message["result"]

    def js(self, expression):
        result = self.send("Runtime.evaluate", expression=expression, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in result:
            raise RuntimeError(f"{expression}\n{result['exceptionDetails']}")
        return result["result"].get("value")

    def wait(self, expression, what):
        for _ in range(200):
            if self.js(f"Boolean({expression})"):
                return
            time.sleep(0.05)
        raise AssertionError(f"timed out: {what}\n{self.js('document.body.innerText.slice(0,1500)')}")

    # -- user actions --
    def goto(self, route, heading):
        self.js(f"location.hash = {json.dumps(route)}")
        self.wait(f"document.querySelector('main').dataset.route === {json.dumps(route)} && !document.querySelector('main').inert",
                  f"{route} to draw")
        self.see(heading, "main h1")

    def see(self, text, selector="main"):
        self.wait(f"document.querySelector({json.dumps(selector)})?.innerText.includes({json.dumps(text)})",
                  f"'{text}' in {selector}")

    def click(self, label, scope="main"):
        find = (f"[...document.querySelectorAll('{scope} button')].find(b => b.textContent.trim() === "
                f"{json.dumps(label)})")
        if scope == "main":
            self.wait("!document.querySelector('main').inert", "page to finish loading")
        self.wait(find, f"button '{label}'")
        self.js(f"{find}.click()")

    def open_dialog(self, label):
        self.click(label)
        self.wait("document.querySelector('dialog').open", f"dialog for '{label}'")

    def fill(self, selector, value, index=0):
        self.js(f"(() => {{ const e = document.querySelectorAll('dialog ' + {json.dumps(selector)})[{index}];"
                f" e.value = {json.dumps(str(value))}; e.dispatchEvent(new Event('change', {{bubbles: true}})); }})()")

    def choose(self, selector, text):
        self.js(f"(() => {{ const e = document.querySelector('dialog ' + {json.dumps(selector)});"
                f" e.value = [...e.options].find(o => o.text.startsWith({json.dumps(text)})).value;"
                f" e.dispatchEvent(new Event('change', {{bubbles: true}})); }})()")

    def submit(self, expect_error=None):
        self.js("document.querySelector('dialog button[type=submit]').click()")
        if expect_error:
            self.see(expect_error, "dialog .error")
            self.click("Close without saving", "dialog")
        else:
            self.wait("!document.querySelector('dialog').open", "dialog to close")

    def shot(self, folder, name):
        if folder:
            data = self.send("Page.captureScreenshot", format="png", captureBeyondViewport=True)["data"]
            Path(folder, name + ".png").write_bytes(base64.b64decode(data))

    def row(self, first_cell, table=0):
        return self.js(f"[...[...document.querySelectorAll('main table')[{table}].querySelectorAll('tbody tr')]"
                       f".find(r => r.cells[0].innerText.trim() === {json.dumps(first_cell)}).cells]"
                       ".map(c => c.innerText.trim())")


def new_order(page, sku, quantity, kind="sales"):
    heading, noun = ("Sales orders", "sales") if kind == "sales" else ("Purchase orders", "purchase")
    page.goto(f"#/{kind}", heading)
    page.open_dialog(f"New {noun} order")
    page.choose(".line select", sku)
    page.fill(".line input", quantity)
    page.submit()
    page.see("Draft", "main h1")
    page.click("Confirm order" if kind == "sales" else "Issue to supplier")
    page.wait("!document.querySelector('main h1').innerText.includes('Draft')", "order confirmed")
    return page.js("location.hash")


def scenario(page, shots, step):
    page.goto("#/dashboard", "Today")
    page.see("128 units on hand")
    step("dashboard shows seeded totals (128 on hand)")

    first = new_order(page, "W-100", 75)
    page.click("Allocate all available")
    page.see("Allocated", "main h1")
    second = new_order(page, "W-100", 40)
    page.click("Allocate all available")
    page.see("Backordered", "main h1")
    assert page.row("W-100")[3:8] == ["40", "25", "0", "0", "15"], page.row("W-100")
    step("allocate 75 then 40: second has 25 reserved, 15 backordered")

    purchase = new_order(page, "W-100", 30, "purchases")
    page.open_dialog("Receive goods…")
    page.fill("input[type=number]", 31)
    page.choose("select", "B-01")
    page.submit(expect_error="Over-receipt rejected")
    page.open_dialog("Receive goods…")
    page.fill("input[type=number]", 10)
    page.choose("select", "B-01")
    page.submit()
    page.see("Partly received", "main h1")
    assert page.row("W-100")[2:6] == ["30", "10", "0", "20"], page.row("W-100")
    step("over-receipt of 31 rejected; partial receipt of 10 leaves 20 outstanding")

    page.goto(second, "SO-")
    page.open_dialog("Allocate quantities…")
    page.submit()
    page.wait("document.querySelector('main tbody tr').cells[7].innerText === '5'", "5 unallocated")
    step("explicit allocation of 10 leaves 5 unallocated")

    page.goto(first, "SO-")
    page.open_dialog("Ship…")
    page.fill("input[type=number]", 20)
    page.submit()
    page.see("Partly shipped", "main h1")
    page.open_dialog("Cancel demand…")
    page.submit(expect_error="Reason is required")
    page.open_dialog("Cancel demand…")
    page.fill("input[name=reason]", "customer changed their mind")
    page.submit()
    page.see("Closed, balance cancelled", "main h1")
    assert page.row("W-100")[2:8] == ["75", "0", "0", "20", "55", "0"], page.row("W-100")
    step("ship 20, cancel balance: shipped 20, cancelled 55")

    page.open_dialog("Record return…")
    page.fill("input[name=quantity]", 5)
    page.fill("input[name=reason]", "not needed")
    page.submit()
    page.see("Restocked to A-01")
    page.open_dialog("Record return…")
    page.fill("input[name=quantity]", 16)
    page.fill("input[name=reason]", "too many")
    page.submit(expect_error="Only 15 can still be returned")
    page.shot(shots, "sales-order")
    step("return 5 accepted; return of 16 rejected")

    page.goto("#/stock", "Stock")
    assert page.row("W-100")[3:6] == ["95", "35", "60"], page.row("W-100")
    # Lost response: the server commits, the browser never hears back, the user submits again.
    page.open_dialog("Move between bins…")
    page.choose("select[name=product]", "W-100")
    page.choose("select[name=source]", "A-01")
    page.choose("select[name=target]", "B-01")
    page.fill("input[name=quantity]", 10)
    page.js("window.realFetch = window.fetch; window.fetch = async (...a) => { await window.realFetch(...a);"
            " window.fetch = window.realFetch; throw new TypeError('connection lost'); }")
    page.js("document.querySelector('dialog button[type=submit]').click()")
    page.see("unknown whether this was saved", "dialog .error")
    page.submit()
    page.see("Already saved by the earlier attempt", "#toast")
    page.wait("document.querySelector('main tbody').innerText.includes('B-01')", "stock table")
    assert page.row("W-100")[2:6] == ["A-01: 35, B-01: 60", "95", "35", "60"], page.row("W-100")
    step("transfer 10 with lost response and retry: moved exactly once, totals 95/35/60")
    page.shot(shots, "stock")

    page.goto(purchase, "PO-")
    page.shot(shots, "purchase-order")
    page.goto("#/dashboard", "Today")
    page.shot(shots, "dashboard")
    page.goto("#/history", "Movement history")
    page.see("Transfer in")
    page.goto("#/reconcile", "Reconciliation")
    page.see("All checks agree", "main h1")
    page.shot(shots, "reconciliation")
    step("history lists movements; reconciliation agrees")

    def key(k):
        page.js(f"document.body.dispatchEvent(new KeyboardEvent('keydown', {{key: {json.dumps(k)}, bubbles: true}}))")

    key("g"), key("s")
    page.see("Sales orders", "main h1")
    key("n")
    page.wait("document.querySelector('dialog').open", "dialog from the n shortcut")
    page.click("Add line", "dialog")
    page.choose(".line:nth-child(1) select", "W-100")
    page.fill(".line input", 2, 0)
    page.js("(() => { const row = document.querySelectorAll('dialog .line')[1];"
            " const s = row.querySelector('select'); s.value = [...s.options].find(o => o.text.startsWith('G-200')).value;"
            " row.querySelector('input').value = '3'; })()")
    page.submit()
    page.see("Draft", "main h1")
    page.open_dialog("Edit draft")
    page.fill(".line input", 4, 0)
    page.submit()
    page.wait("document.querySelector('main tbody tr').cells[2].innerText === '4'", "edited quantity")
    page.click("Confirm order")
    page.click("Allocate all available")
    page.see("Allocated", "main h1")
    page.open_dialog("Ship…")
    page.submit()
    page.see("Shipped", "main h1")
    assert page.row("W-100")[5] == "4" and page.row("G-200")[5] == "3", "both lines shipped"
    step("keyboard g s / n; two-line draft created, edited, allocated and shipped together")

    page.goto("#/setup", "Setup")
    page.open_dialog("Reset demo data…")
    page.fill("input[name=confirm]", "reset")
    page.js("document.querySelector('dialog button[type=submit]').click()")
    page.see("Type RESET DEMO to confirm.", "dialog .error")
    page.fill("input[name=confirm]", "RESET DEMO")
    page.submit()
    page.goto("#/dashboard", "Today")
    page.see("128 units on hand")
    step("demo reset needs the exact phrase, then restores the fixture")

    page.js("(() => { const s = document.querySelector('#workspace'); s.value = 'live';"
            " s.dispatchEvent(new Event('change', {bubbles: true})); })()")
    page.see("LIVE DATA", "#ws-banner")
    page.goto("#/setup", "Setup")
    page.see("No products yet")
    page.open_dialog("Add product")
    page.fill("input[name=sku]", "<b>X-1</b>")
    page.fill("input[name=name]", "Markup stays text")
    page.submit()
    page.see("<b>X-1</b>")
    assert page.js("document.querySelectorAll('main b').length") == 0, "user text was rendered as markup"
    step("live workspace starts empty, is separate, and escapes user text")


def stop_tree(process):
    """End a process this script started, with its children (headless Chrome forks several)."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True)
    process.kill()  # also covers the root process if taskkill missed it
    try:
        process.wait(timeout=20)
    except subprocess.TimeoutExpired:
        print(f"warning: process {process.pid} has not exited", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--shots")
    args = parser.parse_args()
    browser = next((os.path.expandvars(b) for b in BROWSERS if Path(os.path.expandvars(b)).exists()), None)
    if not browser:
        sys.exit("No Chrome or Edge found; UI smoke not run.")
    if args.shots:
        Path(args.shots).mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="wh-ui-"))
    port, debug = free_port(), free_port()
    server = subprocess.Popen([sys.executable, "app.py", "serve", "--port", str(port), "--data", str(work / "data")],
                              cwd=REPO, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    chrome = subprocess.Popen([browser, "--headless=new", "--disable-gpu", "--no-first-run", "--window-size=1366,900",
                               f"--remote-debugging-port={debug}", f"--user-data-dir={work / 'profile'}", "about:blank"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    started, page = time.time(), None
    try:
        targets = []
        for _ in range(200):
            try:
                with OPENER.open(f"http://127.0.0.1:{debug}/json", timeout=2) as response:
                    targets = [t for t in json.load(response) if t["type"] == "page"]
                if targets:
                    break
            except OSError:
                pass
            time.sleep(0.1)
        for _ in range(300):  # first start creates and seeds the database
            try:
                with OPENER.open(f"http://127.0.0.1:{port}/api/identity", timeout=2):
                    break
            except OSError:
                time.sleep(0.1)
        page = Page(targets[0]["webSocketDebuggerUrl"])
        for domain in ("Runtime", "Log", "Page"):
            page.send(f"{domain}.enable")
        page.send("Page.navigate", url=f"http://127.0.0.1:{port}/")
        page.see("Today", "main h1")
        steps = []
        scenario(page, args.shots, lambda text: (steps.append(text), print("PASS", text, flush=True)))
        # Rejected writes log an HTTP 422 in the console by design; anything else is a bug.
        unexpected = [e for e in page.errors if "422" not in str(e.get("text", e))]
        assert not unexpected, unexpected
        print(f"PASS no script errors\n{len(steps) + 1} UI checks passed in {time.time() - started:.1f}s")
    finally:
        if page:
            try:
                page.send("Browser.close")
            except Exception:
                pass
        stop_tree(chrome)
        stop_tree(server)
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
