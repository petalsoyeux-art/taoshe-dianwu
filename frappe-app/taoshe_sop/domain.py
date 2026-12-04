from collections import Counter
from datetime import date, datetime, time, timedelta
from hashlib import sha256
import re
from types import SimpleNamespace
from unicodedata import combining, normalize

from pypinyin import Style, lazy_pinyin
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo("Asia/Shanghai")
ASSIGNABLE_LEVELS = {
    "supervisor": ("employee",),
    "department_manager": ("supervisor", "employee"),
    "manager": ("department_manager",),
    "owner": ("manager",),
}
ACCESS_LEVELS = ("employee", *ASSIGNABLE_LEVELS)
DEPARTMENTS = ("前厅部", "客房部", "餐饮部", "综合部")
OPERATING_DEPARTMENTS = {"前厅部", "客房部", "餐饮部"}
DEPARTMENT_ALIASES = {
    "前厅": "前厅部", "客房": "客房部", "餐饮": "餐饮部",
    "综合": "综合部", "管理": "综合部", "管理支持": "综合部", "经营管理部": "综合部",
    "销售部": "前厅部", "财务部": "综合部", "行政部": "综合部", "人事部": "综合部",
}
SOUS_CHEF_TARGETS = {"明档", "明档员工", "勤杂", "勤杂员工"}
GENERAL_MANAGER_TASK_POSITIONS = {"店长", "前厅经理", "客房经理", "厨师长"}
POSITION_ALIASES = {
    "老板": "总经理",
    "前台": "前厅接待", "前台员工": "前厅接待", "前厅员工": "前厅接待",
    "值班经理": "前厅经理", "客房员工": "客房服务员",
    "保安": "安保", "保安员": "安保", "安保员": "安保",
    "pa": "PA保洁", "pa保洁": "PA保洁", "工程主管": "工程",
}
POSITIONS = {
    "前厅接待": ("前厅部", "employee"),
    "安保": ("前厅部", "employee"),
    "前厅主管": ("前厅部", "supervisor"),
    "前厅经理": ("前厅部", "department_manager"),
    "客房服务员": ("客房部", "employee"),
    "PA保洁": ("客房部", "employee"),
    "工程": ("客房部", "employee"),
    "客房主管": ("客房部", "supervisor"),
    "客房经理": ("客房部", "department_manager"),
}
STAFF_PRESETS = {
    **POSITIONS,
    "厨师长": ("餐饮部", "supervisor"),
    "副厨": ("餐饮部", "employee"),
    "明档": ("餐饮部", "employee"),
    "勤杂": ("餐饮部", "employee"),
    "店长": ("综合部", "manager"),
}
OTHER_POSITION_DEPARTMENTS = {
    "总经理": "综合部", "销售经理": "综合部", "财务": "综合部", "经营管理部": "综合部",
    "明档员工": "餐饮部", "勤杂员工": "餐饮部",
}


def assignment(position, department):
    label = (position or "").strip()
    position = POSITION_ALIASES.get("".join(label.split()).casefold(), label or None)
    if position in STAFF_PRESETS:
        return position, STAFF_PRESETS[position][0]
    return position, OTHER_POSITION_DEPARTMENTS.get(position, DEPARTMENT_ALIASES.get(department, department))


def now():
    return datetime.now(SHANGHAI)


def window(service_date, start, end):
    day = date.fromisoformat(str(service_date))
    opens = datetime.combine(day, time.fromisoformat(start), tzinfo=SHANGHAI)
    due = datetime.combine(day, time.fromisoformat(end), tzinfo=SHANGHAI)
    if opens == due:
        raise ValueError("开始时间和截止时间须不同")
    if due < opens:
        due += timedelta(days=1)
    return opens, due


def task_key(template, service_date, shift, staff, location):
    fields = (template, str(service_date), shift, staff, location)
    return sha256("\x1f".join(fields).encode()).hexdigest()[:32]


