import base64
import binascii
import json
import re
from datetime import date, datetime, time, timedelta

import frappe
from frappe.utils.file_manager import save_file

from .domain import (ACCESS_LEVELS, DEPARTMENTS, SHANGHAI, assignment, minimum_photo_count,
                     may_assign, may_configure_schedule, may_dispatch_task, may_publish, may_review,
                     may_review_late, may_schedule_shift, may_view, may_view_all, may_view_team_tasks,
                     now, photo_locations, resolve_employee_login, task_key, timely, window)
from .photo_site import (SITE as PHOTO_SITE, UPLOAD_TICKET_SECONDS,
                         authorize_upload, verify_position, verify_upload_ticket)
from . import staff_admin as accounts
from . import task_notices as notices
from . import sop_versions as sops
from . import inspections, wechat_media
from . import photo_retention

TASK = "Taoshe SOP Task"
STAFF = "Taoshe Staff"
TEMPLATE = "Taoshe SOP Template"
SHIFT = "Taoshe Shift"
SUBMISSION = photo_retention.SUBMISSION
IMAGE_LIMIT = 2 * 1024 * 1024
MAX_INSPECTION_PHOTOS = 5
STAGED_PHOTO_SECONDS = 60 * 60
STAFF_FIELDS = ["name", "user", "display_name", "position", "department", "site", "access_level", "staff_admin", "app_disabled", "inspection_supervisor"]
TASK_LIST_FIELDS = ["name", "title", "position", "staff", "user", "department", "site", "service_date",
                    "opens", "due", "status", "task_kind", "late_state", "inspection_slot",
                    "inspection_reviewer", "assignee_access_level", "issued_by",
                    "sop_code", "sop_version", "photo_count", "accepted_at"]
TEMPLATE_SCOPE = ("site", "department", "position")


def profile(*, lock=False):
    if not frappe.session.user or frappe.session.user == "Guest":
        frappe.throw("请登录", frappe.AuthenticationError)
    staff = frappe.db.get_value(STAFF, {"user": frappe.session.user},
                                STAFF_FIELDS, as_dict=True, for_update=lock)
    if staff and staff.get("app_disabled"):
        frappe.throw("该员工 App 账号已停用", frappe.PermissionError)
    if not staff or staff.access_level not in ACCESS_LEVELS or (
        not staff.site and staff.access_level != "owner"
    ):
        frappe.throw("该账号尚未配置陶舍酒店员工权限", frappe.PermissionError)
    return staff


def task_with_assignee(name, staff, *, reviewer=False, lock=False):
    task = frappe.get_doc(TASK, name, for_update=lock)
    assignee = frappe.db.get_value(STAFF, task.staff, STAFF_FIELDS, as_dict=True) if task.staff else None
    allowed = may_review(staff, task, assignee) if reviewer else may_view(staff, task, assignee)
    if not allowed:
        frappe.throw("无权访问此任务", frappe.PermissionError)
    return task, assignee


def authorized_task(name, staff, *, reviewer=False, lock=False):
    task, _ = task_with_assignee(name, staff, reviewer=reviewer, lock=lock)
    return task


def overview_profile():
    staff = profile()
    if not may_view_all(staff):
        frappe.throw("需要总经理或店长权限", frappe.PermissionError)
    return staff


def require_text(value, limit, label):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        frappe.throw(f"{label}须为 1 至 {limit} 个字符")
    return value.strip()


def configured_photo_count(value, *, required=False):
    minimum = int(required)
    if type(value) is not int or value < minimum:
        frappe.throw(f"照片要求须为大于等于 {minimum} 的整数")
    return minimum_photo_count(value)


def rows(doctype, filters, fields, **kwargs):
    return frappe.get_all(doctype, filters=filters, fields=fields, **kwargs)


def active_staff(people, *, include_global_owner=False):
    people = [entry for entry in people
              if entry.user and not entry.get("app_disabled") and (entry.site or (include_global_owner and entry.access_level == "owner"))]
    accounts = list({entry.user for entry in people})
    if not accounts:
        return []
    enabled = {row.name for row in rows("User", {"name": ["in", accounts], "enabled": 1}, ["name"])}
    return [entry for entry in people if entry.user in enabled]


def require_publisher(staff):
    if not may_publish(staff):
        frappe.throw("该岗位没有发布任务权限，或尚未配置部门", frappe.PermissionError)
    return staff


def schedule_editor():
    staff = profile()
    if not may_configure_schedule(staff):
        frappe.throw("该岗位没有配置 SOP 和排班的权限", frappe.PermissionError)
    return staff


def task_role(task, assignee):
    position, department = assignment(task.position or (assignee.position if assignee else None),
                                      task.department or (assignee.department if assignee else None))
    return {"position": position, "department": department}


def visible_task(task, staff, assignee, standards=None):
    current = sops.task_standard(task, standards)
    return {
        "id": task.name, "title": task.title, "instructions": task.instructions,
        **task_role(task, assignee), "shift": task.shift, "location": task.location or "",
        "site": task.site, "staff_id": task.staff, "assignee": assignee.display_name if assignee else "员工",
        "opens": task.opens, "due": task.due, "status": task.status,
        "review_note": task.review_note or "",
        "submission_note": task.submission_note or "", "reviewer_name": task.reviewer_name or "",
        "reviewed_at": task.reviewed_at, "has_submission": bool(task.submission),
        "accepted_at": task.accepted_at, "can_review": may_review(staff, task, assignee),
        "can_review_late": may_review_late(staff, task),
        "is_assignee": staff.user == task.user,
        "sop_code": task.sop_code or "", "sop_version": (task.sop_version or 1) if task.sop_code else None,
        "task_kind": task.task_kind or "",
        "inspection_note": task.inspection_note or "", "issuer_name": task.issuer_name or "",
        "has_inspection_photos": bool(task.get("inspection_photos") not in (None, "", "[]")),
        "inspection_photos_expired": photo_retention.expired(task, now()) if task.task_kind == "correction" else False,
        "issued_at": task.issued_at,
        **current,
        "photo_count": minimum_photo_count(current.get("photo_count", task.photo_count)),
        **(inspections.projection(task) if task.task_kind == inspections.KIND else {}),
    }


def task_card(task, staff, assignee, standards):
    current = sops.task_standard(task, standards)
    return {
        "id": task.name, "title": current.get("title", task.title), **task_role(task, assignee),
        "assignee": assignee.display_name if assignee else "员工",
        "service_date": str(task.service_date), "opens": task.opens, "due": task.due,
        "status": task.status, "task_kind": task.task_kind or "", "late_state": task.late_state or "",
        "inspection_slot": task.inspection_slot, "is_assignee": staff.user == task.user,
        "photo_count": minimum_photo_count(current.get("photo_count", task.photo_count)),
    }

def template_scope(record):
    return tuple(record[field] for field in TEMPLATE_SCOPE)


