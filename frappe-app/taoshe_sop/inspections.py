"""Daily hotel inspections and deadline exceptions."""
import json
from datetime import datetime
from functools import lru_cache
from pathlib import Path

import frappe

from . import task_notices as notices
from .domain import may_review_late, may_view, now, task_key, window

KIND = "daily_inspection"
LATE = "Taoshe Late Explanation"
EXPLANATION_FIELDS = ["reason", "submitted_at", "decision", "decision_note", "decided_at"]


@lru_cache(maxsize=1)
def catalogue():
    return json.loads(Path(__file__).with_name("daily_inspections.v1.json").read_text(encoding="utf-8"))


def eligible_approvers(member, candidates):
    if member.position == "店长":
        eligible = [person for person in candidates if person.access_level == "owner"
                    and (not person.site or person.site == member.site)]
    else:
        eligible = [person for person in candidates if person.position == "店长"
                    and person.access_level == "manager" and person.site == member.site]
    return [person for person in eligible if person.user != member.user]


def approver(member, candidates):
    eligible = eligible_approvers(member, candidates)
    selected = member.get("inspection_supervisor")
    if selected:
        return next((person.user for person in eligible if person.name == selected), None)
    return eligible[0].user if len(eligible) == 1 else None


def dispatch_day(at, site=None):
    from . import api

    people = api.active_staff(
        api.rows(api.STAFF, {}, api.STAFF_FIELDS), include_global_owner=True,
    )
    day = at.date()
    filters = {"task_kind": KIND, "service_date": day}
    if site:
        filters["site"] = site
    existing_tasks = {task.name: task for task in api.rows(
        api.TASK, filters, ["name", "title", "status", "inspection_reviewer"],
    )}
    for member in people:
        schedule = catalogue().get(member.position)
        if schedule is None or not member.site or (site and member.site != site):
            continue
        reviewer = approver(member, people)
        for slot in schedule["slots"]:
            key = task_key("daily-inspection", day, slot["code"], member.name, "")
            opens, due = window(day, slot["start"], slot["end"])
            existing = existing_tasks.get(key)
            if existing:
                if reviewer and not existing.inspection_reviewer:
                    # Allow an initially unassigned task to pick up a configured approver.
                    if not frappe.db.get_value(api.TASK, key, "inspection_reviewer", for_update=True):
                        frappe.db.set_value(api.TASK, key, "inspection_reviewer", reviewer)
                task = existing
            else:
                task = frappe.get_doc({
                    "doctype": api.TASK, "task_kind": KIND, "inspection_slot": slot["code"],
                    "staff": member.name, "user": member.user, "site": member.site,
                    "department": member.department, "position": member.position,
                    "assignee_access_level": member.access_level, "shift": "每日巡查",
                    "service_date": day, "title": slot["title"], "instructions": slot["standard"],
                    "opens": opens.isoformat(), "due": due.isoformat(), "photo_count": 1,
                    "status": "todo", "inspection_reviewer": reviewer,
                    "inspection_checklist": json.dumps({
                        "checks": slot["checks"], "records": schedule["records"],
                        "source": schedule["source"], "hours": schedule["hours"],
                    }, ensure_ascii=False),
                }).insert(set_name=key, ignore_permissions=True, ignore_if_duplicate=True)
            if opens <= at < due and task.status == "todo":
                notices.emit(task, member.user, "new_task")


def window_status(task, at):
    end = datetime.fromisoformat(task.due)
    if at >= end:
        return "expired"
    if at < datetime.fromisoformat(task.opens):
        return "upcoming"
    return "open"


def projection(task):
    data = json.loads(task.get("inspection_checklist") or "{}")
    return {
        "service_date": str(task.service_date), "inspection_slot": task.inspection_slot,
        "inspection_checks": data.get("checks", []), "inspection_records": data.get("records", []),
        "inspection_hours": data.get("hours", []), "inspection_source": data.get("source", ""),
        "inspection_results": json.loads(task.get("inspection_results") or "[]"),
        "has_direct_reviewer": bool(task.get("inspection_reviewer")),
        "late_state": task.get("late_state") or "",
    }


