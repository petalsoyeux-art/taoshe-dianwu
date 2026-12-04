"""Expose the existing loopback demo to its Wi-Fi subnet and relay update events."""
import argparse
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address, IPv4Network
import json
from threading import BoundedSemaphore, Condition, Thread
from urllib.parse import urlsplit

BOOTSTRAP = "/api/method/taoshe_sop.api.bootstrap"
EVENTS = "/preview-events"
MAX_BODY = 16 * 1024 * 1024
REQUEST_HEADERS = {"Accept", "Content-Type", "Cookie", "X-Frappe-CSRF-Token"}


class Updates:
    def __init__(self):
        self.signal = Condition()
        self.revision = 0
        self.watchers = BoundedSemaphore(32)

    def changed(self):
        with self.signal:
            self.revision += 1
            self.signal.notify_all()


class PreviewServer(ThreadingHTTPServer):
    def __init__(self, address, subnet, upstream, updates):
        self.subnet = subnet
        self.upstream = upstream
        self.updates = updates
        super().__init__(address, Handler)

    def verify_request(self, request, client_address):
        return IPv4Address(client_address[0]) in self.subnet


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        try:
            if urlsplit(self.path).path == EVENTS:
                self.subscribe()
            else:
                self.forward()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self):
        try:
            self.forward()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def backend(self, method, path, body=None):
        connection = HTTPConnection("127.0.0.1", self.server.upstream, timeout=15)
        try:
            headers = {name: self.headers[name] for name in REQUEST_HEADERS if name in self.headers}
            connection.request(method, path, body, headers)
            response = connection.getresponse()
            return response.status, response.headers, response.read()
        finally:
            connection.close()

    def forward(self):
        if not self.path.startswith("/") or self.path.startswith("//"):
            return self.send_error(400)
        content = None
        if self.command == "POST":
            try:
                size = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                return self.send_error(400)
            if not 0 <= size <= MAX_BODY:
                return self.send_error(413)
            content = self.rfile.read(size)
        try:
            status, headers, data = self.backend(self.command, self.path, content)
        except (OSError, HTTPException):
            return self.send_error(502, "Local preview unavailable")

        path = urlsplit(self.path).path
        if path == BOOTSTRAP and status == 200:
            account = json.loads(data)
            account["message"]["preview_realtime"] = True
            data = json.dumps(account, ensure_ascii=False).encode()
        if status == 200 and self.command == "POST" and path.startswith("/api/method/taoshe_sop.api."):
            self.server.updates.changed()

        self.send_response(status)
        for name in ("Content-Type", "Set-Cookie"):
            for value in headers.get_all(name, []):
                self.send_header(name, value)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def subscribe(self):
        updates = self.server.updates
        if not updates.watchers.acquire(blocking=False):
            return self.send_error(503)
        try:
            try:
                status, _, _ = self.backend("GET", BOOTSTRAP)
            except (OSError, HTTPException):
                return self.send_error(502)
            if status != 200:
                return self.send_error(403)

            self.connection.settimeout(18)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            with updates.signal:
                revision = updates.revision
            self.flush_event(b"event: ready\ndata: {}\n\n")
            while True:
                with updates.signal:
                    updated = updates.signal.wait_for(lambda: updates.revision != revision, timeout=12)
                    revision = updates.revision
                if not updated:
                    status, _, _ = self.backend("GET", BOOTSTRAP)
                    if status != 200:
                        return
                self.flush_event(b"event: changed\ndata: {}\n\n" if updated else b": keepalive\n\n")
        except (OSError, HTTPException):
            return
        finally:
            updates.watchers.release()

    def flush_event(self, event):
        self.wfile.write(event)
        self.wfile.flush()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind", type=IPv4Address, required=True)
    parser.add_argument("--subnet", type=IPv4Network, required=True)
    parser.add_argument("--port", type=int, default=18091)
    parser.add_argument("--upstream", type=int, default=18091)
    parser.add_argument("--also-loopback", action="store_true")
    args = parser.parse_args()
    if args.bind not in args.subnet or args.bind.is_unspecified or args.subnet.prefixlen < 16:
        parser.error("Use a specific Wi-Fi address and its local subnet")
    if args.also_loopback and (args.bind.is_loopback or args.port == args.upstream):
        parser.error("Loopback and upstream must have separate addresses")
    updates = Updates()
    with PreviewServer((str(args.bind), args.port), args.subnet, args.upstream, updates) as server:
        if args.also_loopback:
            with PreviewServer(("127.0.0.1", args.port), IPv4Network("127.0.0.0/8"),
                               args.upstream, updates) as local:
                worker = Thread(target=local.serve_forever, daemon=True)
                worker.start()
                try:
                    print(f"http://{args.bind}:{server.server_port}/taoshe-work", flush=True)
                    server.serve_forever()
                finally:
                    local.shutdown()
        else:
            print(f"http://{args.bind}:{server.server_port}/taoshe-work", flush=True)
            server.serve_forever()