def dispatch(service_date, site=None):
    filters = {"service_date": service_date}
    if site:
        filters["site"] = site
    standards = {}
    for shift in rows(SHIFT, filters, ["*"]):
        staff = frappe.db.get_value(STAFF, shift.staff, ["*"], as_dict=True)
        if not staff or shift.site != staff.site or not staff.department or not active_staff([staff]):
            continue
        for template in rows(TEMPLATE, {
            "site": staff.site, "department": staff.department, "position": staff.position,
            "shift": shift.shift, "enabled": 1,
        }, ["*"]):
            if template.target_access_levels and staff.access_level not in json.loads(template.target_access_levels):
                continue
            if template.assignment == "lead" and not shift.is_lead:
                continue
            locations = json.loads(shift.locations or "[]") if template.assignment == "location" else [""]
            opens, due = window(service_date, template.starts_at, template.ends_at)
            for location in locations:
                key = task_key(template.name, service_date, shift.shift, staff.name, location)
                if frappe.db.exists(TASK, key):
                    continue
                data = {
                    "doctype": TASK, "template": template.name, "staff": staff.name,
                    "user": staff.user, "site": staff.site, "department": staff.department,
                    "position": staff.position, "assignee_access_level": staff.access_level,
                    "shift": shift.shift, "service_date": service_date,
                    "title": template.title, "instructions": template.instructions,
                    "location": location, "opens": opens.isoformat(), "due": due.isoformat(),
                    "photo_count": template.photo_count, "status": "todo",
                    "sop_code": template.sop_code or f"template:{template.name}", "sop_version": 1,
                }
                data.update(sops.task_standard(data, standards))
                created = frappe.get_doc(data).insert(set_name=key, ignore_permissions=True, ignore_if_duplicate=True)
                notices.emit(created, staff.user, "new_task")


def dispatch_job():
    at = now()
    today = at.date()
    for offset in (1, 0):
        dispatch(today - timedelta(days=offset))
    inspections.dispatch_day(at)


@frappe.whitelist(methods=["POST"])
def prepare_inspection_day():
    actor = profile()
    if actor.site or actor.access_level == "owner":
        inspections.dispatch_day(now(), actor.site)


def inspection_approval_candidates(actor, fields):
    filters = {"task_kind": inspections.KIND}
    if actor.site:
        filters["site"] = actor.site
    direct = {**filters, "inspection_reviewer": actor.user}
    review_scope = filters if may_view_team_tasks(actor) and actor.access_level != "owner" else direct
    pending = rows(TASK, {**review_scope, "status": "pending"}, fields, order_by="due asc, name asc")
    late = rows(TASK, {**direct, "late_state": "pending"}, fields, limit_page_length=150, order_by="due asc, name asc")
    return pending, late


def task_people(tasks):
    staff_ids = list({task.staff for task in tasks if task.staff})
    return {person.name: person for person in rows(STAFF, {"name": ["in", staff_ids]}, STAFF_FIELDS)} if staff_ids else {}


def visible_inspection_approvals(actor, people, pending, late):
    reviewed = [task for task in pending if may_review(actor, task, people.get(task.staff))][:150]
    late = [task for task in late if may_review_late(actor, task)]
    return list({task.name: task for task in reviewed + late}.values())


def upcoming_tasks(actor, at, limit=32):
    current = at.isoformat()
    candidates = rows(TASK, {
        "user": actor.user, "status": ["in", ["todo", "returned"]],
        "due": ["between", [current, (at + timedelta(minutes=15)).isoformat()]],
    }, ["name", "title", "due"], order_by="due asc, name asc", limit_page_length=limit)
    return [entry for entry in candidates if entry.due > current]


@frappe.whitelist(methods=["GET"])
def daily_work(day="", summary=0, include_reviews=1):
    actor = profile()
    at = now()
    try:
        selected = date.fromisoformat(day) if day else at.date()
        if selected > at.date():
            raise ValueError
    except (TypeError, ValueError):
        frappe.throw("请选择今天或过去的巡查日期")
    scope = {"site": actor.site} if actor.site else {}
    filters = {**scope, "task_kind": inspections.KIND}
    team = may_view_team_tasks(actor)
    if not team:
        filters["user"] = actor.user
    compact = frappe.utils.cint(summary)
    fields = TASK_LIST_FIELDS if compact else ["*"]
    daily = rows(TASK, {**filters, "service_date": selected}, fields, order_by="opens asc, due asc, name asc")
    include_reviews = frappe.utils.cint(include_reviews)
    pending, late = inspection_approval_candidates(actor, fields) if include_reviews else ([], [])
    people = task_people(daily + pending + late)
    standards = {}
    daily = [task for task in daily if may_view(actor, task, people.get(task.staff))]

    def project(task):
        projection = task_card if compact else visible_task
        return {**projection(task, actor, people.get(task.staff), standards),
                "window": inspections.window_status(task, at)}

    return {"day": selected.isoformat(), "server_time": at.isoformat(),
            "tasks": [project(task) for task in daily],
            "review": [project(task) for task in visible_inspection_approvals(actor, people, pending, late)],
            "ending_soon": upcoming_tasks(actor, at) if include_reviews else []}


@frappe.whitelist(methods=["POST"])
def prepare_daily_work(day="", include_reviews=1):
    prepare_inspection_day()
    return daily_work(day, summary=1, include_reviews=include_reviews)


def mobile_pending(actor, at, fields):
    if actor.access_level == "employee" and not may_publish(actor):
        return [], {}
    pending, late = inspection_approval_candidates(actor, fields)
    scope = {"site": actor.site} if actor.site else {}
    regular = rows(TASK, {**scope, "status": "pending", "service_date": ["<=", at.date()]},
                   fields, order_by="due asc, name asc")
    first = (at.date().replace(day=1) - timedelta(days=1)).replace(day=1)
    regular = [task for task in regular if task.task_kind != inspections.KIND and
               (task.task_kind == "correction" or str(task.service_date) >= first.isoformat())]
    people = task_people(pending + late + regular)
    accepted = visible_inspection_approvals(actor, people, pending, late)
    accepted.extend(task for task in regular if may_view(actor, task, people.get(task.staff)) and
                    may_review(actor, task, people.get(task.staff)))
    return accepted, people


@frappe.whitelist(methods=["GET"])
def mobile_review():
    actor = profile()
    at = now()
    queue, people = mobile_pending(actor, at, TASK_LIST_FIELDS)
    standards = {}
    return {"review": [task_card(task, actor, people.get(task.staff), standards) for task in queue],
            "server_time": at.isoformat()}


def mobile_summary(actor, at):
    scope = {"site": actor.site} if actor.site else {}
    patrol = rows(TASK, {**scope, "user": actor.user, "task_kind": inspections.KIND,
                        "service_date": at.date()}, ["status"])
    approval_fields = ["name", "staff", "user", "site", "department", "position", "status", "task_kind",
                       "service_date", "inspection_reviewer", "assignee_access_level"]
    queue, _ = mobile_pending(actor, at, approval_fields)
    return {"day": at.date().isoformat(), "server_time": at.isoformat(), "patrol_total": len(patrol),
            "patrol_submitted": sum(task.status in ("pending", "approved") for task in patrol),
            "pending": len(queue), "unread": frappe.db.count(notices.NOTICE, {"recipient": actor.user, "is_read": 0}),
            "ending_soon": upcoming_tasks(actor, at, limit=4)[:3]}


