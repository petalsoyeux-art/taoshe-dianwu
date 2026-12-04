import frappe

from .domain import ACCESS_LEVELS, POSITIONS, assignment

# The mobile API enforces per-user, department and site scope. Desk access to
# these tables is limited to System Manager.
SCHEMA = {
    "Taoshe Staff": (
        ("user", "Link", "User"), ("employee", "Link", "Employee"),
        ("display_name", "Data"), ("login_initials", "Data"), ("site", "Data"), ("department", "Data"),
        ("position", "Data"), ("access_level", "Select", "\n".join(ACCESS_LEVELS)),
        ("staff_admin", "Check"), ("app_disabled", "Check"),
        ("inspection_supervisor", "Link", "Taoshe Staff"),
    ),
    "Taoshe SOP Template": (
        ("site", "Data"), ("department", "Data"), ("position", "Data"), ("shift", "Data"), ("title", "Data"),
        ("instructions", "Small Text"), ("starts_at", "Data"), ("ends_at", "Data"),
        ("photo_count", "Int"), ("assignment", "Select", "person\nlead\nlocation"),
        ("enabled", "Check"), ("target_access_levels", "Small Text"),
        ("sop_code", "Data"),
    ),
    "Taoshe Shift": (
        ("staff", "Link", "Taoshe Staff"), ("site", "Data"), ("service_date", "Date"),
        ("shift", "Data"), ("is_lead", "Check"), ("locations", "Small Text"),
    ),
    "Taoshe SOP Task": (
        ("template", "Link", "Taoshe SOP Template"), ("staff", "Link", "Taoshe Staff"),
        ("user", "Link", "User"), ("site", "Data"), ("department", "Data"),
        ("position", "Data"), ("assignee_access_level", "Data"), ("shift", "Data"), ("service_date", "Date"),
        ("title", "Data"), ("instructions", "Small Text"), ("location", "Data"),
        ("opens", "Data"), ("due", "Data"), ("photo_count", "Int"),
        ("status", "Select", "todo\npending\nreturned\napproved\nexcused"),
        ("submission", "Link", "Taoshe Submission"), ("accepted_at", "Data"),
        ("submission_note", "Small Text"), ("reviewer_name", "Data"), ("reviewed_at", "Data"),
        ("review_note", "Small Text"), ("excused_by", "Link", "User"), ("excused_at", "Data"),
        ("sop_code", "Data"), ("sop_version", "Int"), ("task_kind", "Data"),
        ("inspection_note", "Small Text"),
        ("inspection_photos", "Small Text"), ("inspection_photo_times", "Small Text"),
        ("photo_expires_at", "Data"), ("photos_deleted_at", "Data"),
        ("inspection_slot", "Data"), ("inspection_checklist", "Long Text"),
        ("inspection_reviewer", "Link", "User"),
        ("inspection_results", "Long Text"),
        ("late_explanation", "Link", "Taoshe Late Explanation"),
        ("late_state", "Data"),
        ("issued_by", "Link", "User"), ("issuer_name", "Data"), ("issued_at", "Data"),
    ),
    "Taoshe Submission": (
        ("task", "Link", "Taoshe SOP Task"), ("submitted_by", "Link", "User"),
        ("submitted_at", "Data"), ("photos", "Long Text"),
        ("photo_expires_at", "Data"), ("photos_deleted_at", "Data"),
        ("submission_note", "Small Text"),
        ("photo_locations", "Long Text"),
        ("decision", "Select", "pending\nreturned\napproved"),
        ("reviewed_by", "Link", "User"), ("reviewed_at", "Data"), ("note", "Small Text"),
        ("sop_version", "Int"),
        ("inspection_results", "Long Text"),
    ),
    "Taoshe Late Explanation": (
        ("task", "Link", "Taoshe SOP Task"),
        ("author", "Link", "User"), ("reviewer", "Link", "User"),
        ("reason", "Small Text"), ("submitted_at", "Data"),
        ("decision", "Select", "pending\napproved\nrejected"),
        ("decision_note", "Small Text"), ("decided_at", "Data"),
    ),
    "Taoshe Task Notice": (
        ("recipient", "Link", "User"), ("task", "Link", "Taoshe SOP Task"),
        ("kind", "Select", "new_task\nreview\nreturned\nlate_review\nlate_decided"), ("task_title", "Data"),
        ("reason", "Small Text"), ("is_read", "Check"),
    ),
    "Taoshe Notice Device": (
        ("recipient", "Link", "User"), ("expires_at", "Data"),
    ),
    "Taoshe SOP Revision": (
        ("site", "Data"), ("sop_code", "Data"), ("revision", "Int"),
        ("content", "Long Text"), ("published_at", "Data"), ("publisher_name", "Data"),
        ("published_by", "Link", "User"), ("change_note", "Small Text"),
    ),
}


