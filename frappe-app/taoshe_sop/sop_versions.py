import json
from functools import lru_cache
from importlib.resources import files

import frappe

from .domain import now, task_key

REVISION = "Taoshe SOP Revision"
FIELDS = ["revision", "content", "published_at", "publisher_name", "change_note"]
TEMPLATE_CONTENT = ("title", "instructions", "photo_count", "department", "position", "shift",
                    "starts_at", "ends_at", "assignment", "enabled", "target_access_levels")


@lru_cache(maxsize=1)
def catalog_source():
    catalog = json.loads(files(__package__).joinpath("catalog.v1.json").read_text(encoding="utf-8"))
    return {row["code"]: row for row in catalog["templates"]}


def instructions(row):
    return "\n".join([
        row["steps"],
        *([f"拍摄要求　{row['shots']}"] if row["photo_count"] else []),
        f"凭据　{row['other_evidence']}", f"复核　{row['reviewer']}",
    ])


def baseline(content):
    return {**content, "version": 1, "publisher_name": "原始 SOP", "change_note": "初始版本"}


def public(row):
    return {**json.loads(row.content), "version": row.revision, "published_at": row.published_at,
            "publisher_name": row.publisher_name, "change_note": row.change_note}


def latest(site, code, *, lock=False):
    return frappe.db.get_value(REVISION, {"site": site, "sop_code": code}, FIELDS,
                               as_dict=True, order_by="revision desc", for_update=lock)


def library(site):
    source = catalog_source()
    versions = frappe.get_all(REVISION, filters={"site": site, "sop_code": ["in", list(source)]},
                              fields=["sop_code", *FIELDS], order_by="revision asc")
    current = {row.sop_code: row for row in versions}
    return [public(current[code]) if code in current else baseline(content) for code, content in source.items()]


def history(site, code, initial):
    rows = frappe.get_all(REVISION, filters={"site": site, "sop_code": code},
                          fields=FIELDS, order_by="revision desc")
    return [public(row) for row in rows] or [baseline(initial)]


def _add(site, code, number, content, author=None, note="初始版本"):
    key = task_key("sop-revision", site, code, str(number), "")
    frappe.get_doc({
        "doctype": REVISION, "site": site, "sop_code": code, "revision": number,
        "content": json.dumps(content, ensure_ascii=False), "published_at": now().isoformat() if author else "",
        "published_by": author.user if author else None,
        "publisher_name": author.display_name if author else "原始 SOP", "change_note": note,
    }).insert(set_name=key, ignore_permissions=True, ignore_if_duplicate=True)
    return key


def publish(site, code, original, content, expected, author, note):
    # Version 1 is also the per-standard lock used by simultaneous publications.
    first = task_key("sop-revision", site, code, "1", "")
    if not frappe.db.exists(REVISION, first):
        _add(site, code, 1, original)
    frappe.get_doc(REVISION, first, for_update=True)
    current = latest(site, code, lock=True)
    if current.revision != expected:
        raise ValueError("已有更新的 SOP 版本，请返回刷新后再发布")
    if json.loads(current.content) == content:
        return public(current)
    number = current.revision + 1
    _add(site, code, number, content, author, note)
    return {**content, "version": number}


def task_standard(task, cache=None, *, lock=False):
    code = task.get("sop_code")
    if not code or task.get("task_kind") == "correction" or task.get("status") not in ("todo", "returned"):
        return {}
    key = (task.get("site"), code)
    if cache is not None:
        if key not in cache:
            cache[key] = latest(*key)
        current = cache[key]
    else:
        current = latest(*key, lock=lock)
    if not current or current.revision <= (task.get("sop_version") or 1):
        return {}
    content = json.loads(current.content)
    return {"title": content["title"], "instructions": instructions(content) if code in catalog_source()
            else content["instructions"], "photo_count": content["photo_count"], "sop_version": current.revision}