@frappe.whitelist(methods=["GET"])
def mobile_overview():
    return mobile_summary(profile(), now())


@frappe.whitelist(methods=["POST"])
def prepare_mobile_overview():
    actor = profile()
    at = now()
    inspections.dispatch_day(at, actor.site)
    return mobile_summary(actor, at)


@frappe.whitelist(methods=["POST"])
def explain_late(task_id, reason):
    actor = profile()
    return {"id": inspections.explain(authorized_task(task_id, actor, lock=True), actor, reason)}


@frappe.whitelist(methods=["POST"])
def decide_late(task_id, decision, note=""):
    actor = profile()
    inspections.decide(authorized_task(task_id, actor, lock=True), actor, decision, note)


@frappe.whitelist(methods=["GET"])
def late_history(task_id):
    task = authorized_task(task_id, profile())
    if task.task_kind != inspections.KIND:
        frappe.throw("该任务不是每日巡查")
    return {"entries": inspections.history(task)}


@frappe.whitelist(methods=["GET"])
def bootstrap():
    from frappe.sessions import get_csrf_token
    staff = profile()
    return {"csrf": get_csrf_token(), "name": staff.display_name,
            "staff_id": staff.name,
            "site": staff.site or "全部门店",
            "position": staff.position, "department": staff.department or "",
            "can_publish": may_publish(staff), "access": staff.access_level,
            "can_view_team_tasks": may_view_team_tasks(staff),
            "can_manage_staff": accounts.may_administer(staff), "photo_site": PHOTO_SITE,
            "compact_work_lists": True,
            "realtime_site": getattr(getattr(frappe, "local", None), "site", None),
            "wechat_media": wechat_media.enabled(),
            "inspection_hours": inspections.catalogue().get(staff.position, {}).get("hours", [])}


@frappe.whitelist(allow_guest=True, methods=["POST"])
def portal_login(usr, pwd):
    if not isinstance(usr, str) or not 1 <= len(usr.strip()) <= 256 or not isinstance(pwd, str) or not pwd:
        frappe.throw("登录账号或密码不正确", frappe.AuthenticationError)
    account = resolve_employee_login(rows(STAFF, {}, accounts.LOGIN_FIELDS), usr, initials_only=True)
    if not account:
        frappe.throw("登录账号或密码不正确，请核对姓名拼音的大写首字母", frappe.AuthenticationError)
    frappe.form_dict.pop("tmp_id", None)
    frappe.form_dict.pop("otp", None)
    frappe.form_dict.update(usr=account, pwd=pwd)
    frappe.local.login_manager.login()


@frappe.whitelist(methods=["POST"])
def wechat_media_config(url):
    profile()
    return wechat_media.config(url)


@frappe.whitelist(methods=["GET"])
def staff_management():
    actor = profile()
    result = accounts.management(actor)
    if not result["can_delegate"]:
        return result
    people = active_staff(rows(STAFF, {}, STAFF_FIELDS), include_global_owner=True)
    by_id = {person.name: person for person in people}
    for entry in result["staff"]:
        member = by_id.get(entry["id"])
        if member and entry["can_edit"] and member.position in inspections.catalogue():
            entry["inspection_supervisor"] = member.get("inspection_supervisor") or ""
            entry["inspection_approvers"] = [
                {"id": person.name, "display_name": person.display_name,
                 "position": person.position, "department": person.department}
                for person in inspections.eligible_approvers(member, people)
            ]
    return result


@frappe.whitelist(methods=["POST"])
def set_inspection_supervisor(staff_id, revision, supervisor=""):
    actor = profile(lock=True)
    if accounts.management_level(actor) != 1:
        frappe.throw("需要一级员工管理权限", frappe.PermissionError)
    member = accounts.checked_target(actor, require_text(staff_id, 140, "员工账号"), revision)
    if member.position not in inspections.catalogue():
        frappe.throw("该岗位未配置每日巡查")
    people = active_staff(rows(STAFF, {}, STAFF_FIELDS), include_global_owner=True)
    if supervisor and not any(person.name == supervisor for person in inspections.eligible_approvers(member, people)):
        frappe.throw("请选择该岗位有效的直属审批人")
    member.db_set("inspection_supervisor", supervisor or None)
    reviewer = inspections.approver(member, people)
    for entry in rows(TASK, {
        "staff": member.name, "task_kind": inspections.KIND, "status": ["in", ["todo", "returned"]],
        "service_date": now().date(),
    }, ["name"]):
        task = frappe.get_doc(TASK, entry.name, for_update=True)
        if task.status in ("todo", "returned") and task.get("late_state") not in ("pending", "approved"):
            task.db_set("inspection_reviewer", reviewer)
    inspections.changed(actor.user, member.user, reviewer)


@frappe.whitelist(methods=["POST"])
def save_staff(payload):
    actor = profile(lock=True)
    result = accounts.save(actor, payload, require_text)
    user = frappe.db.get_value(STAFF, result["id"], "user")
    inspections.changed(actor.user, user)
    return result


@frappe.whitelist(methods=["POST"])
def disable_staff(staff_id, revision):
    actor = profile(lock=True)
    staff_id = require_text(staff_id, 140, "员工账号")
    accounts.disable(actor, staff_id, revision)
    inspections.changed(actor.user, frappe.db.get_value(STAFF, staff_id, "user"))


@frappe.whitelist(methods=["GET"])
def task_inbox(limit=100):
    return notices.inbox(profile(), min(max(frappe.utils.cint(limit), 1), 100))


@frappe.whitelist(methods=["POST"])
def read_task_notice(notice_id):
    actor = profile()
    notices.mark_read(actor.user, notice_id)
    inspections.changed(actor.user)


@frappe.whitelist(methods=["GET"])
def notice_task(task_id):
    staff = profile()
    task, assignee = task_with_assignee(task_id, staff)
    detail = visible_task(task, staff, assignee)
    if task.submission:
        submission = frappe.db.get_value(SUBMISSION, task.submission, ["photo_expires_at", "photos_deleted_at"], as_dict=True)
        detail["submission_attempt"] = task.submission
        detail["submission_photos_expired"] = bool(submission and photo_retention.expired(submission, now()))
    if task.task_kind == inspections.KIND:
        detail["late_explanation"] = inspections.current_explanation(task)
    return detail


@frappe.whitelist(methods=["POST"])
def register_notice_device():
    return {"token": notices.register_device(profile().user)}


@frappe.whitelist(methods=["POST"])
def revoke_notice_device(token):
    notices.revoke_device(profile().user, token)


@frappe.whitelist(allow_guest=True, methods=["GET"])
def task_notice_events():
    return {"entries": notices.device_events(frappe.request.headers.get("X-Taoshe-Notice-Token"))}


def sop_site(staff, site=""):
    if staff.site:
        if site and site != staff.site:
            frappe.throw("无权访问其他门店的 SOP", frappe.PermissionError)
        return staff.site
    if site:
        return require_text(site, 100, "门店")
    sites = {person.site for person in rows(STAFF, {}, ["site"]) if person.site}
    if len(sites) != 1:
        frappe.throw("请选择 SOP 所属门店")
    return sites.pop()


