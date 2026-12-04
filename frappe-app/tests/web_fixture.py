"""Local browser QA using the real portal and API with disposable in-memory records."""
import argparse
import base64
import json
import mimetypes
from collections import defaultdict
from datetime import date, datetime, timedelta
from hashlib import pbkdf2_hmac
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from secrets import compare_digest, token_hex, token_urlsafe
import sys
from tempfile import NamedTemporaryFile
from types import ModuleType
from urllib.parse import parse_qs, urlsplit

from taoshe_sop.domain import SHANGHAI, resolve_employee_login


class Record(dict):
    def __getattr__(self, key):
        return self.get(key)

    def __setattr__(self, key, value):
        self[key] = value

    def db_set(self, fields, value=None, **_kwargs):
        self.update(fields if isinstance(fields, dict) else {fields: value})

    def save(self, **_kwargs):
        previous = self.get("modified")
        stamp = api.now()
        if previous:
            stamp = max(stamp, datetime.fromisoformat(previous) + timedelta(microseconds=1))
        self["modified"] = stamp.isoformat()
        return self


class AccessError(Exception):
    pass


def throw(message, problem=ValueError):
    raise problem(message)


frappe = ModuleType("frappe")


def whitelist(*, methods, **_kwargs):
    def decorate(handler):
        handler.allowed_methods = methods
        return handler
    return decorate


frappe.whitelist = whitelist
frappe.AuthenticationError = frappe.PermissionError = AccessError
frappe.throw = throw
frappe.conf = {}
frappe.utils = Record(cint=int)
frappe.session = Record()
frappe.request = Record()
expiring_cache = {}


def cache_get(key):
    entry = expiring_cache.get(key)
    return entry[0] if entry and api.now() < entry[1] else None


def cache_set(key, value, expires_in_sec):
    expiring_cache[key] = (value, api.now() + timedelta(seconds=expires_in_sec))


frappe.cache = Record(get_value=cache_get, set_value=cache_set)
file_manager = ModuleType("frappe.utils.file_manager")
file_manager.save_file = lambda *_args, **_kwargs: None
sessions = ModuleType("frappe.sessions")
sessions.get_csrf_token = lambda: "preview-csrf"
sys.modules.update({"frappe": frappe, "frappe.utils.file_manager": file_manager, "frappe.sessions": sessions})
from taoshe_sop import api, inspections  # noqa: E402

database = defaultdict(dict)
logins = {}
events = []
data_path = None
SEED_ACCOUNTS = {"owner", "store", "front", "rooms", "chef", "guard"}
frappe.publish_realtime = lambda name, data, **meta: events.append((name, meta))


def filter_matches(row, filters):
    clauses = filters.items() if isinstance(filters, dict) else (
        (key, (operator, value)) for key, operator, value in (filters or ())
    )
    for key, value in clauses:
        field = row.get(key)
        if isinstance(value, (list, tuple)):
            operation, argument = value
            if operation == "in" and field not in argument:
                return False
            if operation == "between" and not str(argument[0]) <= str(field) <= str(argument[1]):
                return False
            if operation == "<" and not str(field) < str(argument):
                return False
            if operation == "<=" and (field is None or str(field) > str(argument)):
                return False
            if operation == "is" and (field not in (None, "")) != (argument == "set"):
                return False
        elif field != value:
            return False
    return True


def get_all(kind, filters=None, fields=None, order_by=None, limit_page_length=None, limit_start=0, **_kwargs):
    result = [row for row in database[kind].values() if filter_matches(row, filters)]
    for part in reversed((order_by or "").split(", ")):
        if part:
            field, direction = part.split()
            result.sort(key=lambda row: str(row.get(field) or ""), reverse=direction == "desc")
    result = result[limit_start:]
    if limit_page_length:
        result = result[:limit_page_length]
    if not fields or fields == ["*"]:
        return result
    return [Record({field.split(" as ")[-1]: row.get(field.split(" as ")[0]) for field in fields}) for row in result]


def get_value(kind, selector, fields, order_by=None, **_kwargs):
    if isinstance(selector, dict):
        values = get_all(kind, selector, order_by=order_by)
        row = values[0] if values else None
    else:
        row = database[kind].get(selector)
    if row is None:
        return None
    if isinstance(fields, str):
        return row.get(fields)
    return row if fields == ["*"] else Record({field: row.get(field) for field in fields})


def exists(kind, selector):
    return bool(get_all(kind, selector)) if isinstance(selector, dict) else selector in database[kind]


def set_value(kind, key, field, value=None, **_kwargs):
    database[kind][key].db_set(field, value)


def trial_password_hash(password, salt):
    digest = pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 600_000)
    return salt + ":" + digest.hex()