def ensure_schema():
    for name, definitions in SCHEMA.items():
        if not frappe.db.exists("DocType", name):
            # Link targets are resolved when the module is fully installed.
            fields = []
            for fieldname, fieldtype, *options in definitions:
                row = {
                    "fieldname": fieldname, "label": fieldname.replace("_", " ").title(),
                    "fieldtype": "Data" if fieldtype == "Link" else fieldtype,
                }
                if options and fieldtype != "Link":
                    row["options"] = options[0]
                if name == "Taoshe Staff" and fieldname == "user":
                    row["unique"] = 1
                fields.append(row)
            frappe.get_doc({
                "doctype": "DocType", "name": name, "module": "Taoshe SOP", "custom": 1,
                "autoname": "hash", "fields": fields, "track_changes": int(name == "Taoshe Staff"),
                "permissions": [{
                    "role": "System Manager", "read": 1, "write": int(name != "Taoshe SOP Revision"),
                    "create": int(name != "Taoshe SOP Revision"), "delete": int(name != "Taoshe SOP Revision"),
                    "report": 1, "export": 1,
                }],
            }).insert(ignore_permissions=True)
    for name, definitions in SCHEMA.items():
        doctype = frappe.get_doc("DocType", name)
        existing = {field.fieldname: field for field in doctype.fields}
        changed = name == "Taoshe Staff" and not doctype.track_changes
        if changed:
            doctype.track_changes = 1
        for fieldname, fieldtype, *options in definitions:
            field = existing.get(fieldname)
            if field is None:
                doctype.append("fields", {
                    "fieldname": fieldname, "label": fieldname.replace("_", " ").title(),
                    "fieldtype": fieldtype, "options": options[0] if options else None,
                })
                changed = True
            elif fieldtype == "Long Text" and field.fieldtype == "Small Text":
                field.fieldtype = fieldtype
                changed = True
            elif options and (field.fieldtype != fieldtype or field.options != options[0]):
                field.update({"fieldtype": fieldtype, "options": options[0]})
                changed = True
        if changed:
            doctype.save(ignore_permissions=True)
    frappe.db.add_index("Taoshe SOP Revision", ["site", "sop_code", "revision"])
    frappe.db.add_index("Taoshe Submission", ["photo_expires_at"])
    frappe.db.add_index("Taoshe SOP Task", ["photo_expires_at"])
    frappe.db.add_index("Taoshe Task Notice", ["recipient", "is_read"])
    _update_assignments()
    _scope_legacy_templates()
    _link_versioned_templates()
    _snapshot_task_access()


def _link_versioned_templates():
    from .sop_versions import catalog_source
    templates = frappe.get_all("Taoshe SOP Template", fields=["name", "sop_code", "instructions"])
    codes = set(catalog_source())
    by_template = {}
    for row in templates:
        code = row.sop_code or next(
            (item for item in codes if f"依据　{item}｜" in (row.instructions or "")), f"template:{row.name}")
        by_template[row.name] = code
        if not row.sop_code:
            frappe.db.set_value("Taoshe SOP Template", row.name, "sop_code", code, update_modified=False)
    for task in frappe.get_all("Taoshe SOP Task", filters={
        "sop_code": ["is", "not set"], "template": ["is", "set"],
    }, fields=["name", "template"]):
        if code := by_template.get(task.template):
            frappe.db.set_value("Taoshe SOP Task", task.name, {"sop_code": code, "sop_version": 1},
                                update_modified=False)


def _update_assignments():
    for doctype in ("Taoshe Staff", "Taoshe SOP Template", "Taoshe SOP Task"):
        fields = ["name", "position", "department"]
        if doctype == "Taoshe Staff":
            fields.append("access_level")
        for row in frappe.get_all(doctype, fields=fields):
            updates = _assignments(row, staff=doctype == "Taoshe Staff")
            changes = {key: value for key, value in updates.items() if value != row.get(key)}
            if changes:
                frappe.db.set_value(doctype, row.name, changes, update_modified=False)


def _assignments(row, *, staff):
    position, department = assignment(row.position, row.department)
    values = {"position": position, "department": department}
    if staff and position in POSITIONS:
        values["access_level"] = POSITIONS[position][1]
    return values


def normalize_staff(doc, method=None):
    doc.update(_assignments(doc, staff=True))


def _scope_legacy_templates():
    departments = {}
    for staff in frappe.get_all("Taoshe Staff", fields=["site", "position", "department"]):
        if staff.department:
            departments.setdefault((staff.site, staff.position), set()).add(staff.department)
    for task in frappe.get_all("Taoshe SOP Template", filters={"department": ["is", "not set"]},
                               fields=["name", "site", "position"]):
        matching = departments.get((task.site, task.position), set())
        if len(matching) == 1:
            frappe.db.set_value("Taoshe SOP Template", task.name, "department", next(iter(matching)),
                                update_modified=False)

def _snapshot_task_access():
    access = {staff.name: staff.access_level for staff in frappe.get_all(
        "Taoshe Staff", fields=["name", "access_level"],
    )}
    for task in frappe.get_all("Taoshe SOP Task", filters={
        "assignee_access_level": ["is", "not set"],
    }, fields=["name", "staff", "position"]):
        level = POSITIONS.get(task.position, (None, access.get(task.staff)))[1]
        if level:
            frappe.db.set_value("Taoshe SOP Task", task.name, "assignee_access_level",
                                level, update_modified=False)