def sop_initial(site, code):
    catalog = sops.catalog_source()
    if code in catalog:
        return catalog[code]
    if isinstance(code, str) and code.startswith("template:"):
        template = frappe.get_doc(TEMPLATE, code.removeprefix("template:"))
        if template.site == site and template.sop_code == code:
            return {field: template.get(field) for field in sops.TEMPLATE_CONTENT}
    frappe.throw("该门店没有这个 SOP")


@frappe.whitelist(methods=["GET"])
def sop_catalog(site="", include_custom=0, summary=0):
    actor = profile()
    site = sop_site(actor, site)
    standards = sops.library(site)
    if frappe.utils.cint(include_custom) and may_view_all(actor):
        for template in rows(TEMPLATE, {"site": site, "enabled": 1}, ["title", "sop_code", "position", "department"]):
            if (template.sop_code or "").startswith("template:"):
                version = sops.latest(site, template.sop_code)
                standards.append({"code": template.sop_code, "title": template.title,
                                  "position": template.position, "department": template.department,
                                  "version": version.revision if version else 1})
    for standard in standards:
        position, department = assignment(standard.get("position"), standard.get("department"))
        standard.update(position=position, department=department)
    if frappe.utils.cint(summary):
        fields = ("code", "title", "position", "department", "version")
        standards = [{field: standard[field] for field in fields} for standard in standards]
    return {"rows": standards}


@frappe.whitelist(methods=["GET"])
def sop_history(code, site=""):
    site = sop_site(profile(), site)
    return {"rows": sops.history(site, code, sop_initial(site, code))}


@frappe.whitelist(methods=["POST"])
def publish_sop(payload):
    actor = overview_profile()
    data = json.loads(payload) if isinstance(payload, str) else payload
    site = sop_site(actor, data.get("site") or "")
    code = require_text(data.get("code"), 40, "SOP 编号")
    original = sops.catalog_source().get(code)
    if not original:
        frappe.throw("请选择要发布的岗位 SOP")
    count = configured_photo_count(data.get("photo_count"))
    shots = require_text(data.get("shots"), 1500, "拍照要求") if count else (data.get("shots") or "")
    if not isinstance(shots, str) or len(shots) > 1500:
        frappe.throw("拍照要求须在 1500 字以内")
    content = {
        **original, "steps": require_text(data.get("steps"), 3000, "执行步骤"),
        "shots": shots, "other_evidence": require_text(data.get("other_evidence"), 1500, "验收标准"),
        "photo_count": count,
        "photo_policy": "required" if count else "none",
    }
    note = require_text(data.get("change_note"), 500, "修订说明")
    try:
        result = sops.publish(site, code, original, content, data.get("version"), actor, note)
    except ValueError as error:
        frappe.throw(str(error))
    people = active_staff(rows(STAFF, {"site": site}, STAFF_FIELDS))
    inspections.changed(actor.user, *(person.user for person in people))
    return result


@frappe.whitelist(methods=["POST"])
def create_correction(payload):
    actor = overview_profile()
    data = json.loads(payload) if isinstance(payload, str) else payload
    source = data.get("photo_source", "")
    if source not in ("", photo_retention.MINIPROGRAM):
        frappe.throw("照片来源无效")
    staff_id = require_text(data.get("staff"), 140, "整改负责人")
    target = frappe.db.get_value(STAFF, staff_id, STAFF_FIELDS, as_dict=True)
    if (not target or target.user == actor.user or target.access_level == "owner"
            or (actor.site and actor.site != target.site) or not active_staff([target])):
        frappe.throw("请选择本店其他有效员工担任整改负责人", frappe.PermissionError)
    site = target.site
    code = require_text(data.get("sop_code"), 140, "对应 SOP")
    request_id = require_text(data.get("request_id"), 80, "提交编号")
    key = task_key(actor.user, request_id, "correction", staff_id, "")
    if frappe.db.exists(TASK, key):
        return {"task_id": key}
    selected = sop_initial(site, code)
    current = sops.latest(site, code)
    version = current.revision if current else 1
    if data.get("sop_version") not in (None, version):
        frappe.throw("对应 SOP 已更新，请刷新后选择最新标准")
    active = sops.public(current) if current else selected
    cutoff = require_text(data.get("ends_at"), 5, "整改截止时间")
    try:
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", cutoff):
            raise ValueError
        due = datetime.combine(date.fromisoformat(data.get("date", "")), time.fromisoformat(cutoff), SHANGHAI)
    except (TypeError, ValueError):
        frappe.throw("请填写有效的整改截止时间")
    issued = now()
    if due <= issued:
        frappe.throw("整改截止时间须晚于当前时间")
    count = configured_photo_count(data.get("photo_count"), required=True)
    images, timestamps = validate_photos(
        data.get("inspection_photos"), data.get("inspection_photo_times"),
        data.get("location_enabled"), data.get("upload_location"),
        issued, minimum=1, maximum=MAX_INSPECTION_PHOTOS, ticket=data.get("photo_upload_ticket"),
        upload_scope=(actor.user, "correction", request_id),
    )
    task = frappe.get_doc({
        "doctype": TASK, "task_kind": "correction", "staff": target.name, "user": target.user,
        "site": site, "department": target.department, "position": target.position, "assignee_access_level": target.access_level, "shift": "整改工单",
        "sop_code": code, "sop_version": version, "service_date": issued.date(),
        "title": require_text(data.get("title"), 100, "整改事项"),
        "location": require_text(data.get("location"), 100, "发现位置"),
        "inspection_note": require_text(data.get("inspection_note"), 1500, "检查发现"),
        "instructions": f"整改要求\n{require_text(data.get('instructions'), 1500, '整改要求')}\n\n对应 SOP · {active['title']} V{version}",
        "issuer_name": actor.display_name, "issued_by": actor.user, "issued_at": issued.isoformat(),
        "opens": issued.isoformat(), "due": due.isoformat(), "photo_count": count, "status": "todo",
    }).insert(set_name=key, ignore_permissions=True, ignore_if_duplicate=True)
    if not frappe.db.get_value(TASK, key, "inspection_photos", for_update=True):
        stored = [
            save_file(f"{key}-inspection-{index}.jpg", image, TASK, key, is_private=1).name
            for index, image in enumerate(images, start=1)
        ]
        task.db_set({"inspection_photos": json.dumps(stored), "inspection_photo_times": json.dumps(timestamps),
                     "photo_expires_at": photo_retention.expiration(source, issued, images)})
    notices.emit(task, target.user, "new_task")
    inspections.task_changed(task, actor.user)
    return {"task_id": key}


@frappe.whitelist(methods=["GET"])
def correction_history(task_id):
    task = authorized_task(task_id, profile())
    if task.task_kind != "correction":
        frappe.throw("该任务不是整改工单")
    attempts = rows(SUBMISSION, {"task": task.name}, [
        "name as id", "submitted_at", "submission_note", "decision", "reviewed_at", "reviewed_by", "note",
    ], order_by="creation asc, name asc")
    people = {row.user: row.display_name for row in rows(STAFF, {}, ["user", "display_name"])}
    return {"attempts": [{**attempt, "reviewer_name": people.get(attempt.reviewed_by)} for attempt in attempts]}