def timely(accepted_at, due):
    return bool(accepted_at) and datetime.fromisoformat(accepted_at) <= datetime.fromisoformat(due)


def _is_sous_chef(staff):
    return (getattr(staff, "position", None) or "").strip() == "副厨"


def may_publish(staff):
    if _is_sous_chef(staff):
        return bool(staff.site) and DEPARTMENT_ALIASES.get(staff.department, staff.department) == "餐饮部"
    return staff.access_level in ASSIGNABLE_LEVELS and (
        staff.access_level in ("manager", "owner") or bool(staff.department)
    )


def may_configure_schedule(staff):
    return not _is_sous_chef(staff) and may_publish(staff)


def _eligible_recipient(staff, target):
    return (target is not None and bool(target.user) and staff.user != target.user and may_publish(staff)
            and bool(target.site) and (not staff.site or staff.site == target.site))


def may_assign(staff, target):
    if not _eligible_recipient(staff, target):
        return False
    if _is_sous_chef(staff):
        return (target.access_level == "employee"
                and DEPARTMENT_ALIASES.get(target.department, target.department) == "餐饮部"
                and (target.position or "").strip() in SOUS_CHEF_TARGETS)
    return (target.access_level in ASSIGNABLE_LEVELS[staff.access_level]
            and (staff.access_level in ("manager", "owner") or staff.department == target.department))


def may_dispatch_task(staff, target):
    if staff.access_level not in ("manager", "owner"):
        return may_assign(staff, target)
    if not _eligible_recipient(staff, target) or target.access_level not in ACCESS_LEVELS or target.access_level == "owner":
        return False
    position, _ = assignment(target.position, target.department)
    if staff.access_level == "manager":
        return position != "总经理"
    return position in GENERAL_MANAGER_TASK_POSITIONS


def may_schedule_shift(staff, target):
    if not may_configure_schedule(staff):
        return False
    if staff.access_level == "manager":
        return may_dispatch_task(staff, target)
    return may_assign(staff, target)


def may_view_all(staff):
    return staff.access_level in ("manager", "owner")


def _is_head_chef(staff):
    return staff.access_level == "supervisor" and getattr(staff, "position", None) == "厨师长"


def may_view_team_tasks(staff):
    return may_view_all(staff) or staff.access_level == "department_manager" or _is_head_chef(staff)


def may_review_late(staff, task):
    return (getattr(task, "task_kind", None) == "daily_inspection" and staff.user != task.user
            and staff.user == getattr(task, "inspection_reviewer", None)
            and (not staff.site or staff.site == task.site))


def may_review(staff, task, assignee):
    if staff.user == task.user or (staff.site and staff.site != task.site):
        return False
    kind = getattr(task, "task_kind", None)
    if kind == "correction":
        return may_view_all(staff)
    if may_review_late(staff, task):
        return True
    if assignee is None or task.user != assignee.user or task.site != assignee.site:
        return False
    task_department = getattr(task, "department", None) or assignee.department
    position, department = assignment(getattr(task, "position", None) or getattr(assignee, "position", None),
                                      task_department)
    access = getattr(task, "assignee_access_level", None) or POSITIONS.get(
        position, (None, assignee.access_level),
    )[1]
    if staff.access_level == "manager":
        return department in OPERATING_DEPARTMENTS and access in ("department_manager", "supervisor", "employee")
    if staff.access_level == "department_manager" or _is_head_chef(staff):
        _, own_department = assignment(getattr(staff, "position", None), staff.department)
        return department in DEPARTMENTS and department == own_department and access in ("supervisor", "employee")
    if kind == "daily_inspection":
        return False
    return may_assign(staff, SimpleNamespace(
        user=assignee.user, site=assignee.site, position=position,
        department=task_department, access_level=access,
    ))


def may_view(staff, task, assignee):
    return (staff.access_level == "owner" and not staff.site or task.site == staff.site) and (
        may_view_all(staff) or staff.user == task.user or may_review(staff, task, assignee)
    )