def matches_seed_password(account, password):
    if password == "local-demo-only":
        return True
    if data_path is None:
        return False
    try:
        configured = json.loads(data_path.with_name("internet-passwords.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    expected = configured.get(account) if isinstance(configured, dict) else None
    return isinstance(expected, str) and compare_digest(password.encode(), expected.encode())


def verify_preview_login(payload, *, initials_only=False):
    account, password = payload.get("usr"), payload.get("pwd")
    if (not isinstance(account, str) or not 1 <= len(account.strip()) <= 256
            or not isinstance(password, str) or not 1 <= len(password) <= 128):
        return None
    users = database["User"]
    account = account.strip()
    if initials_only or account.lower() not in users:
        account = resolve_employee_login(database[api.STAFF].values(), account, initials_only=initials_only)
        if not account:
            return None
    account = account.lower()
    user = users.get(account)
    staff = get_value(api.STAFF, {"user": account}, ["app_disabled"])
    if not user or not user.enabled or staff is None or staff.app_disabled:
        return None
    saved = user.get("trial_password_hash")
    if saved:
        salt = saved.split(":", 1)[0]
        if compare_digest(saved, trial_password_hash(password, salt)):
            return account
    elif (payload.get("managed_only") is not True and account in SEED_ACCOUNTS
          and matches_seed_password(account, password)):
        return account
    return None


def get_doc(kind, name=None, **_kwargs):
    if isinstance(kind, str):
        if name not in database[kind]:
            raise ValueError("找不到该记录")
        return database[kind][name]

    def insert(set_name=None, **_options):
        records = database[kind["doctype"]]
        fields = dict(kind)
        if kind["doctype"] == "User":
            key = fields["email"].lower()
            if key in records:
                throw("该登录邮箱已存在，请使用另一个邮箱")
            password = fields.pop("new_password")
            fields["trial_password_hash"] = trial_password_hash(password, token_hex(16))
        else:
            key = set_name or str(len(records) + 1)
        issued = api.now().isoformat()
        return records.setdefault(key, Record(fields, name=key, creation=issued, modified=issued))

    return Record(insert=insert, flags=Record())


def photo(name, content, attached_to_doctype=None, attached_to_name=None, *, is_private=0):
    result = Record(name=name, get_content=lambda: content, attached_to_doctype=attached_to_doctype,
                    attached_to_name=attached_to_name, is_private=is_private)
    database["File"][name] = result
    return result


def save_preview_data(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    snapshot = {
        kind: ({key: {"content": base64.b64encode(row.get_content()).decode(),
                      "attached_to_doctype": row.attached_to_doctype, "attached_to_name": row.attached_to_name,
                      "is_private": row.is_private} for key, row in values.items()}
               if kind == "File" else values)
        for kind, values in database.items()
    }
    with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as target:
        json.dump(snapshot, target, ensure_ascii=False, default=str)
        draft = Path(target.name)
    draft.replace(path)


def load_preview_data(path):
    stored = json.loads(path.read_text(encoding="utf-8"))
    database.clear()
    for kind, values in stored.items():
        for key, fields in values.items():
            if kind == "File":
                if isinstance(fields, str):
                    photo(key, base64.b64decode(fields))
                else:
                    photo(key, base64.b64decode(fields["content"]), fields["attached_to_doctype"],
                          fields["attached_to_name"], is_private=fields["is_private"])
            else:
                row = Record(fields)
                if row.get("service_date"):
                    row["service_date"] = date.fromisoformat(row["service_date"])
                database[kind][key] = row


frappe.get_all = get_all
frappe.get_doc = get_doc
frappe.db = Record(exists=exists, get_value=get_value, set_value=set_value,
                   count=lambda kind, filters: sum(filter_matches(row, filters) for row in database[kind].values()),
                   commit=lambda: None, rollback=lambda: None)
frappe.delete_doc = lambda kind, name, **_kwargs: database[kind].pop(name, None)
api.save_file = photo


def add_staff(user, name, position, department, access, site="西站店", supervisor=None):
    database["User"][user] = Record(name=user, enabled=1)
    database[api.STAFF][user] = Record(
        name=user, user=user, display_name=name, position=position, department=department,
        access_level=access, site=site, inspection_supervisor=supervisor, modified=api.now().isoformat(),
    )


def seed(clock=None):
    database.clear()
    logins.clear()
    events.clear()
    expiring_cache.clear()
    if clock:
        api.now = inspections.now = lambda: clock[0]
    add_staff("owner", "演示总经理", "总经理", "综合部", "owner", site="")
    add_staff("store", "演示店长", "店长", "综合部", "manager")
    add_staff("front", "演示前厅经理", "前厅经理", "前厅部", "department_manager")
    add_staff("rooms", "演示客房经理", "客房经理", "客房部", "department_manager")
    add_staff("chef", "演示厨师长", "厨师长", "餐饮部", "supervisor")
    add_staff("guard", "演示安保", "安保", "前厅部", "employee")
    inspections.dispatch_day(api.now())
    database[api.TASK]["preview-task"] = Record(
        name="preview-task", title="交班编号登记", instructions="在完成说明中填入交班编号。",
        staff="guard", user="guard", site="西站店", position="安保", department="前厅部",
        shift="早班", status="todo", photo_count=0, location="门岗", service_date=api.now().date(),
        opens=(api.now() - timedelta(minutes=25)).isoformat(),
        due=(api.now() + timedelta(hours=2)).isoformat(), creation=api.now().isoformat(),
    )


ROOT = Path(__file__).resolve().parents[1] / "taoshe_sop"
ROUTES = {
    "bootstrap", "prepare_inspection_day", "prepare_daily_work", "daily_work", "mobile_overview", "prepare_mobile_overview", "mobile_review",
    "explain_late", "decide_late", "late_history",
    "state", "task_inbox", "read_task_notice", "notice_task", "submit", "review", "excuse", "evidence",
    "owner_work", "sop_catalog", "sop_history", "publish_sop", "create_correction",
    "inspection_evidence", "correction_history", "create_assessment", "staff_management", "authorize_photo_upload",
    "save_staff", "disable_staff", "save_shift", "set_inspection_supervisor", "photo_location_clock", "upload_task_photo_batch",
}
EPHEMERAL_ACTIONS = {"authorize_photo_upload", "upload_task_photo_batch"}


class PreviewServer(HTTPServer):
    watched_minute = None

    def service_actions(self):
        minute = api.now().replace(second=0, microsecond=0)
        if minute == self.watched_minute:
            return
        self.watched_minute = minute
        for key, (_, expiry) in tuple(expiring_cache.items()):
            if expiry <= minute:
                expiring_cache.pop(key, None)
        previous = len(database[api.TASK]), len(database[api.notices.NOTICE])
        inspections.dispatch_day(api.now())
        purged = api.photo_retention.purge_expired_photos(api.now())
        if data_path and (purged or previous != (len(database[api.TASK]), len(database[api.notices.NOTICE]))):
            save_preview_data(data_path)


class Handler(BaseHTTPRequestHandler):
    def send(self, status, body, *, content_type="application/json; charset=utf-8", cookie=""):
        content = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False, default=str).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        self.handle_request("GET")

    def do_POST(self):
        self.handle_request("POST")

    def log_message(self, *_args):
        pass

    def handle_request(self, method):
        parsed = urlsplit(self.path)
        route = parsed.path
        payload = {key: value[0] for key, value in parse_qs(parsed.query).items()}
        if method == "POST":
            payload.update(json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}"))
        if route in ("/", "/taoshe-work"):
            return self.send(200, (ROOT / "www/taoshe-work.html").read_bytes(), content_type="text/html; charset=utf-8")
        if route.startswith("/assets/taoshe_sop/portal/"):
            name = route.rsplit("/", 1)[1]
            resource = ROOT / "public/portal" / name
            if resource.is_file():
                return self.send(200, resource.read_bytes(), content_type=mimetypes.guess_type(name)[0] or "text/plain")
        cookie = SimpleCookie(self.headers.get("Cookie", ""))
        sid = cookie["sid"].value if "sid" in cookie else ""
        frappe.session.user = logins.get(sid, "Guest")
        if route in ("/api/method/login", "/api/method/taoshe_sop.api.portal_login") and method == "POST":
            account = verify_preview_login(payload, initials_only=route.endswith(".portal_login"))
            if not account:
                return self.send(401, {"message": "账号或密码不正确，请核对员工列表中的登录账号"})
            secret = token_urlsafe(24)
            logins[secret] = account
            return self.send(200, {"message": "Logged In"}, cookie=f"sid={secret}; HttpOnly; SameSite=Lax; Path=/")
        if frappe.session.user == "Guest":
            return self.send(403, {"message": "请登录"})
        if method == "POST" and self.headers.get("X-Frappe-CSRF-Token") != "preview-csrf":
            return self.send(403, {"message": "会话凭证不正确"})
        if route == "/api/method/logout":
            logins.pop(sid, None)
            return self.send(200, {"message": "Logged Out"}, cookie="sid=; Max-Age=0; Path=/")
        action = route.rsplit(".", 1)[-1]
        if action not in ROUTES:
            return self.send(404, {"message": "请求不存在"})
        handler = getattr(api, action)
        if method not in handler.allowed_methods:
            return self.send(405, {"message": "该请求方式不受支持"})
        try:
            result = handler(**payload)
            if data_path and method == "POST" and action not in EPHEMERAL_ACTIONS:
                save_preview_data(data_path)
            return self.send(200, {"message": result})
        except AccessError as error:
            return self.send(403, {"message": str(error)})
        except (ValueError, TypeError) as error:
            return self.send(417, {"message": str(error)})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18091)
    parser.add_argument("--time", help="可选的固定演示起始时刻。默认使用真实北京时间。")
    parser.add_argument("--data", type=Path, help="将本机演示数据保存在指定文件。")
    args = parser.parse_args()
    if args.time:
        local = api.now()
        fixed = datetime.fromisoformat(local.date().isoformat() + "T" + args.time).replace(tzinfo=SHANGHAI)
        started = datetime.now(SHANGHAI)
        api.now = inspections.now = lambda: fixed + (datetime.now(SHANGHAI) - started)
    data_path = args.data
    if data_path and data_path.is_file():
        load_preview_data(data_path)
    else:
        seed()
        if data_path:
            save_preview_data(data_path)
    print(f"http://127.0.0.1:{args.port}/taoshe-work", flush=True)
    PreviewServer(("127.0.0.1", args.port), Handler).serve_forever()