@frappe.whitelist(methods=["GET"])
def inspection_evidence(task_id):
    task = authorized_task(task_id, profile())
    if task.task_kind != "correction":
        frappe.throw("该任务不是整改工单")
    task = frappe.get_doc(TASK, task.name, for_update=True)
    if photo_retention.expired(task, now()):
        return {"photos": [], "locations": [], "photos_expired": True}
    return {
        "photos": encoded_evidence(task.get("inspection_photos")),
        "locations": json.loads(task.get("inspection_photo_times") or "[]"),
    }


@frappe.whitelist(methods=["GET"])
def state(list_view="", day="", section=""):
    staff = profile()
    section = section if list_view == "management" and section in ("publish", "correction", "schedule", "performance") else ""
    team_tasks = list_view == "team_tasks"
    if team_tasks and not may_view_team_tasks(staff):
        frappe.throw("无权查看团队任务列表", frappe.PermissionError)
    today = now().date()
    month = today.replace(day=1)
    yesterday = today - timedelta(days=1)
    first = (month - timedelta(days=1)).replace(day=1)
    scope = {"site": staff.site} if staff.site else {}
    filters = {**scope, "service_date": ["between", [first, today]]}
    if team_tasks:
        try:
            filters["service_date"] = date.fromisoformat(day) if day else today
        except (TypeError, ValueError):
            frappe.throw("请选择有效的任务日期")
    if not may_view_all(staff) and not may_publish(staff):
        filters["user"] = staff.user
    selected = list_view in ("tasks", "team_tasks", "review")
    fields = TASK_LIST_FIELDS if selected or list_view == "management" else ["*"]
    if list_view == "tasks":
        filters["user"] = staff.user
    needs_tasks = section not in ("publish", "correction", "schedule")
    team = rows(TASK, filters, fields, order_by="due asc, name asc") if needs_tasks else []
    if needs_tasks and not team_tasks:
        team += rows(TASK, {**filters, "service_date": ["<", first],
                           "task_kind": "correction", "status": ["in", ["todo", "returned", "pending"]]},
                     fields, order_by="due asc, name asc")
    if selected:
        people_by_id = task_people(team)
    else:
        people = rows(STAFF, scope, STAFF_FIELDS)
        people_by_id = {entry.name: entry for entry in people}
    my_tasks, review_tasks = [], []
    totals, previous_totals = {}, {}
    current = now().isoformat()
    standards = {}
    for task in team:
        if selected and task.task_kind == inspections.KIND:
            continue
        assignee = people_by_id.get(task.staff)
        if not may_view(staff, task, assignee):
            continue
        service_date = str(task.service_date)
        mine = (team_tasks or (task.user == staff.user and
                (task.task_kind == "correction" or service_date >= min(month, yesterday).isoformat())))
        review = task.status == "pending" or (
            task.status in ("todo", "returned") and task.due <= current
        )
        review = review and list_view not in ("tasks", "team_tasks", "management") and may_review(staff, task, assignee)
        mine = mine and list_view not in ("review", "management")
        if mine or review:
            projection = task_card if selected else visible_task
            visible = projection(task, staff, assignee, standards)
            if mine:
                my_tasks.append(visible)
            if review:
                review_tasks.append(visible)
        if selected or task.task_kind == "correction":
            continue
        report = totals if service_date >= month.isoformat() else previous_totals
        group = report.setdefault(task.staff, {
            "name": assignee.display_name if assignee else "员工", **task_role(task, assignee),
            "site": task.site, "due": 0, "on_time": 0,
            "late": 0, "missing": 0, "pending": 0,
        })
        if task.status != "excused" and (task.due <= current or task.status == "approved"):
            group["due"] += 1
            if task.status == "approved":
                group["on_time" if timely(task.accepted_at, task.due) else "late"] += 1
            else:
                group["pending" if task.status == "pending" else "missing"] += 1
    if selected:
        return {list_view: review_tasks if list_view == "review" else my_tasks}
    if section == "performance":
        return {"performance": list(totals.values()), "previous_performance": list(previous_totals.values())}
    assignable = [entry for entry in people if may_assign(staff, entry)]
    available = active_staff(people if may_view_all(staff) else assignable)
    publish_staff = [entry for entry in available if may_dispatch_task(staff, entry)]
    staff_fields = ("name", "display_name", "position", "department", "site")
    schedule_staff = [entry for entry in available if may_assign(staff, entry)] if may_configure_schedule(staff) else []
    shift_staff = [entry for entry in available if may_schedule_shift(staff, entry)]
    def staff_cards(entries):
        return [{key: entry[key] for key in staff_fields} for entry in entries]
    if section == "publish":
        cards = staff_cards(publish_staff)
        for card in cards:
            _, card["department"] = assignment(card["position"], card["department"])
        return {"publish_staff": cards}
    if section == "correction":
        return {"staff": staff_cards([entry for entry in available if entry.access_level != "owner"])
                if may_view_all(staff) else []}
    scopes = {template_scope(entry) for entry in schedule_staff} if not section else set()
    templates = [row for row in rows(TEMPLATE, scope, ["*"]) if template_scope(row) in scopes] if scopes else []
    for template in templates:
        current = sops.latest(template.site, template.sop_code) if template.sop_code else None
        template["version"] = current.revision if current else 1
    roster = []
    if shift_staff:
        for shift in rows(SHIFT, {**scope, "service_date": [
            "between", [today, today + timedelta(days=14)],
        ], "staff": ["in", [entry.name for entry in shift_staff]]}, [
            "staff", "site", "service_date", "shift", "is_lead", "locations"],
                order_by="service_date asc, shift asc"):
            assignee = people_by_id[shift.staff]
            roster.append({"name": assignee.display_name, "position": assignee.position, "department": assignee.department,
                           "date": str(shift.service_date),
                           "shift": shift.shift, "site": shift.site, "is_lead": bool(shift.is_lead),
                           "locations": json.loads(shift.locations or "[]")})
    if section == "schedule":
        return {"shift_staff": staff_cards(shift_staff), "roster": roster}
    return {"tasks": my_tasks, "review": review_tasks, "performance": list(totals.values()),
            "previous_performance": list(previous_totals.values()),
            "templates": templates,
            "staff": staff_cards(entry for entry in available if entry.access_level != "owner") if may_view_all(staff) else [],
            "publish_staff": staff_cards(publish_staff),
            "schedule_staff": staff_cards(schedule_staff),
            "shift_staff": staff_cards(shift_staff),
            "server_time": current, "roster": roster}


