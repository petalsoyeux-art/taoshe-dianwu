"""Password-protected HTTPS-tunnel gateway for disposable trial accounts."""
import argparse
from contextlib import suppress
from functools import lru_cache
from gzip import compress
from hmac import compare_digest
from http.cookies import CookieError, SimpleCookie
from ipaddress import IPv4Network
import json
import mimetypes
from pathlib import Path
from threading import Lock
from time import monotonic, sleep
from urllib.parse import parse_qs, urlsplit
from http.client import HTTPException

from lan_preview import BOOTSTRAP, MAX_BODY, Handler, PreviewServer, Updates
from taoshe_sop.domain import resolve_employee_login

LOGIN = "/api/method/login"
PORTAL_LOGIN = "/api/method/taoshe_sop.api.portal_login"
LOGOUT = "/api/method/logout"
POLL = "/preview-poll"
SESSION = "__Host-taoshe-trial"
PORTAL = Path(__file__).resolve().parents[1] / "taoshe_sop" / "public" / "portal"
ASSET_PREFIX = "/assets/taoshe_sop/portal/"


@lru_cache(maxsize=32)
def read_asset(path, modified):
    data = path.read_bytes()
    return data, compress(data, mtime=0), f'W/"{modified:x}-{len(data):x}"'


class RequestBodyError(ValueError):
    pass


class Gateway(PreviewServer):
    request_queue_size = 128
    def __init__(self, port, upstream, passwords, state):
        self.passwords = passwords
        self.state = state
        self.sessions = {}
        self.lock = Lock()
        super().__init__(("127.0.0.1", port), IPv4Network("127.0.0.0/8"), upstream, Updates())
        self.RequestHandlerClass = InternetHandler

    def register(self, sid):
        with self.lock:
            now = monotonic()
            self.sessions = {key: expires for key, expires in self.sessions.items() if expires > now}
            self.sessions[sid] = now + 12 * 3600

    def has_session(self, sid):
        with self.lock:
            return self.sessions.get(sid, 0) > monotonic()

    def remove_session(self, sid):
        with self.lock:
            self.sessions.pop(sid, None)

    def cursor(self):
        info = self.state.stat()
        return f"{info.st_ino:x}-{info.st_mtime_ns:x}"


