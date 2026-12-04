from types import SimpleNamespace
from unittest import TestCase

from taoshe_sop.domain import (assignment, employee_login_names, may_assign, may_configure_schedule, may_publish,
                               may_review, may_view, name_initials, photo_locations, resolve_employee_login,
                               task_key, timely, window)


class TaskDomainTest(TestCase):
    def test_employee_login_uses_uppercase_initials_and_reserves_existing_accounts(self):
        self.assertEqual(name_initials(" 琪琪 "), "QQ")
        self.assertEqual(name_initials("单明"), "SM")
        self.assertEqual(name_initials("欧阳兰"), "OYL")
        employees = [
            {"name":"1", "user":"first", "display_name":"张三"},
            {"name":"2", "user":"second", "display_name":"赵四"},
            {"name":"3", "user":"third", "display_name":"张思安"},
            {"name":"4", "user":"fourth", "display_name":"乐明", "login_initials":"LM"},
        ]
        self.assertEqual(employee_login_names(employees), {"1":"ZSB", "2":"ZSC", "3":"ZSA", "4":"LM"})
        for account, user in [("ZSB","first"), ("ZSC","second"), ("ZSA","third"), ("LM","fourth")]:
            self.assertEqual(resolve_employee_login(employees, account, initials_only=True), user)
        for wrong in ("ZS", "zs", "ZHANGSAN", "张三"):
            self.assertIsNone(resolve_employee_login(employees, wrong, initials_only=True))

    def test_overnight_window_uses_china_time(self):
        start, due = window("2026-11-30", "23:30", "06:00")
        self.assertEqual(start.isoformat(), "2026-11-30T23:30:00+08:00")
        self.assertEqual(due.isoformat(), "2026-12-01T06:00:00+08:00")
        with self.assertRaises(ValueError):
            window("2026-11-30", "06:00", "06:00")

    def test_dispatch_key_stable_and_differs_by_room(self):
        a = task_key("template", "2026-11-30", "早班", "staff", "601")
        self.assertEqual(a, task_key("template", "2026-11-30", "早班", "staff", "601"))
        self.assertNotEqual(a, task_key("template", "2026-11-30", "早班", "staff", "603"))

    def test_score_uses_time_of_accepted_upload(self):
        due = "2026-11-30T10:00:00+08:00"
        self.assertTrue(timely(due, due))
        self.assertTrue(timely("2026-11-30T01:59:59+00:00", due))
        self.assertFalse(timely("2026-11-30T10:00:01+08:00", due))
        self.assertFalse(timely(None, due))

    def test_review_adds_the_store_manager_to_the_operating_departments(self):
        staff = {
            "owner": SimpleNamespace(user="owner", site=None, department="管理", access_level="owner"),
            "store": SimpleNamespace(user="store", site="west", department="管理", access_level="manager"),
            "front_manager": SimpleNamespace(user="front_manager", site="west", department="前厅部", access_level="department_manager"),
            "room_manager": SimpleNamespace(user="room_manager", site="west", department="客房部", access_level="department_manager"),
            "front_lead": SimpleNamespace(user="front_lead", site="west", department="前厅部", access_level="supervisor"),
            "room_lead": SimpleNamespace(user="room_lead", site="west", department="客房部", access_level="supervisor"),
            "guard": SimpleNamespace(user="guard", site="west", department="前厅部", access_level="employee"),
            "engineer": SimpleNamespace(user="engineer", site="west", department="客房部", access_level="employee"),
            "east_manager": SimpleNamespace(user="east_manager", site="east", department="客房部", access_level="department_manager"),
        }
        expected = {
            "owner": {"store"}, "store": {"front_manager", "room_manager"},
            "front_manager": {"front_lead", "guard"}, "room_manager": {"room_lead", "engineer"},
            "front_lead": {"guard"}, "room_lead": {"engineer"},
        }
        for key, actor in staff.items():
            for member, assignee in staff.items():
                task = SimpleNamespace(user=assignee.user, site=assignee.site)
                with self.subTest(actor=key, member=member):
                    assignable = member in expected.get(key, set())
                    self.assertEqual(may_assign(actor, assignee), assignable)
                    allowed = assignable or (key == "store" and member in {"front_lead", "room_lead", "guard", "engineer"})
                    self.assertEqual(may_review(actor, task, assignee), allowed)
                    visible = allowed or key == member or key == "owner" or (
                        key == "store" and task.site == actor.site
                    )
                    self.assertEqual(may_view(actor, task, assignee), visible)

    def test_sous_chef_can_publish_and_review_only_station_and_helper_employees(self):
        actor = SimpleNamespace(user="sous", site="west", department="餐饮部",
                                position="副厨", access_level="employee")
        self.assertTrue(may_publish(actor))
        self.assertFalse(may_configure_schedule(actor))
        target_fields = dict(user="recipient", site="west", department="餐饮部",
                             position="明档", access_level="employee")
        for attributes, allowed in (
            ({}, True),
            ({"position": "勤杂"}, True),
            ({"position": "明档员工"}, True),
            ({"position": "勤杂员工", "department": "餐饮"}, True),
            ({"position": "厨房帮工"}, False),
            ({"position": "副厨"}, False),
            ({"position": "厨师长", "access_level": "supervisor"}, False),
            ({"position": "明档", "access_level": "supervisor"}, False),
            ({"site": "east"}, False),
            ({"department": "前厅部"}, False),
            ({"user": "sous"}, False),
        ):
            with self.subTest(attributes=attributes):
                target = SimpleNamespace(**{**target_fields, **attributes})
                task = SimpleNamespace(user=target.user, site=target.site)
                self.assertEqual(may_assign(actor, target), allowed)
                self.assertEqual(may_review(actor, task, target), allowed)
        actor.department = "客房部"
        self.assertFalse(may_publish(actor))
        self.assertFalse(may_assign(actor, SimpleNamespace(**target_fields)))

    def test_role_names_and_departments_are_normalized(self):
        for before, current in (
            (("老板", "管理"), ("总经理", "综合部")),
            (("店长", "前厅部"), ("店长", "综合部")),
            (("厨师长", "综合部"), ("厨师长", "餐饮部")),
            (("副厨", None), ("副厨", "餐饮部")),
            (("明档员工", "综合部"), ("明档员工", "餐饮部")),
            (("勤杂员工", "管理支持"), ("勤杂员工", "餐饮部")),
            (("销售经理", "销售部"), ("销售经理", "综合部")),
            (("销售经理", "前厅部"), ("销售经理", "综合部")),
            (("财务", "管理支持"), ("财务", "综合部")),
            (("人事专员", "管理"), ("人事专员", "综合部")),
            (("前厅员工", "前厅"), ("前厅接待", "前厅部")),
            (("前台", "前厅"), ("前厅接待", "前厅部")),
            (("值班经理", None), ("前厅经理", "前厅部")),
            (("保安", "客房"), ("安保", "前厅部")),
            (("保安员", "前厅部"), ("安保", "前厅部")),
            (("PA 保洁", "前厅"), ("PA保洁", "客房部")),
            (("工程主管", "工程"), ("工程", "客房部")),
            (("前厅主管", None), ("前厅主管", "前厅部")),
            (("客房主管", None), ("客房主管", "客房部")),
            (("客房经理", None), ("客房经理", "客房部")),
        ):
            with self.subTest(position=before[0]):
                self.assertEqual(assignment(*before), current)

    def test_transferred_employee_previous_task_keeps_original_review_scope(self):
        assignee = SimpleNamespace(user="staff", site="西站店", position="客房主管",
                                   department="客房部", access_level="supervisor")
        task = SimpleNamespace(user="staff", site="西站店", position="前厅接待",
                               department="前厅部", assignee_access_level="employee")
        first = SimpleNamespace(user="front-supervisor", site="西站店", position="前厅主管",
                                department="前厅部", access_level="supervisor")
        second = SimpleNamespace(user="room-manager", site="西站店", position="客房经理",
                                 department="客房部", access_level="department_manager")
        self.assertTrue(may_review(first, task, assignee))
        self.assertFalse(may_review(second, task, assignee))

    def test_photo_evidence_requires_only_capture_time_metadata(self):
        timestamp = {"captured_at": "2026-11-30T02:00:00Z"}
        self.assertEqual(photo_locations(None, 0), [])
        self.assertEqual(photo_locations([timestamp], 1),
                         [{"captured_at": "2026-11-30T02:00:00+00:00"}])
        with self.assertRaisesRegex(ValueError, "每张照片"):
            photo_locations([timestamp], 2)
        for invalid in (None, "2026-11-30T02:00:00", "bad-time"):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "有效拍摄时间"):
                photo_locations([{"captured_at": invalid}], 1)
