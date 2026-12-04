import json
import re
from importlib.resources import files

from .domain import DEPARTMENTS, assignment, task_key, window

TEMPLATE = "Taoshe SOP Template"
CLOCK = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]\Z")


def _text(value, label, limit=60):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise ValueError(f"{label}须为1至{limit}个字符")
    return value.strip()


def _prepare(site, assignments):
    site = _text(site, "门店", 100)
    if not isinstance(assignments, list) or not assignments:
        raise ValueError("请提供至少一条岗位、班次和时间配置")
    catalog = json.loads(files(__package__).joinpath("catalog.v1.json").read_text(encoding="utf-8"))
    templates = {row["code"]: row for row in catalog["templates"]}
    planned = {}
    for entry in assignments:
        if not isinstance(entry, dict):
            raise ValueError("每条配置须包含任务编号、班次和起止时间")
        code = _text(entry.get("code"), "任务编号")
        task = templates.get(code)
        if not task or not task["app_ready_after_shift_confirmation"]:
            raise ValueError(f"{code} 暂不能导入固定班次模板，请核对主清单中的 App 配置说明")
        shift = _text(entry.get("shift"), "班次")
        position = _text(entry.get("position", task["position"]), "App 岗位名")
        department = _text(entry["department"], "App 部门名") if "department" in entry else None
        position, department = assignment(position, department)
        if department is not None and department not in DEPARTMENTS:
            raise ValueError("请选择前厅部、客房部、餐饮部或综合部")
        starts_at = _text(entry.get("starts_at"), "开始时间", 5)
        ends_at = _text(entry.get("ends_at"), "截止时间", 5)
        if not CLOCK.fullmatch(starts_at) or not CLOCK.fullmatch(ends_at):
            raise ValueError(f"{code} 的起止时间须为 HH:mm")
        window("2026-01-01", starts_at, ends_at)
        key = (code, site, department, shift, position)
        if key in planned:
            raise ValueError(f"{code} 在 {position} 的 {shift} 重复配置")
        sources = "；".join(task["source"])
        instructions = "\n".join((
            f"执行时点　{task['timing']}",
            f"操作　{task['steps']}",
            f"拍照　{task['shots']}",
            f"验收　{task['other_evidence']}",
            f"复核　{task['reviewer']}",
            f"依据　{code}｜{sources}",
        ))
        planned[key] = {
            "doctype": TEMPLATE, "site": site, "department": department, "position": position, "shift": shift,
            "title": task["title"], "starts_at": starts_at, "ends_at": ends_at,
            "photo_count": task["photo_count"], "assignment": task["assignment"],
            "instructions": instructions, "enabled": 0, "sop_code": code,
        }
    return planned


def import_templates(site, assignments, apply=False):
    """Bench-only import. Preview by default, create new templates disabled."""
    planned = _prepare(site, assignments)
    if apply is False:
        return {"mode": "preview", "templates": list(planned.values())}
    if apply is not True:
        raise ValueError("apply 须为布尔值")

    import frappe

    for values in planned.values():
        if values["department"] is None:
            departments = set(frappe.get_all("Taoshe Staff", filters={
                "site": values["site"], "position": values["position"],
            }, pluck="department")) & set(DEPARTMENTS)
            if len(departments) != 1:
                raise ValueError(f"请为岗位 {values['position']} 提供 App 部门名")
            values["department"] = departments.pop()

    created, skipped = [], []
    for (code, *_), values in planned.items():
        identity = {field: values[field] for field in ("site", "department", "position", "shift", "title")}
        key = task_key("catalog-v1", values["site"], values["shift"], values["position"],
                       f"{values['department']}:{code}")
        if frappe.db.exists(TEMPLATE, key) or frappe.db.exists(TEMPLATE, identity):
            skipped.append(identity)
            continue
        frappe.get_doc(values).insert(set_name=key, ignore_permissions=True, ignore_if_duplicate=True)
        created.append(identity)
    return {"mode": "drafts", "created": created, "skipped_existing": skipped}
