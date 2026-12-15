"""Real-browser UI smoke test (standard library only): drives headless Chrome/Edge through the Chrome
DevTools Protocol against a throwaway server and database, filling and submitting the actual forms.

    python tools/ui_smoke.py            (exit code 0 = pass)

Flow: create a sales order for W-100 x75 via the form -> Allocate -> Ship 20 -> Cancel balance ->
Return 5 -> check the product page tiles (on hand 85, reserved 0, available 85) and reconciliation."""
from __future__ import annotations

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

ROOT = Path(__file__).resolve().parent.parent
BROWSERS = [r"C:\Program Files\Google\Chrome\Application\chrome.exe", r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class CDP:
    """Minimal WebSocket (RFC 6455) client: masked text frames out, unmasked frames in."""
    def __init__(self, ws_url):
        host, rest = ws_url[len("ws://"):].split("/", 1)
        h, p = host.split(":")
        self.sock = socket.create_connection((h, int(p)), timeout=30)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall(f"GET /{rest} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                          f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode())
        resp = b""
        while b"\r\n\r\n" not in resp:
            resp += self.sock.recv(1)
        assert b" 101 " in resp.split(b"\r\n")[0], resp
        self.next_id = 0

    def _send(self, text):
        data = text.encode()
        hdr = bytearray([0x81])
        n = len(data)
        if n < 126:
            hdr.append(0x80 | n)
        elif n < 65536:
            hdr.append(0x80 | 126); hdr += struct.pack(">H", n)
        else:
            hdr.append(0x80 | 127); hdr += struct.pack(">Q", n)
        mask = os.urandom(4)
        self.sock.sendall(bytes(hdr) + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def _recv_exact(self, n):
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("browser closed the socket")
            buf += chunk
        return buf

    def _recv(self):
        msg = b""
        while True:
            b1, b2 = self._recv_exact(2)
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._recv_exact(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._recv_exact(8))[0]
            msg += self._recv_exact(n)
            if b1 & 0x80:
                return msg.decode()

    def call(self, method, **params):
        self.next_id += 1
        self._send(json.dumps({"id": self.next_id, "method": method, "params": params}))
        while True:
            m = json.loads(self._recv())
            if m.get("id") == self.next_id:
                if "error" in m:
                    raise RuntimeError(m["error"])
                return m["result"]

    def js(self, expr):
        r = self.call("Runtime.evaluate", expression=expr, awaitPromise=True, returnByValue=True)
        if "exceptionDetails" in r:
            raise RuntimeError(r["exceptionDetails"].get("exception", {}).get("description", r["exceptionDetails"]))
        return r["result"].get("value")


HELPERS = r"""
window.confirm = () => true;
window.T = {
  sleep: (ms) => new Promise(r => setTimeout(r, ms)),
  async waitFor(sel, ms = 8000) { const t0 = Date.now(); while (Date.now() - t0 < ms) { const e = document.querySelector(sel); if (e) return e; await T.sleep(50); } throw new Error('timeout waiting for ' + sel); },
  async go(hash, sel) { location.hash = hash; await T.sleep(150); return T.waitFor(sel); },
  async submit(form) { const before = document.querySelectorAll('#toast div').length; form.requestSubmit(); const t0 = Date.now();
    while (Date.now() - t0 < 8000) { const err = form.querySelector('.err:not([hidden])'); if (err && err.textContent) throw new Error('form error: ' + err.textContent);
      if (document.querySelectorAll('#toast div').length > before) { await T.sleep(400); return document.querySelector('#toast div:last-child').textContent; } await T.sleep(50); }
    throw new Error('no confirmation toast'); },
};
true
"""


def main():
    browser = next((b for b in BROWSERS if os.path.exists(b)), None)
    if not browser:
        print("SKIP: no Chrome/Edge found; UI smoke not run")
        return 2
    tmp = tempfile.mkdtemp(prefix="wh-ui-")
    app_port, dbg_port = free_port(), free_port()
    server = subprocess.Popen([sys.executable, "-m", "warehouse", "--no-browser", "--port", str(app_port), "--data-dir", tmp],
                              cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    chrome = None
    steps = []
    try:
        base = f"http://127.0.0.1:{app_port}"
        for _ in range(100):
            try:
                urllib.request.urlopen(base + "/api/identity", timeout=1); break
            except OSError:
                time.sleep(0.2)
        chrome = subprocess.Popen([browser, "--headless=new", "--disable-gpu", f"--remote-debugging-port={dbg_port}",
                                   f"--user-data-dir={os.path.join(tmp, 'profile')}", "--no-first-run", base + "/#/"],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                pages = json.load(urllib.request.urlopen(f"http://127.0.0.1:{dbg_port}/json/list", timeout=1))
                page = next(p for p in pages if p["type"] == "page"); break
            except (OSError, StopIteration):
                time.sleep(0.2)
        cdp = CDP(page["webSocketDebuggerUrl"])
        cdp.call("Runtime.enable")
        for _ in range(100):  # wait until the app has loaded and the execution context is stable
            try:
                if cdp.js("document.readyState === 'complete' && !!document.querySelector('h1')"):
                    break
            except RuntimeError:
                pass
            time.sleep(0.2)
        cdp.js(HELPERS)

        def step(name, expr):
            v = cdp.js("(async () => {" + expr + "})()")
            steps.append((name, v))
            print(f"  ok  {name}: {v}")
            return v

        step("dashboard renders", "const h = await T.waitFor('h1'); return h.textContent.trim().slice(0, 40);")
        step("create sales order W-100 x75 via form", """
            await T.go('#/sales', 'form#new');
            const f = document.querySelector('form#new');
            const sel = f.querySelector('[data-name=l] select'); sel.value = [...sel.options].find(o => o.text.startsWith('W-100')).value;
            f.querySelector('[data-name=l] input').value = '75';
            const msg = await T.submit(f); await T.waitFor('#alloc'); return msg + ' -> ' + location.hash;""")
        step("allocate", "return await T.submit(document.querySelector('#alloc'));")
        step("ship 20 (double-click submit)", """
            const f = await T.waitFor('#ship'); f.querySelector('input').value = '20';
            f.requestSubmit(); return await T.submit(f);""")
        step("shipment recorded once", """await T.sleep(300); const rows = [...document.querySelectorAll('form.ret')].length;
            if (rows !== 1) throw new Error('expected 1 shipment line, saw ' + rows); return rows;""")
        step("cancel balance", "return await T.submit(await T.waitFor('form#cancel'));")
        step("order status CLOSED", "await T.sleep(300); const b = document.querySelector('h1 .badge').textContent; if (b !== 'CLOSED') throw new Error(b); return b;")
        step("return 5 to stock", """const f = await T.waitFor('form.ret'); f.querySelector('[name=qty]').value = '5'; f.querySelector('[name=reason]').value = 'UI smoke';
            return await T.submit(f);""")
        step("over-return rejected in UI", """const f = await T.waitFor('form.ret'); f.querySelector('[name=qty]').removeAttribute('max'); f.querySelector('[name=qty]').value = '16';
            f.querySelector('[name=reason]').value = 'again';
            try { await T.submit(f); } catch (e) { return e.message; } throw new Error('over-return accepted');""")
        step("product tiles (on hand / reserved / available)", """
            await T.go('#/products', 'table'); const link = [...document.querySelectorAll('a')].find(a => a.textContent === 'W-100'); location.hash = link.getAttribute('href');
            await T.sleep(300); await T.waitFor('.tile b'); const v = [...document.querySelectorAll('.tile b')].slice(0, 3).map(b => b.textContent).join('/');
            if (v !== '85/0/85') throw new Error('expected 85/0/85, saw ' + v); return v;""")
        step("reconciliation page passes", """await T.go('#/reconcile', 'h1 .badge'); await T.sleep(200); const t = document.querySelector('h1').textContent;
            if (!t.includes('All checks pass')) throw new Error(t); return t.trim();""")
        print(f"UI SMOKE PASS ({len(steps)} steps)")
        return 0
    except Exception as e:
        print(f"UI SMOKE FAIL after {len(steps)} steps: {e}")
        return 1
    finally:
        server.kill()
        if chrome:  # end only the browser this script started: graceful CDP close, then a sweep by our own profile path
            try:
                ver = json.load(urllib.request.urlopen(f"http://127.0.0.1:{dbg_port}/json/version", timeout=2))
                CDP(ver["webSocketDebuggerUrl"])._send(json.dumps({"id": 1, "method": "Browser.close"}))
                chrome.wait(10)
            except Exception:
                pass
            subprocess.run(["taskkill", "/PID", str(chrome.pid), "/T", "/F"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            profile = os.path.join(tmp, "profile").replace("'", "''")
            subprocess.run(["powershell", "-NoProfile", "-Command",
                            "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe' OR Name='msedge.exe'\" | "
                            f"Where-Object {{ $_.CommandLine -and $_.CommandLine.Contains('{profile}') }} | "
                            "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                chrome.wait(15)
            except subprocess.TimeoutExpired:
                pass
        server.wait(10)
        for _ in range(20):  # the browser may hold profile files briefly after exit
            shutil.rmtree(tmp, ignore_errors=True)
            if not os.path.exists(tmp):
                break
            time.sleep(0.5)


if __name__ == "__main__":
    sys.exit(main())
