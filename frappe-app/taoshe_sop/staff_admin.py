import json
import re
from secrets import token_hex

import frappe

from .domain import (ASSIGNABLE_LEVELS, DEPARTMENTS, OTHER_POSITION_DEPARTMENTS, STAFF_PRESETS, UPPERCASE_ACCOUNT, assignment,
                     employee_login_names, login_key, name_initials)


STAFF = "Taoshe Staff"
FIELDS = ["name", "user", "display_name", "login_initials", "site", "department", "position", "access_level",
          "staff_admin", "app_disabled", "modified"]
LOGIN_FIELDS = ["name", "user", "display_name", "login_initials", "app_disabled"]
EDITABLE_LEVELS = ("employee", *(level for level in ASSIGNABLE_LEVELS if level != "owner"))


def management_level(staff):
    if staff.access_level in ("owner", "manager"):
        return 1
    return 2 if staff.site and staff.get("staff_admin") else 0


def may_administer(staff):
    return bool(management_level(staff))


def require_admin(actor):
    if not may_administer(actor):
        frappe.throw("需要员工管理权限", frappe.PermissionError)


def may_manage(actor, target):
    return (bool(target.site) and (not actor.site or actor.site == target.site)
            and target.user not in (actor.user, "Administrator", "Guest")
            and target.access_level != "owner"
            and (actor.access_level == "owner" or target.access_level != "manager")
            and (management_level(actor) == 1 or management_level(target) != 2))


def allowed_sites(actor):
    if actor.site:
        return [actor.site]
    sites = {row.site for row in frappe.get_all(STAFF, fields=["site"]) if row.site}
    return sorted(sites) or ["西站店"]


def management(actor):
    require_admin(actor)
    filters = {"site": actor.site} if actor.site else {}
    staff = frappe.get_all(STAFF, filters=filters, fields=FIELDS,
                           order_by="display_name asc, name asc")
    login_names = employee_login_names(frappe.get_all(STAFF, fields=LOGIN_FIELDS))
    logins = {row.user for row in staff if row.user}
    enabled = {row.name for row in frappe.get_all("User", filters={
        "name": ["in", sorted(logins)], "enabled": 1,
    }, fields=["name"])} if logins else set()
    return {
        "staff": [{
            "id": row.name, "account": row.user, "login_account": login_names.get(row.name, ""),
            "login_initials": row.login_initials or "",
            "display_name": row.display_name,
            "site": row.site, "department": row.department, "position": row.position,
            "access": row.access_level, "staff_admin": management_level(row) == 2,
            "management_level": management_level(row),
            "enabled": row.user in enabled and not row.get("app_disabled"),
            "can_edit": may_manage(actor, row), "revision": str(row.modified),
        } for row in staff],
        "sites": allowed_sites(actor),
        "departments": list(DEPARTMENTS),
        "presets": {
            **{position: {"department": department, "access": access}
               for position, (department, access) in STAFF_PRESETS.items()
               if access != "manager" or actor.access_level == "owner"},
            **{position: {"department": department} for position, department in OTHER_POSITION_DEPARTMENTS.items()
               if position not in ("总经理", "明档员工", "勤杂员工")},
        },
        "can_delegate": management_level(actor) == 1,
        "can_appoint_manager": actor.access_level == "owner",
    }


def checked_target(actor, staff_id, revision):
    target = frappe.get_doc(STAFF, staff_id, for_update=True)
    if not may_manage(actor, target):
        frappe.throw("无权管理该员工账号", frappe.PermissionError)
    if str(target.modified) != revision:
        frappe.throw("账号资料已更新，请刷新后重试")
    return target


def save(actor, payload, require_text):
    require_admin(actor)
    data = json.loads(payload) if isinstance(payload, str) else payload
    if not isinstance(data, dict):
        frappe.throw("员工资料无效")
    display_name = require_text(data.get("display_name"), 80, "员工姓名")
    if "#" in login_key(display_name):
        frappe.throw("员工姓名不能包含 #")
    position, department = assignment(
        require_text(data.get("position"), 60, "岗位"),
        require_text(data.get("department"), 60, "部门"),
    )
    if department not in DEPARTMENTS:
        frappe.throw("请选择前厅部、客房部、餐饮部或综合部")
    access = data.get("access")
    if position in STAFF_PRESETS:
        department, access = STAFF_PRESETS[position]
    if access not in EDITABLE_LEVELS or position == "总经理":
        frappe.throw("请选择有效的任务权限")
    if access == "manager" and actor.access_level != "owner":
        frappe.throw("只有总经理可以设置店长岗位", frappe.PermissionError)
    delegated = access != "manager" and data.get("staff_admin") is True
    if delegated and management_level(actor) != 1:
        frappe.throw("只有一级管理员可以授予二级管理权限", frappe.PermissionError)

    values = {"display_name": display_name, "department": department,
              "position": position, "access_level": access,
              "staff_admin": int(delegated)}
    if "login_initials" in data or not data.get("id"):
        initials = data.get("login_initials", "")
        if not isinstance(initials, str):
            frappe.throw("请输入姓名拼音的大写首字母")
        initials = initials.strip()
        if initials and (len(initials) > 80 or not UPPERCASE_ACCOUNT.fullmatch(initials)):
            frappe.throw("姓名拼音首字母只接受大写英文字母")
        if not initials and not name_initials(display_name):
            frappe.throw("请补填姓名拼音的大写首字母")
        values["login_initials"] = initials or None
    if data.get("id"):
        target = checked_target(actor, require_text(data["id"], 140, "员工账号"), data.get("revision"))
        if target.get("app_disabled") or not frappe.db.get_value("User", target.user, "enabled"):
            frappe.throw("账号已停用")
        target.update(values)
        target.save(ignore_permissions=True)
        return {"id": target.name}

    site = require_text(data.get("site"), 100, "门店")
    if site not in allowed_sites(actor):
        frappe.throw("无权在该门店创建账号", frappe.PermissionError)
    if data.get("account") is None:
        account = f"employee-{token_hex(16)}@accounts.taoshe.invalid"
    else:
        account = require_text(data.get("account"), 140, "登录邮箱").lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", account):
        frappe.throw("请填写有效的登录邮箱")
    if frappe.db.exists("User", account):
        frappe.throw("该登录邮箱已存在，请使用另一个邮箱")
    password = data.get("password")
    if not isinstance(password, str) or not re.fullmatch(r"[0-9]{6,128}", password):
        frappe.throw("初始密码须为 6 至 128 位数字")
    user = frappe.get_doc({
        "doctype": "User", "email": account, "first_name": display_name,
        "enabled": 1, "user_type": "Website User", "send_welcome_email": 0,
        "new_password": password,
    })
    # This insert uses the portal's numeric password rule validated above.
    user.flags.ignore_password_policy = True
    user = user.insert(ignore_permissions=True)
    staff = frappe.get_doc({
        "doctype": STAFF, "user": user.name, "site": site, **values,
    }).insert(ignore_permissions=True)
    return {"id": staff.name}


def disable(actor, staff_id, revision):
    require_admin(actor)
    target = checked_target(actor, staff_id, revision)
    if not target.get("app_disabled"):
        target.app_disabled = 1
        target.staff_admin = 0
        target.save(ignore_permissions=True)
