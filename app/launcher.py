"""One-click Windows launcher: starts the server on 127.0.0.1:9766 and opens the UI.

Independent of Omni. Reports a port conflict clearly and never touches another process.
"""

import os
import sys
import threading
import time
import urllib.request
import webbrowser

from . import server


class _Tee:
    def __init__(self, *streams):
        self.streams = streams

    def write(self, data):
        for stream in self.streams:
            try:
                stream.write(data)
                stream.flush()
            except Exception:
                pass
        return len(data)

    def flush(self):
        for stream in self.streams:
            try:
                stream.flush()
            except Exception:
                pass


def _open_when_ready(host, port, expect_app):
    url = "http://%s:%d/api/health" % (host, port)
    for _ in range(80):
        time.sleep(0.25)
        try:
            with urllib.request.urlopen(url, timeout=1.5) as resp:
                import json
                info = json.loads(resp.read().decode("utf-8"))
                if info.get("app") == expect_app:
                    webbrowser.open("http://%s:%d/" % (host, port))
                    return
        except Exception:
            continue
    sys.stderr.write("Server did not become ready in time; open http://%s:%d/ manually.\n" % (host, port))


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    port = server.DEFAULT_PORT
    host = server.DEFAULT_HOST
    if "--port" in args:
        port = int(args[args.index("--port") + 1])
    if "--host" in args:
        host = args[args.index("--host") + 1]
    free, detail = server.port_available(host, port)
    if not free:
        sys.stderr.write(
            "PORT CONFLICT: %s:%d is already in use (%s).\n"
            "Another application was left untouched. Close that application or launch with --port <free port>.\n"
            % (host, port, detail))
        return 2
    data_dir = server.DEFAULT_DATA_DIR
    if "--data-dir" in args:
        data_dir = args[args.index("--data-dir") + 1]
    elif "--db" in args:
        data_dir = os.path.dirname(os.path.abspath(args[args.index("--db") + 1]))
    log_dir = os.path.join(data_dir, "logs")
    os.makedirs(log_dir, exist_ok=True)
    log_file = open(os.path.join(log_dir, "server.log"), "a", encoding="utf-8", buffering=1)
    sys.stdout = _Tee(sys.__stdout__, log_file)
    sys.stderr = _Tee(sys.__stderr__, log_file)
    threading.Thread(target=_open_when_ready, args=(host, port, server.APP_ID), daemon=True).start()
    launch_args = ["--host", host, "--port", str(port), "--no-browser"] + [
        a for a in args if a not in ("--host", host, "--port", str(port))]
    try:
        return server.main(launch_args)
    finally:
        log_file.close()


if __name__ == "__main__":
    sys.exit(main())