@frappe.whitelist(methods=["GET"])
def owner_work(site="", employee="", status="", offset=0, kind="", summary=0, page_size=50):
    staff = overview_profile()
    filters = {"site": staff.site} if staff.site else {}
    if site:
        site = require_text(site, 100, "门店")
        if staff.site and site != staff.site:
            frappe.throw("无权查看其他门店", frappe.PermissionError)
        filters["site"] = site
    if employee:
        filters["staff"] = require_text(employee, 140, "员工")
    if status:
        if status not in ("todo", "pending", "returned", "approved", "excused"):
            frappe.throw("任务状态无效")
        filters["status"] = status
    if kind in ("correction", inspections.KIND):
        filters["task_kind"] = kind
    offset = max(0, frappe.utils.cint(offset))
    size = min(50, max(1, frappe.utils.cint(page_size) or 50))
    compact = frappe.utils.cint(summary)
    fields = TASK_LIST_FIELDS if compact else ["*"]
    tasks = rows(TASK, filters, fields, order_by="creation desc, name desc",
                 limit_start=offset, limit_page_length=size + 1)
    people = {entry.name: entry for entry in rows(
        STAFF, {"name": ["in", list({task.staff for task in tasks})]}, STAFF_FIELDS,
    )} if tasks else {}
    standards = {}
    project = task_card if compact else visible_task
    return {"tasks": [project(task, staff, people.get(task.staff), standards) for task in tasks[:size]],
            "next_offset": offset + size if len(tasks) > size else None}


@frappe.whitelist(methods=["POST"])
def create_assessment(payload):
    actor = require_publisher(profile())
    data = json.loads(payload) if isinstance(payload, str) else payload
    request_id = require_text(data.get("request_id"), 80, "提交编号")
    title = require_text(data.get("title"), 100, "任务名称")
    instructions = require_text(data.get("instructions"), 2000, "考核标准")
    photo_count = configured_photo_count(data.get("photo_count"))
    cutoff = require_text(data.get("ends_at"), 5, "截止时间")
    try:
        day = date.fromisoformat(data.get("date", ""))
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", cutoff):
            raise ValueError
        opens, due = window(day, "00:00", cutoff)
    except (TypeError, ValueError):
        frappe.throw("请填写有效日期，截止时间须在 00:00 之后")
    if due <= now():
        frappe.throw("截止时间须晚于当前时间")
    filters = {"site": actor.site} if actor.site else {}
    if data.get("site"):
        site = require_text(data["site"], 100, "门店")
        if actor.site and actor.site != site:
            frappe.throw("只能向本门店发布任务", frappe.PermissionError)
        filters["site"] = site
    scope = data.get("scope")
    target_department = None
    if scope == "person":
        filters["name"] = require_text(data.get("staff"), 140, "员工")
    elif scope == "position":
        position, _ = assignment(require_text(data.get("position"), 60, "岗位"), None)
        filters["position"] = position
        if "department" in data:
            _, department = assignment(None, require_text(data["department"], 60, "部门"))
            if department not in DEPARTMENTS:
                frappe.throw("请选择有效的任务派发部门")
            filters["department"] = department
    elif scope == "department":
        _, target_department = assignment(None, require_text(data.get("department"), 60, "部门"))
        if target_department not in DEPARTMENTS:
            frappe.throw("请选择有效的任务派发部门")
    elif scope != "all":
        frappe.throw("请选择考核范围")
    recipients = active_staff([
        entry for entry in rows(STAFF, filters, STAFF_FIELDS)
        if may_dispatch_task(actor, entry) and (
            target_department is None or assignment(entry.position, entry.department)[1] == target_department
        )
    ])
    if not recipients:
        frappe.throw("此范围没有可接收任务的员工")
    created = 0
    for target in recipients:
        key = task_key(actor.user, request_id, "assessment", target.name, "")
        if frappe.db.exists(TASK, key):
            continue
        assigned_task = frappe.get_doc({
            "doctype": TASK, "staff": target.name, "user": target.user, "site": target.site,
            "department": target.department, "position": target.position, "assignee_access_level": target.access_level, "shift": "专项考核",
            "service_date": day, "title": title, "instructions": instructions,
            "opens": opens.isoformat(), "due": due.isoformat(), "photo_count": photo_count,
            "status": "todo",
        }).insert(set_name=key, ignore_permissions=True, ignore_if_duplicate=True)
        notices.emit(assigned_task, target.user, "new_task")
        inspections.task_changed(assigned_task, actor.user)
        created += 1
    return {"assigned": len(recipients), "created": created}


def submission_task(task_id, *, lock=False):
    staff = profile()
    task = authorized_task(task_id, staff, lock=lock)
    if task.user != staff.user or task.status not in ("todo", "returned"):
        frappe.throw("当前任务不能提交")
    if now().isoformat() < task.opens:
        frappe.throw("任务尚未开始")
    return task, staff


@frappe.whitelist(methods=["GET"])
def photo_location_clock():
    profile()
    return {"server_time_ms": int(now().timestamp() * 1000)}


@frappe.whitelist(methods=["POST"])
def authorize_photo_upload(photo_count, upload_location, task_id="", correction_request_id="", verify_only=False):
    if type(photo_count) is not int or photo_count < 1:
        frappe.throw("请至少上传 1 张照片")
    if bool(task_id) == bool(correction_request_id):
        frappe.throw("缺少对应的任务或整改工单")
    at = now()
    if task_id:
        reference = require_text(task_id, 140, "任务编号")
        task, actor = submission_task(reference)
        if task.task_kind == inspections.KIND and inspections.window_status(task, at) != "open":
            frappe.throw("巡查提交时段已结束，请填写逾期原因")
        kind = "task"
    else:
        if photo_count > MAX_INSPECTION_PHOTOS:
            frappe.throw(f"新建整改工单最多上传 {MAX_INSPECTION_PHOTOS} 张问题照片")
        actor = overview_profile()
        reference = require_text(correction_request_id, 80, "工单提交编号")
        kind = "correction"
    try:
        if verify_only is True:
            verify_position(upload_location, at)
            return {"verified": True}
        ticket = authorize_upload(frappe.cache, actor.user, kind, reference, photo_count, upload_location, at)
    except ValueError as error:
        frappe.throw(str(error))
    return {"ticket": ticket, "expires_in": UPLOAD_TICKET_SECONDS}


def photo_batch(photos, locations, *, minimum, maximum=None):
    photos = json.loads(photos) if isinstance(photos, str) else photos
    if not isinstance(photos, list):
        raise ValueError("照片格式无效")
    if len(photos) < minimum:
        raise ValueError(f"请至少上传 {minimum} 张照片")
    if maximum is not None and len(photos) > maximum:
        raise ValueError(f"最多上传 {maximum} 张照片")
    entries = json.loads(locations) if isinstance(locations, str) else locations
    return photos, photo_locations(entries, len(photos))


def decode_photo(photo):
    try:
        if not isinstance(photo, str) or len(photo) > (IMAGE_LIMIT + 2) // 3 * 4:
            raise ValueError
        image = base64.b64decode(photo, validate=True)
        if (len(image) > IMAGE_LIMIT or not image.startswith(b"\xff\xd8\xff")
                or not image.endswith(b"\xff\xd9")):
            raise ValueError
        return image
    except (TypeError, ValueError, binascii.Error) as error:
        raise ValueError("照片须为每张不超过 2 MB 的 JPEG") from error