def results(task, values, received_at, require_text):
    checks = projection(task)["inspection_checks"]
    if not isinstance(values, list) or len(values) != len(checks) or not checks:
        frappe.throw("请逐项填写巡查结果")
    output = []
    for check, value in zip(checks, values):
        if not isinstance(value, dict) or value.get("outcome") not in ("pass", "issue", "na"):
            frappe.throw(f"请填写「{check['label']}」的结果")
        outcome = value["outcome"]
        note = value.get("note") or ""
        if outcome != "pass" or note:
            note = require_text(note, 500, "巡查记录或不适用原因")
        entry = {"point": check["label"], "outcome": outcome, "note": note}
        if outcome == "issue":
            entry["responsible"] = require_text(value.get("responsible"), 100, "异常处理负责人")
            raw_due = require_text(value.get("due"), 40, "异常处理期限")
            try:
                issue_due = datetime.fromisoformat(raw_due)
                if issue_due.tzinfo is None or issue_due <= received_at:
                    raise ValueError
            except ValueError:
                frappe.throw("异常处理期限须晚于当前时间")
            entry["due"] = issue_due.isoformat()
        output.append(entry)
    return json.dumps(output, ensure_ascii=False)


def confirm_reviewer(task, actor):
    from . import api

    reviewer = task.get("inspection_reviewer")
    person = frappe.db.get_value(api.STAFF, {"user": reviewer}, api.STAFF_FIELDS, as_dict=True) if reviewer else None
    if (not person or not api.active_staff([person], include_global_owner=True)
            or not eligible_approvers(actor, [person])):
        frappe.throw("该岗位尚未配置有效的直属审批人，请联系员工管理员")
    return reviewer


def changed(*users):
    publish = getattr(frappe, "publish_realtime", None)
    if publish:
        for user in set(users) - {None, ""}:
            publish("taoshe_portal_changed", {}, user=user, after_commit=True)


def task_changed(task, *users):
    from . import api

    assignee = frappe.db.get_value(api.STAFF, task.staff, api.STAFF_FIELDS, as_dict=True) if task.staff else None
    viewers = api.active_staff(
        [person for person in api.rows(api.STAFF, {}, api.STAFF_FIELDS) if may_view(person, task, assignee)],
        include_global_owner=True,
    )
    changed(*users, *(person.user for person in viewers))


def explain(task, actor, reason):
    from . import api

    at = now()
    if (task.task_kind != KIND or task.user != actor.user or
            task.status not in ("todo", "returned") or window_status(task, at) != "expired"):
        frappe.throw("只有逾期未完成的本人巡查任务可以提交原因")
    if task.get("late_state") in ("pending", "approved"):
        frappe.throw("已有待审批或已批准的逾期说明")
    reviewer = task.get("inspection_reviewer")
    if not reviewer:
        reviewer = approver(actor, api.active_staff(
            api.rows(api.STAFF, {}, api.STAFF_FIELDS), include_global_owner=True,
        ))
    if not task.get("inspection_reviewer") and reviewer:
        task.db_set("inspection_reviewer", reviewer)
    confirm_reviewer(task, actor)
    entry = frappe.get_doc({
        "doctype": LATE, "task": task.name, "author": actor.user, "reviewer": reviewer,
        "reason": api.require_text(reason, 500, "逾期原因"),
        "submitted_at": at.isoformat(), "decision": "pending",
    }).insert(ignore_permissions=True)
    task.db_set({"late_explanation": entry.name, "late_state": "pending", "inspection_reviewer": reviewer})
    notices.emit(task, reviewer, "late_review", generation=entry.name)
    task_changed(task, actor.user, reviewer)
    return entry.name


def decide(task, actor, decision, note):
    from . import api

    if not may_review_late(actor, task):
        frappe.throw("仅直属上级可以审批逾期原因", frappe.PermissionError)
    if decision not in ("approved", "rejected") or task.get("late_state") != "pending":
        frappe.throw("当前没有待审批的逾期说明")
    entry = frappe.get_doc(LATE, task.late_explanation)
    if entry.reviewer != actor.user or entry.decision != "pending" or entry.task != task.name:
        frappe.throw("无权审批该说明", frappe.PermissionError)
    note = api.require_text(note, 500, "审批意见") if note or decision == "rejected" else ""
    entry.db_set({"decision": decision, "decision_note": note, "decided_at": now().isoformat()})
    task.db_set("late_state", decision)
    notices.emit(task, task.user, "late_decided", generation=entry.name, reason=note)
    task_changed(task, task.user, actor.user)


def current_explanation(task):
    if not task.get("late_explanation"):
        return None
    entry = frappe.db.get_value(LATE, {"name": task.late_explanation, "task": task.name},
                                EXPLANATION_FIELDS, as_dict=True)
    return entry or None


def history(task):
    from . import api

    return api.rows(LATE, {"task": task.name}, [
        "name as id", *EXPLANATION_FIELDS,
    ], order_by="creation desc, name desc")
