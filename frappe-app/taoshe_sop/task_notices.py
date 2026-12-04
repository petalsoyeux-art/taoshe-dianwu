from datetime import timedelta
from hashlib import sha256
import re
from secrets import token_urlsafe

import frappe

from .domain import may_view, now, task_key

NOTICE = "Taoshe Task Notice"
DEVICE = "Taoshe Notice Device"
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")


def emit(task, recipient, kind, generation="", reason=""):
    key = task_key("notice", task.name, kind, recipient, generation)
    if frappe.db.exists(NOTICE, key):
        return
    frappe.get_doc({
        "doctype": NOTICE, "recipient": recipient, "task": task.name,
        "task_title": task.title, "kind": kind, "reason": reason, "is_read": 0,
    }).insert(set_name=key, ignore_permissions=True, ignore_if_duplicate=True)
    publish = getattr(frappe, "publish_realtime", None)
    if publish:
        publish("taoshe_portal_changed", {}, user=recipient, after_commit=True)


def _message_title(value):
    title = value.strip() if isinstance(value, str) else ""
    return "" if title.casefold() in ("null", "undefined") else title


def inbox(actor, limit=100):
    recipient = actor.user
    entries = frappe.get_all(
        NOTICE, filters={"recipient": recipient},
        fields=["name as id", "task as task_id", "task_title", "kind", "reason", "is_read", "creation"],
        order_by="creation desc, name desc", limit_page_length=limit + 1,
    )
    page = entries[:limit]
    missing = [entry for entry in page if not _message_title(entry.task_title)]
    if missing:
        from . import api

        task_ids = list({entry.task_id for entry in missing if entry.task_id})
        tasks = api.rows(api.TASK, {"name": ["in", task_ids]}, api.TASK_LIST_FIELDS) if task_ids else []
        people = api.task_people(tasks)
        titles = {task.name: _message_title(task.title) for task in tasks
                  if may_view(actor, task, people.get(task.staff))}
        for entry in missing:
            entry.task_title = titles.get(entry.task_id) or "任务名称暂不可用"
    return {"entries": page, "unread": frappe.db.count(NOTICE, {"recipient": recipient, "is_read": 0}),
            "has_more": len(entries) > limit}


def mark_read(recipient, notice_id):
    if not frappe.db.exists(NOTICE, {"name": notice_id, "recipient": recipient}):
        frappe.throw("无权访问该消息", frappe.PermissionError)
    frappe.db.set_value(NOTICE, notice_id, "is_read", 1, update_modified=False)


def _token_digest(value):
    if not isinstance(value, str) or TOKEN.fullmatch(value) is None:
        return None
    return sha256(value.encode("ascii")).hexdigest()


def register_device(recipient):
    token = token_urlsafe(32)
    frappe.get_doc({
        "doctype": DEVICE, "recipient": recipient,
        "expires_at": (now() + timedelta(days=30)).isoformat(),
    }).insert(set_name=_token_digest(token), ignore_permissions=True)
    return token


def revoke_device(recipient, token):
    key = _token_digest(token)
    if key and frappe.db.exists(DEVICE, {"name": key, "recipient": recipient}):
        frappe.db.set_value(DEVICE, key, "expires_at", now().isoformat(), update_modified=False)


def device_events(token):
    key = _token_digest(token)
    device = frappe.db.get_value(DEVICE, key, ["recipient", "expires_at"], as_dict=True) if key else None
    staff = frappe.db.get_value("Taoshe Staff", {"user": device.recipient},
                                ["name", "app_disabled"], as_dict=True) if device else None
    if not device or device.expires_at <= now().isoformat() or not staff or staff.app_disabled or not (
        frappe.db.get_value("User", device.recipient, "enabled")
    ):
        frappe.throw("消息同步已失效，请重新登录", frappe.AuthenticationError)
    # Device credentials alone deliberately reveal only opaque event IDs and types.
    return frappe.get_all(
        NOTICE, filters={"recipient": device.recipient, "is_read": 0},
        fields=["name as id", "kind"], order_by="creation desc, name desc", limit_page_length=100,
    )