def validate_photos(photos, locations, location_enabled, upload_location, received_at, *,
                    minimum, maximum=None, ticket=None, upload_scope=None):
    try:
        photos, location_data = photo_batch(photos, locations, minimum=minimum, maximum=maximum)
        if photos and location_enabled is not True:
            raise ValueError("手机定位已关闭，请开启后再提交照片")
        if photos and ticket is not None:
            verify_upload_ticket(frappe.cache, ticket, *upload_scope, len(photos))
        elif photos:
            position = json.loads(upload_location) if isinstance(upload_location, str) else upload_location
            verify_position(position, received_at)
        return [decode_photo(photo) for photo in photos], location_data
    except ValueError as error:
        frappe.throw(str(error))


def staged_photo_key(ticket, index):
    return f"taoshe-task-photo:{ticket}:{index}"


@frappe.whitelist(methods=["POST"])
def upload_task_photo_batch(task_id, ticket, photo_count, start, photos, locations):
    task, actor = submission_task(task_id, lock=True)
    if task.task_kind == inspections.KIND and inspections.window_status(task, now()) != "open":
        frappe.throw("巡查提交时段已结束，请填写逾期原因")
    try:
        if type(photo_count) is not int or photo_count < 1 or type(start) is not int or not 0 <= start < photo_count:
            raise ValueError("照片批次无效")
        verify_upload_ticket(frappe.cache, ticket, actor.user, "task", task.name, photo_count)
        photos, location_data = photo_batch(photos, locations, minimum=1, maximum=photo_count - start)
        images = [decode_photo(photo) for photo in photos]
        for index, entry in enumerate(zip(images, location_data), start=start):
            frappe.cache.set_value(staged_photo_key(ticket, index), entry, expires_in_sec=STAGED_PHOTO_SECONDS)
        verify_upload_ticket(frappe.cache, ticket, actor.user, "task", task.name, photo_count, renew=True)
    except ValueError as error:
        frappe.throw(str(error))


def staged_task_photos(task, actor, ticket, count, location_enabled):
    try:
        if type(count) is not int or count < 1:
            raise ValueError("请至少上传 1 张照片")
        if location_enabled is not True:
            raise ValueError("手机定位已关闭，请开启后再提交照片")
        verify_upload_ticket(frappe.cache, ticket, actor.user, "task", task.name, count)
        entries = []
        for index in range(count):
            entry = frappe.cache.get_value(staged_photo_key(ticket, index))
            if entry is None:
                raise ValueError("部分照片尚未上传，请重新提交")
            entries.append(entry)
        images, timestamps = zip(*entries)
        return images, timestamps
    except ValueError as error:
        frappe.throw(str(error))


@frappe.whitelist(methods=["POST"])
def submit(task_id, photos, submission_note="", locations=None, sop_version=None,
           location_enabled=False, upload_location=None, inspection_results=None,
           photo_upload_ticket=None, staged_photo_count=None, photo_source=""):
    task, staff = submission_task(task_id, lock=True)
    if photo_source not in ("", photo_retention.MINIPROGRAM):
        frappe.throw("照片来源无效")
    updated = sops.task_standard(task, lock=True)
    version = updated.get("sop_version") or task.sop_version or 1
    if task.sop_code and frappe.utils.cint(sop_version or 1) != version:
        frappe.throw("SOP 执行标准已更新，请刷新任务后按新版本重新提交")
    photo_count = minimum_photo_count(updated.get("photo_count", task.photo_count))
    received_at = now()
    daily = task.task_kind == inspections.KIND
    if daily and inspections.window_status(task, received_at) != "open":
        frappe.throw("巡查提交时段已结束，请填写逾期原因")
    if daily:
        inspections.confirm_reviewer(task, staff)
        inspection_results = inspections.results(task, inspection_results, received_at, require_text)
    submitted_at = received_at.isoformat()
    if staged_photo_count is None:
        images, location_data = validate_photos(
            photos, locations, location_enabled, upload_location, received_at, minimum=photo_count,
            ticket=photo_upload_ticket, upload_scope=(staff.user, "task", task.name),
        )
    else:
        if photos or locations:
            frappe.throw("照片批次不能与直接上传的照片一同提交")
        images, location_data = staged_task_photos(task, staff, photo_upload_ticket, staged_photo_count, location_enabled)
    if submission_note or photo_count == 0 or task.task_kind == "correction" or daily:
        submission_note = require_text(submission_note, 500, "完成说明")
    attempt = frappe.get_doc({
        "doctype": SUBMISSION, "task": task.name, "submitted_by": staff.user,
        "submitted_at": submitted_at, "decision": "pending", "submission_note": submission_note,
        "photo_locations": json.dumps(location_data),
        "photo_expires_at": photo_retention.expiration(photo_source, received_at, images),
        **({"inspection_results": inspection_results} if daily else {}),
        "sop_version": version if task.sop_code else 0,
    }).insert(ignore_permissions=True)
    stored = [
        save_file(f"{attempt.name}-{index}.jpg", photo, SUBMISSION, attempt.name, is_private=1).name
        for index, photo in enumerate(images, start=1)
    ]
    attempt.db_set("photos", json.dumps(stored))
    task.db_set({**updated, **({"inspection_results": inspection_results} if daily else {}),
                 "submission": attempt.name, "status": "pending", "review_note": "",
                 "submission_note": submission_note, "reviewer_name": "", "reviewed_at": None})
    inspections.task_changed(task, staff.user)
    candidates = rows(STAFF, {}, STAFF_FIELDS)
    reviewers = active_staff(
        [candidate for candidate in candidates if may_review(candidate, task, staff)],
        include_global_owner=True,
    )
    for reviewer in reviewers:
        notices.emit(task, reviewer.user, "review", generation=attempt.name)


@frappe.whitelist(methods=["POST"])
def review(task_id, decision, note=""):
    staff = profile()
    task = authorized_task(task_id, staff, reviewer=True, lock=True)
    if task.status != "pending" or not task.submission or decision not in ("approved", "returned"):
        frappe.throw("当前任务不能审核")
    note = (note or "").strip()
    if decision == "returned" or note:
        note = require_text(note, 500, "审核意见")
    attempt = frappe.get_doc(SUBMISSION, task.submission)
    reviewed_at = now().isoformat()
    attempt.db_set({"decision": decision, "reviewed_by": staff.user,
                    "reviewed_at": reviewed_at, "note": note})
    task.db_set({"status": decision, "review_note": note,
                 "reviewer_name": staff.display_name, "reviewed_at": reviewed_at,
                 "accepted_at": attempt.submitted_at if decision == "approved" else None})
    inspections.task_changed(task, task.user, staff.user)
    if decision == "returned":
        notices.emit(task, task.user, "returned", generation=attempt.name, reason=note)


