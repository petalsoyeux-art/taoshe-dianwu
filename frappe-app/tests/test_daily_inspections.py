import base64
import json
from datetime import datetime, timedelta
from unittest import TestCase

from taoshe_sop.domain import SHANGHAI
from web_fixture import AccessError, add_staff, api, database, events, frappe, inspections, seed
from taoshe_sop import photo_retention


class DailyInspectionTest(TestCase):
    def setUp(self):
        self.at = [datetime(2026, 12, 1, 8, 10, tzinfo=SHANGHAI)]
        seed(self.at)

    def sign_in(self, user):
        frappe.session.user = user

    def task(self, code):
        return next(row for row in database[api.TASK].values() if row.inspection_slot == code)

    def submission(self, task):
        captured = self.at[0].isoformat()
        return {
            "task_id": task.name,
            "photos": [base64.b64encode(b"\xff\xd8\xfffixture\xff\xd9").decode()],
            "submission_note": "已现场巡查并复核交接记录。",
            "locations": [{"captured_at": captured}], "location_enabled": True,
            "upload_location": {"latitude": api.PHOTO_SITE["latitude"], "longitude": api.PHOTO_SITE["longitude"],
                                "accuracy": 8, "observed_at": captured},
            "inspection_results": [{"outcome": "pass"} for _ in inspections.projection(task)["inspection_checks"]],
        }

    def test_all_36_document_slots_with_work_hours_overlap_and_no_lunch(self):
        entries = inspections.catalogue()
        self.assertEqual({key: len(row["slots"]) for key, row in entries.items()},
                         {"店长": 9, "前厅经理": 10, "客房经理": 10, "厨师长": 7})
        self.assertTrue(all(slot["title"] != "午餐与休息" for slot in entries["店长"]["slots"]))
        self.assertEqual(len(inspections.projection(self.task("store-02"))["inspection_checks"]), 8)
        self.assertEqual(self.task("chef-04").due, self.task("chef-05").due)
        self.assertEqual(self.task("front-01").opens, self.task("front-02").opens)
        self.assertEqual(self.task("chef-07").due[11:16], "14:00")
        self.assertEqual(self.task("rooms-10").due[11:16], "17:30")
        for position, department in entries.items():
            work_hours = [value.split("–") for value in department["hours"]]
            for slot in department["slots"]:
                self.assertTrue(any(begin <= slot["start"] < slot["end"] <= end
                                    for begin, end in work_hours), (position, slot))
        inspections.dispatch_day(self.at[0])
        self.assertEqual(sum(row.task_kind == inspections.KIND for row in database[api.TASK].values()), 36)
        self.at[0] += timedelta(days=1)
        api.dispatch_job()
        self.assertEqual(sum(row.task_kind == inspections.KIND for row in database[api.TASK].values()), 72)

    def test_daily_notice_titles_for_scheduled_and_legacy_messages(self):
        breakfast = self.task("store-01")
        morning = self.task("store-02")
        self.at[0] = datetime.fromisoformat(breakfast.opens)
        inspections.dispatch_day(self.at[0])
        self.at[0] = datetime.fromisoformat(morning.opens)
        inspections.dispatch_day(self.at[0])
        self.sign_in("store")
        inbox = api.task_inbox()
        self.assertEqual([(row.task_id, row.task_title) for row in inbox["entries"]],
                         [(morning.name, morning.title), (breakfast.name, breakfast.title)])

        database[api.notices.NOTICE][inbox["entries"][0].id].task_title = None
        database[api.notices.NOTICE][inbox["entries"][1].id].task_title = "null"
        api.read_task_notice(inbox["entries"][0].id)
        repaired = api.task_inbox()
        self.assertEqual([(row.task_title, row.is_read) for row in repaired["entries"]],
                         [(morning.title, 1), (breakfast.title, 0)])
        self.assertEqual(repaired["unread"], 1)

        breakfast.site = "另一家门店"
        self.assertEqual(api.task_inbox()["entries"][1].task_title, "任务名称暂不可用")
        del database[api.TASK][morning.name]
        self.assertEqual(api.task_inbox()["entries"][0].task_title, "任务名称暂不可用")

    def test_exact_deadline_late_explanation_is_not_submission(self):
        task = self.task("front-01")
        self.sign_in("front")
        self.at[0] = datetime.fromisoformat(task.opens) - timedelta(seconds=1)
        with self.assertRaisesRegex(ValueError, "尚未开始"):
            api.submit(**self.submission(task))
        self.at[0] = datetime.fromisoformat(task.due)
        with self.assertRaisesRegex(ValueError, "填写逾期原因"):
            api.submit(**self.submission(task))
        with self.assertRaisesRegex(ValueError, "逾期原因"):
            api.explain_late(task.name, " ")
        request = api.explain_late(task.name, "交接结束时设备故障")["id"]
        with self.assertRaisesRegex(ValueError, "已有待审批"):
            api.explain_late(task.name, "重复提交")
        self.sign_in("owner")
        with self.assertRaises(AccessError):
            api.decide_late(task.name, "approved")
        self.sign_in("rooms")
        with self.assertRaises(AccessError):
            api.late_history(task.name)
        self.sign_in("store")
        self.assertEqual([row["id"] for row in api.daily_work()["review"]], [task.name])
        detail = api.notice_task(task.name)["late_explanation"]
        self.assertEqual((detail["reason"], detail["decision"]), ("交接结束时设备故障", "pending"))
        api.decide_late(task.name, "rejected", "请补充具体时刻")
        self.sign_in("front")
        detail = api.notice_task(task.name)["late_explanation"]
        self.assertEqual((detail["decision"], detail["decision_note"]), ("rejected", "请补充具体时刻"))
        updated = api.explain_late(task.name, "08:29 门岗终端临时断线")["id"]
        self.assertNotEqual(request, updated)
        self.sign_in("store")
        api.decide_late(task.name, "approved")
        self.sign_in("front")
        self.assertEqual(task.status, "todo")
        self.assertEqual(api.notice_task(task.name)["late_explanation"]["reason"], "08:29 门岗终端临时断线")
        self.assertIsNone(task.submission)
        self.assertEqual([row["decision"] for row in api.late_history(task.name)["entries"]], ["approved", "rejected"])
        with self.assertRaisesRegex(ValueError, "填写逾期原因"):
            api.submit(**self.submission(task))
        self.assertTrue(any(rec[1]["user"] == "front" and rec[1]["after_commit"] for rec in events))

    def test_compact_task_lists_preserve_scope_order_and_details(self):
        for user in ("front", "store", "guard", "owner"):
            self.sign_in(user)
            full, compact = api.daily_work(), api.daily_work(summary=1)
            for area in ("tasks", "review"):
                self.assertEqual([row["id"] for row in full[area]], [row["id"] for row in compact[area]])
                self.assertFalse(any("inspection_checks" in row for row in compact[area]))
            complete = api.state()
            for area in ("tasks", "review"):
                expected = [row["id"] for row in complete[area] if row["task_kind"] != inspections.KIND]
                self.assertEqual([row["id"] for row in api.state(list_view=area)[area]], expected)
            management = api.state(list_view="management")
            for field in ("performance", "previous_performance", "staff", "publish_staff", "roster", "templates"):
                self.assertEqual(management[field], complete[field])
        listing = api.owner_work(summary=1)["tasks"]
        self.assertEqual([row["id"] for row in listing], [row["id"] for row in api.owner_work()["tasks"]])
        self.assertTrue(all(row["department"] in ("综合部","前厅部","客房部","餐饮部") for row in listing))
        first = api.owner_work(summary=1, page_size=24)
        second = api.owner_work(summary=1, page_size=24, offset=first["next_offset"])
        self.assertEqual(first["tasks"] + second["tasks"], listing)
        self.assertIsNone(second["next_offset"])
        cards = api.sop_catalog(summary=1)["rows"]
        self.assertEqual([row["code"] for row in cards], [row["code"] for row in api.sop_catalog()["rows"]])
        self.assertTrue(all("steps" not in row and "version" in row for row in cards))
        detail = api.notice_task(self.task("front-01").name)
        self.assertTrue(detail["inspection_checks"])
        self.assertEqual((detail["department"],detail["position"],detail["assignee"]),
                         ("前厅部","前厅经理","演示前厅经理"))

    def test_special_task_dispatch_and_recipient_list_share_the_same_authorization(self):
        add_staff("sales", "测试销售经理", "销售经理", "综合部", "department_manager")
        add_staff("reception", "测试前厅接待", "前厅接待", "前厅部", "employee")
        add_staff("second-store", "测试店长", "店长", "管理", "manager")
        add_staff("outside", "外店安保", "安保", "前厅部", "employee", site="外店")
        add_staff("disabled", "停用客房员工", "客房服务员", "客房部", "employee")
        database[api.STAFF]["disabled"].app_disabled = 1

        base = {"title":"派发范围验证", "instructions":"确认测试范围", "date":self.at[0].date().isoformat(),
                "ends_at":"18:00", "photo_count":0}
        expected = {
            "owner": {"store", "second-store", "front", "rooms", "chef"},
            "store": {"second-store", "front", "rooms", "chef", "guard", "sales", "reception"},
            "front": {"guard", "reception"},
        }
        for actor, allowed in expected.items():
            with self.subTest(actor=actor):
                self.sign_in(actor)
                desk = api.state(list_view="management")
                self.assertEqual({row["name"] for row in desk["publish_staff"]}, allowed)
                before = set(database[api.TASK])
                payload = {**base, "scope":"all", "request_id":"test-dispatch-" + actor}
                self.assertEqual(api.create_assessment(payload), {"assigned":len(allowed), "created":len(allowed)})
                created = [row for key, row in database[api.TASK].items() if key not in before]
                self.assertEqual({row.user for row in created}, allowed)
                self.assertEqual(api.create_assessment(payload)["created"], 0)
                self.assertEqual({entry.recipient for entry in database[api.notices.NOTICE].values()
                                  if entry.task in {task.name for task in created}}, allowed)

        for actor, blocked in (("owner", ("sales", "guard")), ("store", ("owner", "store", "outside", "disabled"))):
            self.sign_in(actor)
            for target in blocked:
                with self.subTest(actor=actor, excluded=target), self.assertRaisesRegex(ValueError, "没有可接收任务"):
                    api.create_assessment({**base, "scope":"person", "staff":target, "request_id":"test-excluded"})

        self.sign_in("owner")
        self.assertEqual(api.create_assessment({**base, "scope":"position", "position":"厨师长",
                                                "request_id":"test-chef-position"})["assigned"], 1)
        self.assertEqual({row["name"] for row in api.state(list_view="management")["schedule_staff"]},
                         {"store", "second-store"})
        self.sign_in("store")
        self.assertEqual({row["name"] for row in api.state(list_view="management")["schedule_staff"]},
                         {"front", "rooms", "sales"})

        for actor, department, allowed in (
            ("store", "前厅部", {"front", "guard", "reception"}),
            ("front", "前厅部", {"guard", "reception"}),
            ("owner", "综合部", {"store", "second-store"}),
        ):
            self.sign_in(actor)
            payload = {**base, "scope":"department", "department":department, "request_id":f"department-{actor}"}
            cards = api.state(list_view="management", section="publish")["publish_staff"]
            self.assertEqual({row["name"] for row in cards if row["department"] == department}, allowed)
            before = set(database[api.TASK])
            self.assertEqual(api.create_assessment(payload), {"assigned":len(allowed), "created":len(allowed)})
            created = [task for key, task in database[api.TASK].items() if key not in before]
            self.assertEqual({task.user for task in created}, allowed)
            self.assertEqual(api.create_assessment(payload)["created"], 0)

        self.sign_in("front")
        with self.assertRaisesRegex(ValueError, "没有可接收任务"):
            api.create_assessment({**base, "scope":"department", "department":"客房部", "request_id":"blocked"})
        with self.assertRaisesRegex(ValueError, "有效的任务派发部门"):
            api.create_assessment({**base, "scope":"department", "department":"未知部门", "request_id":"invalid"})

    def test_operating_departments_can_view_and_review_their_tasks(self):
        add_staff("room-worker", "测试客房员工", "客房服务员", "客房部", "employee")
        add_staff("kitchen-worker", "测试餐饮员工", "明档", "餐饮部", "employee")
        add_staff("office-worker", "测试综合专员", "综合专员", "综合部", "employee")
        workers = {"front":"guard", "rooms":"room-worker", "chef":"kitchen-worker"}
        self.sign_in("store")
        api.create_assessment({"title":"部门审批验证", "instructions":"填写完成说明", "scope":"all", "photo_count":0,
                               "date":self.at[0].date().isoformat(), "ends_at":"18:00", "request_id":"department-review"})
        tasks = {task.user:task.name for task in database[api.TASK].values() if task.title == "部门审批验证"}
        for reviewer, employee in workers.items():
            self.sign_in(reviewer)
            self.assertTrue(api.bootstrap()["can_view_team_tasks"])
            team = {row["id"] for row in api.state(list_view="team_tasks")["team_tasks"]}
            self.assertIn(tasks[employee], team)
            self.assertTrue(api.notice_task(tasks[employee])["can_review"])
            for other in set(workers.values()) - {employee} | {"office-worker"}:
                self.assertNotIn(tasks[other], team)
                with self.assertRaises(AccessError):
                    api.notice_task(tasks[other])
            self.sign_in(employee)
            with self.assertRaises(AccessError):
                api.state(list_view="team_tasks")
            events.clear()
            api.submit(tasks[employee], [], submission_note="已完成记录")
            self.assertEqual({event[1]["user"] for event in events}, {employee, reviewer, "store", "owner"})

        self.sign_in("office-worker")
        api.submit(tasks["office-worker"], [], submission_note="已完成记录")
        self.sign_in("store")
        self.assertEqual({row["id"] for row in api.state(list_view="review")["review"]},
                         {tasks[employee] for employee in workers.values()})
        with self.assertRaises(AccessError):
            api.review(tasks["office-worker"], "approved")
        api.review(tasks["guard"], "approved")
        with self.assertRaisesRegex(ValueError, "当前任务不能审核"):
            api.review(tasks["guard"], "approved")

        self.sign_in("rooms")
        with self.assertRaises(AccessError):
            api.review(tasks["kitchen-worker"], "approved")
        self.assertEqual([row["id"] for row in api.state(list_view="review")["review"]], [tasks["room-worker"]])
        api.review(tasks["room-worker"], "returned", "请补全交接记录")
        self.sign_in("chef")
        api.review(tasks["kitchen-worker"], "approved")

    def test_store_can_review_inspection_submissions_but_late_reason_follows_direct_approver(self):
        add_staff("other-store", "另一店长", "店长", "综合部", "manager")
        task = self.task("front-01")
        self.sign_in("front")
        api.submit(**self.submission(task))
        self.sign_in("other-store")
        detail = api.notice_task(task.name)
        self.assertTrue(detail["can_review"])
        self.assertFalse(detail["can_review_late"])
        self.assertIn(task.name, {row["id"] for row in api.daily_work(summary=1)["review"]})
        api.review(task.name, "returned", "请补充交班记录")
        self.at[0] = datetime.fromisoformat(task.due)
        self.sign_in("front")
        api.explain_late(task.name, "终端故障")
        self.sign_in("other-store")
        self.assertNotIn(task.name, {row["id"] for row in api.daily_work(summary=1)["review"]})
        with self.assertRaises(AccessError):
            api.decide_late(task.name, "approved")
        self.sign_in("store")
        self.assertIn(task.name, {row["id"] for row in api.daily_work(summary=1)["review"]})
        api.decide_late(task.name, "approved")

    def test_staff_departments_are_canonical_for_presets_and_custom_roles(self):
        self.sign_in("owner")
        directory = api.staff_management()
        self.assertEqual(directory["departments"], ["前厅部", "客房部", "餐饮部", "综合部"])
        self.assertEqual({row["position"]: row["department"] for row in directory["staff"]}, {
            "总经理":"综合部", "店长":"综合部", "前厅经理":"前厅部", "客房经理":"客房部",
            "厨师长":"餐饮部", "安保":"前厅部",
        })
        self.assertEqual(directory["presets"]["财务"], {"department":"综合部"})
        self.assertIn("安保", directory["presets"])
        self.assertNotIn("保安", directory["presets"])
        self.assertEqual(directory["presets"]["销售经理"], {"department":"综合部"})
        sales_sop = next(row for row in api.sop_catalog()["rows"] if row["code"] == "F19")
        self.assertEqual((sales_sop["department"],sales_sop["position"]), ("综合部","销售经理"))
        for position, department in (("保安", "前厅部"), ("工程", "客房部"), ("勤杂", "餐饮部"),
                                     ("财务", "综合部"), ("销售经理", "综合部")):
            with self.subTest(position=position):
                saved = api.save_staff({"display_name":"测试" + position, "position":position, "department":"外设部门",
                                        "site":"西站店", "access":"employee", "password":"648721"})
                self.assertEqual(database[api.STAFF][saved["id"]].department, department)
        custom = {"display_name":"测试综合专员", "position":"综合专员", "site":"西站店",
                  "access":"employee", "password":"648721"}
        with self.assertRaisesRegex(ValueError, "请选择前厅部"):
            api.save_staff({**custom, "department":"外设部门"})
        saved = api.save_staff({**custom, "department":"综合部"})
        self.assertEqual(database[api.STAFF][saved["id"]].department, "综合部")
        self.assertTrue(all(row.department == "综合部" for row in database[api.TASK].values() if row.position == "店长"))

    def test_dispatch_by_position_can_distinguish_the_same_position_in_two_departments(self):
        add_staff("front-duty", "测试前厅值守", "值守专员", "前厅部", "employee")
        add_staff("room-duty", "测试客房值守", "值守专员", "客房部", "employee")
        self.sign_in("store")
        payload = {"title":"按部门派发测试", "instructions":"完成值守记录", "date":self.at[0].date().isoformat(),
                   "ends_at":"18:00", "photo_count":0, "scope":"position", "position":"值守专员"}
        selected = api.create_assessment({**payload, "department":"前厅部", "request_id":"by-department"})
        self.assertEqual(selected, {"assigned":1,"created":1})
        self.assertEqual([row.user for row in database[api.TASK].values() if row.title == payload["title"]], ["front-duty"])
        with self.assertRaisesRegex(ValueError, "有效的任务派发部门"):
            api.create_assessment({**payload, "department":"无效部门", "request_id":"invalid-department"})
        self.assertEqual(api.create_assessment({**payload, "request_id":"legacy-position"})["assigned"], 2)

    def test_submitted_evidence_can_be_read_in_pages(self):
        task = self.task("front-01")
        self.sign_in("front")
        submission = self.submission(task)
        submission["photos"] *= 6
        submission["locations"] *= 6
        api.submit(**submission)
        self.sign_in("store")
        first = api.evidence(task.name, offset=0)
        self.assertEqual(len(first["photos"]), 4)
        self.assertEqual(first["next_offset"], 4)
        second = api.evidence(task.name, offset=4, attempt_id=first["attempt_id"])
        self.assertIsNone(second["next_offset"])
        self.assertEqual(first["photos"] + second["photos"], api.evidence(task.name))
        self.assertEqual(first["locations"] + second["locations"], api.evidence(task.name, 1)["locations"])
        self.sign_in("rooms")
        with self.assertRaises(AccessError):
            api.evidence(task.name, offset=4, attempt_id=first["attempt_id"])

    def test_only_miniprogram_photos_expire_and_review_history_remains(self):
        mini_task = self.task("front-01")
        web_task = self.task("front-02")
        self.sign_in("front")
        mini_submission = self.submission(mini_task)
        api.submit(**mini_submission, photo_source="miniprogram")
        api.submit(**self.submission(web_task))
        mini_attempt = database[api.SUBMISSION][mini_task.submission]
        web_attempt = database[api.SUBMISSION][web_task.submission]
        mini_file, = json.loads(mini_attempt.photos)
        web_file, = json.loads(web_attempt.photos)
        self.sign_in("store")
        api.review(mini_task.name, "approved", "交接记录已确认")

        self.at[0] += photo_retention.RETENTION - timedelta(seconds=1)
        self.assertEqual(photo_retention.purge_expired_photos(self.at[0]), 0)
        self.assertEqual(api.evidence(mini_task.name), mini_submission["photos"])

        self.at[0] += timedelta(seconds=1)
        self.assertTrue(api.evidence(mini_task.name, offset=0)["photos_expired"])
        self.assertIn(mini_file, database["File"])
        self.assertEqual(photo_retention.purge_expired_photos(self.at[0]), 1)
        self.assertNotIn(mini_file, database["File"])
        self.assertIn(web_file, database["File"])
        self.assertEqual(len(api.evidence(web_task.name)), 1)
        self.assertEqual(api.evidence(mini_task.name), [])
        self.assertEqual(mini_attempt.decision, "approved")
        self.assertEqual(mini_attempt.note, "交接记录已确认")
        self.assertEqual(mini_attempt.submission_note, mini_submission["submission_note"])
        self.assertEqual(photo_retention.purge_expired_photos(self.at[0]), 0)

    def test_miniprogram_correction_issue_photos_expire_without_removing_the_order(self):
        self.sign_in("store")
        captured = self.at[0].isoformat()
        issue_photo = self.submission(self.task("front-01"))
        payload = {"staff": "guard", "title": "门岗整改", "location": "门岗", "inspection_note": "门岗发现问题",
                   "instructions": "清洁后复核", "sop_code": api.sop_catalog()["rows"][0]["code"],
                   "date": self.at[0].date().isoformat(), "ends_at": "19:00", "photo_count": 1, "request_id": "issue-photo",
                   "inspection_photos": issue_photo["photos"], "inspection_photo_times": [{"captured_at": captured}],
                   "location_enabled": True, "upload_location": issue_photo["upload_location"]}
        mini = api.create_correction({**payload, "photo_source": "miniprogram"})["task_id"]
        web = api.create_correction({**payload, "request_id": "web-issue-photo"})["task_id"]
        self.assertEqual(api.inspection_evidence(mini)["photos"], issue_photo["photos"])
        self.at[0] += photo_retention.RETENTION
        self.assertTrue(api.inspection_evidence(mini)["photos_expired"])
        self.assertEqual(photo_retention.purge_expired_photos(self.at[0]), 1)
        self.assertEqual(api.inspection_evidence(web)["photos"], issue_photo["photos"])
        self.assertEqual(database[api.TASK][mini].inspection_note, "门岗发现问题")
        self.assertEqual(database[api.TASK][mini].inspection_photos, "[]")

    def test_on_time_checklist_geofence_and_direct_review(self):
        task = self.task("front-01")
        self.sign_in("front")
        valid = self.submission(task)
        with self.assertRaisesRegex(ValueError, "只有逾期"):
            api.explain_late(task.name, "提早填写")
        with self.assertRaisesRegex(ValueError, "逐项"):
            api.submit(**{**valid, "inspection_results": []})
        malformed = [{"outcome":"na"} for _ in valid["inspection_results"]]
        with self.assertRaisesRegex(ValueError, "不适用原因"):
            api.submit(**{**valid, "inspection_results": malformed})
        with self.assertRaisesRegex(ValueError, "定位已关闭"):
            api.submit(**{**valid, "location_enabled": False})
        outside = {**valid["upload_location"], "latitude": valid["upload_location"]["latitude"] + .01}
        with self.assertRaisesRegex(ValueError, "不在陶舍酒店"):
            api.submit(**{**valid, "upload_location": outside})
        api.submit(**valid)
        self.sign_in("owner")
        self.assertEqual(api.notice_task(task.name)["status"], "pending")
        with self.assertRaises(AccessError):
            api.review(task.name, "approved")
        self.sign_in("store")
        api.review(task.name, "approved")
        self.assertEqual(api.evidence(task.name, 1)["photos"], valid["photos"])
        self.sign_in("front")
        data = api.notice_task(task.name)
        self.assertEqual(data["status"], "approved")
        self.assertEqual(data["inspection_results"][0]["outcome"], "pass")

    def test_store_goes_to_owner_chef_goes_to_store_and_multiple_approvers_require_explicit_assignment(self):
        self.assertEqual(self.task("store-01").inspection_reviewer, "owner")
        self.assertEqual(self.task("chef-01").inspection_reviewer, "store")
        add_staff("other_store","另一店长","店长","管理","manager")
        self.at[0] += timedelta(days=1)
        inspections.dispatch_day(self.at[0])
        next_day = next(row for row in database[api.TASK].values()
                        if row.inspection_slot == "front-01" and row.service_date == self.at[0].date())
        self.assertIsNone(next_day.inspection_reviewer)
        self.sign_in("front")
        with self.assertRaisesRegex(ValueError, "直属审批人"):
            api.submit(**self.submission(next_day))
        self.sign_in("owner")
        staff = next(row for row in api.staff_management()["staff"] if row["id"] == "front")
        self.assertEqual({person["id"] for person in staff["inspection_approvers"]}, {"store", "other_store"})
        api.set_inspection_supervisor("front", staff["revision"], "store")
        self.assertEqual(next_day.inspection_reviewer, "store")
        self.assertEqual(self.task("front-01").inspection_reviewer, "store")