def login_key(value):
    return normalize("NFKC", value).strip().casefold()


SURNAME_INITIALS = {"单于": "CY", "长孙": "ZS", "万俟": "MQ", "尉迟": "YC", "澹台": "TT",
                    "令狐": "LH", "单": "S", "曾": "Z", "区": "O", "仇": "Q", "解": "X", "查": "Z"}
UPPERCASE_ACCOUNT = re.compile(r"[A-Z]+")


def name_initials(name):
    name = normalize("NFKC", name).strip()
    surname = next((part for part in (name[:2], name[:1]) if part in SURNAME_INITIALS and len(name) > len(part)), "")
    words = " ".join(lazy_pinyin(name[len(surname):], style=Style.FIRST_LETTER))
    letters = "".join(char for char in normalize("NFKD", words.upper()) if not combining(char))
    if any(char.isalpha() and not "A" <= char <= "Z" for char in letters):
        return ""
    return SURNAME_INITIALS.get(surname, "") + "".join(word[0] for word in re.findall(r"[A-Z]+", letters))


def _letter_suffix(index):
    suffix = ""
    while index:
        index, offset = divmod(index - 1, 26)
        suffix = chr(ord("A") + offset) + suffix
    return suffix


def employee_login_names(employees):
    bases = {}
    enabled = set()
    for employee in employees:
        if not employee.get("user"):
            continue
        base = employee.get("login_initials") or name_initials(employee.get("display_name") or "")
        if not UPPERCASE_ACCOUNT.fullmatch(base):
            continue
        staff_id = employee["name"]
        bases[staff_id] = base
        if not employee.get("app_disabled"):
            enabled.add(staff_id)
    counts = Counter(bases[staff_id] for staff_id in enabled)
    reserved = set(bases.values())
    next_suffix = Counter()
    logins = {}
    for staff_id in sorted(bases, key=lambda key: (key not in enabled, key)):
        base = bases[staff_id]
        login = base
        if counts[base] > 1 or staff_id not in enabled:
            while login in reserved:
                next_suffix[base] += 1
                login = base + _letter_suffix(next_suffix[base])
            reserved.add(login)
        logins[staff_id] = login
    return logins


def resolve_employee_login(employees, identifier, *, initials_only=False):
    identifier = normalize("NFKC", identifier).strip()
    if initials_only and not UPPERCASE_ACCOUNT.fullmatch(identifier):
        return None
    key = login_key(identifier)
    logins = employee_login_names(employees)
    employees = [employee for employee in employees if employee.get("user") and not employee.get("app_disabled")]
    matches = [employee for employee in employees
               if key == login_key(logins.get(employee["name"], "")) and employee["name"] in logins]
    if matches:
        return matches[0]["user"] if len(matches) == 1 else None
    if initials_only:
        return None
    legacy_names = [employee for employee in employees if login_key(employee.get("display_name") or "") == key]
    if legacy_names:
        return legacy_names[0]["user"] if len(legacy_names) == 1 else None
    for employee in employees:
        account = employee["user"]
        numbered = f"{(employee.get('display_name') or '').strip()}#{employee['name']}"
        if key in (login_key(account), login_key(numbered)):
            return account
    return None


def minimum_photo_count(configured):
    return 1 if configured and configured > 0 else 0


def photo_locations(entries, count):
    if entries is None and count == 0:
        return []
    if not isinstance(entries, list) or len(entries) != count:
        raise ValueError("每张照片都需要对应的拍摄时间")
    locations = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("拍摄时间数据不完整")
        raw_time = entry.get("captured_at")
        try:
            stamp = datetime.fromisoformat(raw_time.replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                raise ValueError
        except (AttributeError, TypeError, ValueError) as error:
            raise ValueError("照片缺少有效拍摄时间") from error
        locations.append({"captured_at": stamp.isoformat()})
    return locations