@frappe.whitelist(methods=["POST"])
def excuse(task_id, note):
    staff = overview_profile()
    task = authorized_task(task_id, staff, reviewer=True, lock=True)
    if task.task_kind == "correction":
        frappe.throw("整改工单须提交凭证后复核")
    if task.task_kind == inspections.KIND:
        frappe.throw("每日巡查逾期后须走逾期说明审批")
    if task.status not in ("todo", "returned"):
        frappe.throw("仅待执行或退回任务可以批准免做")
    note = require_text(note, 500, "免做原因")
    reviewed_at = now().isoformat()
    task.db_set({"status": "excused", "review_note": note, "excused_by": staff.user,
                 "excused_at": reviewed_at, "reviewer_name": staff.display_name, "reviewed_at": reviewed_at})
    inspections.task_changed(task, staff.user)


def encoded_evidence(stored, selection=slice(None)):
    return [
        base64.b64encode(frappe.get_doc("File", file_id).get_content()).decode("ascii")
        for file_id in json.loads(stored or "[]")[selection]
    ]


@frappe.whitelist(methods=["GET"])
def evidence(task_id, with_locations=0, attempt_id=None, offset=None):
    task = authorized_task(task_id, profile())
    paged = offset is not None
    if not task.submission:
        if paged:
            return {"photos": [], "locations": [], "next_offset": None}
        return {"photos": [], "locations": []} if frappe.utils.cint(with_locations) else []
    attempt = frappe.get_doc(SUBMISSION, attempt_id or task.submission, for_update=True)
    if attempt.task != task.name:
        frappe.throw("该凭证不属于当前任务", frappe.PermissionError)
    if paged:
        try:
            start = int(offset)
            if start < 0:
                raise ValueError
        except (ValueError, TypeError):
            frappe.throw("照片页码无效")
        if photo_retention.expired(attempt, now()):
            return {"photos": [], "locations": [], "attempt_id": attempt.name,
                    "next_offset": None, "photos_expired": True}
        end = start + 4
        files = json.loads(attempt.photos or "[]")
        timestamps = json.loads(attempt.photo_locations or "[]")
        selection = slice(start, end)
        return {"photos": encoded_evidence(attempt.photos, selection),
                "locations": timestamps[selection], "attempt_id": attempt.name,
                "next_offset": end if end < len(files) else None}
    if photo_retention.expired(attempt, now()):
        return {"photos": [], "locations": [], "photos_expired": True} if frappe.utils.cint(with_locations) else []
    photos = encoded_evidence(attempt.photos)
    if not frappe.utils.cint(with_locations):
        return photos
    timestamps = [{"captured_at": entry["captured_at"]}
                  for entry in json.loads(attempt.photo_locations or "[]")]
    return {"photos": photos, "locations": timestamps}


@frappe.whitelist(methods=["POST"])
def save_template(payload):
    staff = schedule_editor()
    data = json.loads(payload) if isinstance(payload, str) else payload
    site = staff.site or require_text(data.get("site"), 100, "门店")
    position, department = assignment(require_text(data.get("position"), 60, "岗位"),
                                      require_text(data.get("department") or staff.department, 100, "部门"))
    if department not in DEPARTMENTS:
        frappe.throw("请选择前厅部、客房部、餐饮部或综合部")
    scope = {"site": site, "department": department, "position": position}
    levels = sorted({person.access_level for person in rows(STAFF, scope, STAFF_FIELDS)
                     if may_assign(staff, person)})
    if not levels:
        frappe.throw("只能为可派发对象配置任务", frappe.PermissionError)
    if data.get("name"):
        template = frappe.get_doc(TEMPLATE, data["name"], for_update=True)
        if template.site != site:
            frappe.throw("岗位 SOP 的所属门店不可变更")
        original = {field: template.get(field) for field in TEMPLATE_SCOPE}
        old_people = rows(STAFF, original, STAFF_FIELDS)
        old_levels = json.loads(template.target_access_levels or "null")
        recipients = [person for person in old_people if old_levels is None or person.access_level in old_levels]
        if not recipients or not all(may_assign(staff, person) for person in recipients):
            frappe.throw("无权修改该岗位的 SOP", frappe.PermissionError)
    else:
        template = frappe.new_doc(TEMPLATE)
    old_content = {field: template.get(field) for field in sops.TEMPLATE_CONTENT}
    starts_at = require_text(data.get("starts_at"), 5, "开始时间")
    ends_at = require_text(data.get("ends_at"), 5, "截止时间")
    try:
        if len(starts_at) != 5 or len(ends_at) != 5:
            raise ValueError
        window(now().date(), starts_at, ends_at)
    except ValueError:
        frappe.throw("请填写不同的开始与截止时间，使用 HH:mm")
    if data.get("assignment") not in ("person", "lead", "location"):
        frappe.throw("请选择任务分配方式")
    photo_count = configured_photo_count(data.get("photo_count"))
    template.update({
        **scope, "title": require_text(data.get("title"), 100, "任务名称"),
        "target_access_levels": json.dumps(levels),
        "shift": require_text(data.get("shift"), 60, "班次"),
        "instructions": require_text(data.get("instructions"), 2000, "执行标准"),
        "starts_at": starts_at, "ends_at": ends_at, "photo_count": photo_count,
        "assignment": data["assignment"], "enabled": bool(data.get("enabled", True)),
    })
    code = template.get("sop_code") or (f"template:{template.name}" if data.get("name") else "")
    if code in sops.catalog_source():
        for field in ("title", "instructions", "photo_count"):
            template.set(field, old_content[field])
    elif code:
        content = {field: template.get(field) for field in sops.TEMPLATE_CONTENT}
        if old_content != content:
            try:
                sops.publish(site, code, old_content, content, data.get("version", 1), staff, "更新岗位 SOP")
            except ValueError as error:
                frappe.throw(str(error))
    template.save(ignore_permissions=True)
    if not template.get("sop_code"):
        template.db_set("sop_code", code or f"template:{template.name}", update_modified=False)


@frappe.whitelist(methods=["POST"])
def save_shift(payload):
    staff = schedule_editor()
    data = json.loads(payload) if isinstance(payload, str) else payload
    target = frappe.db.get_value(STAFF, data.get("staff"), STAFF_FIELDS, as_dict=True)
    if not may_schedule_shift(staff, target) or not active_staff([target]):
        frappe.throw("只能给可派发对象安排任务班次", frappe.PermissionError)
    site = target.site
    try:
        service_date = date.fromisoformat(data.get("date", ""))
    except (TypeError, ValueError):
        frappe.throw("日期格式须为 yyyy-MM-dd")
    if service_date < now().date():
        frappe.throw("请填写今天或未来的排班日期")
    shift = require_text(data.get("shift"), 60, "班次")
    locations = list(dict.fromkeys(require_text(item, 50, "房号或巡查点")
                                   for item in data.get("locations", [])))
    key = task_key("shift", service_date, shift, data["staff"], "")
    if frappe.db.exists(SHIFT, key):
        frappe.throw("该员工已有这个班次的排班")
    frappe.get_doc({"doctype": SHIFT, "staff": data["staff"], "site": site,
                    "service_date": service_date, "shift": shift, "is_lead": bool(data.get("is_lead")),
                    "locations": json.dumps(locations, ensure_ascii=False)}).insert(
                        set_name=key, ignore_permissions=True)
    if service_date == now().date():
        dispatch(service_date, site)
    inspections.changed(staff.user, target.user)
