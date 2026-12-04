"""Expiration of photos submitted by the mini program."""
import json
from datetime import timedelta

import frappe

from .domain import now


SUBMISSION = "Taoshe Submission"
TASK = "Taoshe SOP Task"
MINIPROGRAM = "miniprogram"
RETENTION = timedelta(days=30)


def expiration(source, submitted_at, photos):
    if source == MINIPROGRAM and photos:
        return (submitted_at + RETENTION).isoformat()
    return None


def expired(attempt, at):
    deadline = attempt.get("photo_expires_at")
    return bool(attempt.get("photos_deleted_at") or (deadline and deadline <= at.isoformat()))


def purge_expired_photos(at=None):
    cutoff = (at or now()).isoformat()
    return _purge(SUBMISSION, "photos", cutoff) + _purge(TASK, "inspection_photos", cutoff)


def _purge(doctype, photo_field, cutoff):
    due = frappe.get_all(doctype, filters=[
        ["photo_expires_at", "is", "set"], ["photo_expires_at", "<=", cutoff],
    ], fields=["name"], order_by="photo_expires_at asc, name asc", limit_page_length=100)
    purged = 0
    for row in due:
        try:
            entry = frappe.db.get_value(doctype, row.name, [photo_field, "photo_expires_at"],
                                        as_dict=True, for_update=True)
            if not entry or not entry.photo_expires_at or entry.photo_expires_at > cutoff:
                continue
            files = json.loads(entry.get(photo_field) or "[]")
            if files:
                attached = frappe.get_all("File", filters={"name": ["in", files], "is_private": 1,
                    "attached_to_doctype": doctype, "attached_to_name": row.name}, fields=["name"])
                for photo in attached:
                    frappe.delete_doc("File", photo.name, ignore_permissions=True, delete_permanently=True)
            frappe.db.set_value(doctype, row.name, {photo_field: "[]", "photos_deleted_at": cutoff,
                                "photo_expires_at": None}, update_modified=False)
            frappe.db.commit()
            purged += 1
        except Exception:
            frappe.db.rollback()
            frappe.log_error(title="陶舍店务照片清理失败", message=frappe.get_traceback())
            frappe.db.commit()
    return purged