class InternetHandler(Handler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        with suppress(BrokenPipeError, ConnectionResetError):
            self.dispatch(False)

    def do_POST(self):
        with suppress(BrokenPipeError, ConnectionResetError):
            self.dispatch(True)

    def read_sid(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except CookieError:
            return ""
        sid = cookie[SESSION].value if SESSION in cookie else ""
        return sid if self.server.has_session(sid) else ""

    def dispatch(self, write):
        self.connection.settimeout(18)
        self.sid = ""
        keepalive = not self.close_connection
        if write:
            # Until the whole body is consumed, an early reply must close the stream.
            self.close_connection = True
        parsed = urlsplit(self.path)
        if not self.path.startswith("/") or parsed.netloc:
            return self.reply(400, {"message": "请求地址无效"})
        path = parsed.path
        login = path in (LOGIN, PORTAL_LOGIN)
        page_authenticated = path in ("/", "/taoshe-work") and bool(self.read_sid())
        if not write and path.startswith(ASSET_PREFIX):
            return self.asset(path[len(ASSET_PREFIX):], bool(parsed.query))
        static = path in ("/", "/taoshe-work") or path.startswith(ASSET_PREFIX)
        if not login and not static:
            self.sid = self.read_sid()
            if not self.sid:
                return self.reply(403, {"message": "请登录"})
            if path == POLL and not write:
                return self.poll()
            if path != LOGOUT and not path.startswith("/api/method/taoshe_sop.api."):
                return self.reply(404, {"message": "找不到页面"})
        elif write and not login:
            return self.reply(405, {"message": "该地址只支持读取"})

        body = None
        if write:
            limit = 8192 if login else MAX_BODY
            try:
                body = self.read_body(limit)
            except OverflowError:
                return self.reply(413, {"message": "提交内容过大，请减少照片大小后重试"})
            except (ValueError, OSError):
                return self.reply(400, {"message": "请求格式无效"})
            self.close_connection = not keepalive
            if login:
                if self.headers.get_content_type() != "application/json":
                    return self.reply(415, {"message": "请使用网页登录"})
                body = self.login_payload(body, initials_only=path == PORTAL_LOGIN)
                if body is None:
                    return self.reply(401, {"message": "账号或密码不正确，请核对员工列表中的登录账号"})
        elif login:
            return self.reply(405, {"message": "请使用网页登录"})
        try:
            status, headers, data = self.backend(self.command, LOGIN if login else self.path, body)
        except (OSError, HTTPException):
            return self.reply(502, {"message": "试跑后台暂不可用"})
        cookie = ""
        if status == 200 and login:
            cookies = SimpleCookie(headers.get("Set-Cookie", ""))
            if "sid" not in cookies:
                return self.reply(502, {"message": "后台未建立登录会话"})
            sid = cookies["sid"].value
            self.server.register(sid)
            cookie = f"{SESSION}={sid}; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age=43200"
        elif status == 200 and path == LOGOUT:
            self.server.remove_session(self.sid)
            cookie = f"{SESSION}=; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age=0"
        elif status == 200 and path == BOOTSTRAP:
            payload = json.loads(data)
            payload["message"]["preview_poll"] = True
            data = json.dumps(payload, ensure_ascii=False).encode()
        elif status == 200 and path in ("/", "/taoshe-work") and not page_authenticated:
            data = data.replace(b"<body>", b'<body data-login-ready="true">', 1)
        self.reply(status, data, headers.get("Content-Type"), cookie)

    def read_body(self, limit):
        transfer = self.headers.get("Transfer-Encoding", "").lower().strip()
        if transfer:
            if transfer != "chunked" or "Content-Length" in self.headers:
                raise RequestBodyError
            chunks = bytearray()
            while True:
                line = self.rfile.readline(128)
                if not line.endswith(b"\r\n"):
                    raise RequestBodyError
                size = int(line.split(b";", 1)[0].strip(), 16)
                if size < 0:
                    raise RequestBodyError
                if not size:
                    trailer_size = 0
                    while True:
                        trailer = self.rfile.readline(8192)
                        trailer_size += len(trailer)
                        if not trailer.endswith(b"\r\n") or trailer_size > 8192:
                            raise RequestBodyError
                        if trailer == b"\r\n":
                            return bytes(chunks)
                if len(chunks) + size > limit:
                    raise OverflowError
                chunks.extend(self.read_exact(size))
                if self.read_exact(2) != b"\r\n":
                    raise RequestBodyError
        size = int(self.headers.get("Content-Length", "0"))
        if size < 0:
            raise RequestBodyError
        if size > limit:
            raise OverflowError
        return self.read_exact(size)

    def read_exact(self, size):
        data = self.rfile.read(size)
        if len(data) != size:
            raise RequestBodyError
        return data

    def asset(self, name, versioned):
        if "/" in name or Path(name).suffix not in (".js", ".css"):
            return self.reply(404, {"message": "找不到页面"})
        path = PORTAL / name
        try:
            plain, packed, etag = read_asset(path, path.stat().st_mtime_ns)
        except OSError:
            return self.reply(404, {"message": "找不到页面"})
        accepts_gzip = any(item.strip() in ("gzip", "gzip;q=1")
                           for item in self.headers.get("Accept-Encoding", "").split(","))
        fresh = self.headers.get("If-None-Match") == etag
        content = b"" if fresh else packed if accepts_gzip else plain
        self.send_response(304 if fresh else 200)
        self.send_header("Content-Type", mimetypes.guess_type(name)[0] or "text/javascript")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "public, max-age=86400" if versioned else "public, max-age=120")
        self.send_header("Vary", "Accept-Encoding")
        self.send_header("ETag", etag)
        if not fresh:
            self.send_header("Content-Length", str(len(content)))
            if accepts_gzip:
                self.send_header("Content-Encoding", "gzip")
        self.end_headers()
        if not fresh:
            self.wfile.write(content)

    def backend(self, method, path, body=None):
        if "Cookie" in self.headers:
            del self.headers["Cookie"]
        if getattr(self, "sid", None):
            self.headers["Cookie"] = "sid=" + self.sid
        return super().backend(method, path, body)

    def login_payload(self, body, *, initials_only=False):
        try:
            value = json.loads(body)
            account, supplied = value["usr"], value["pwd"]
            if (not isinstance(account, str) or not 1 <= len(account.strip()) <= 256
                    or not isinstance(supplied, str)):
                return None
            staff = json.loads(self.server.state.read_text(encoding="utf-8"))["Taoshe Staff"].values()
        except (OSError, ValueError, TypeError, KeyError):
            return None
        account = resolve_employee_login(staff, account, initials_only=initials_only)
        if not account:
            return None
        expected = self.server.passwords.get(account)
        if expected is None:
            return json.dumps({"usr": account, "pwd": supplied, "managed_only": True}).encode()
        if not compare_digest(supplied.encode("utf-8"), expected.encode("utf-8")):
            return None
        return json.dumps({"usr": account, "pwd": "local-demo-only"}).encode()

    def poll(self):
        if not self.server.updates.watchers.acquire(blocking=False):
            return self.reply(503, {"message": "同步连接较多，请重试"})
        try:
            status, _, _ = self.backend("GET", BOOTSTRAP)
            if status != 200:
                return self.reply(403, {"message": "请重新登录"})
            requested = parse_qs(urlsplit(self.path).query).get("cursor", [""])[0]
            end = monotonic() + 15
            current = self.server.cursor()
            while current == requested and monotonic() < end:
                sleep(0.25)
                current = self.server.cursor()
            self.reply(200, {"message": {"cursor": current}})
        except (OSError, HTTPException):
            self.reply(502, {"message": "试跑后台暂不可用"})
        finally:
            self.server.updates.watchers.release()

    def reply(self, status, data, content_type=None, cookie=""):
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type or "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(data)))
        if self.close_connection:
            self.send_header("Connection", "close")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18098)
    parser.add_argument("--upstream", type=int, default=18094)
    parser.add_argument("--passwords", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    args = parser.parse_args()
    passwords = json.loads(args.passwords.read_text(encoding="utf-8"))
    if not args.state.is_file() or not passwords or not all(len(value) >= 16 for value in passwords.values()):
        parser.error("A persistent trial state and unique strong trial passwords are required.")
    with Gateway(args.port, args.upstream, passwords, args.state) as server:
        print(f"http://127.0.0.1:{server.server_port}/taoshe-work", flush=True)
        server.serve_forever()
