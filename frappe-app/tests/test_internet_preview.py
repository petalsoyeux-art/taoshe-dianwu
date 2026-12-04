import base64
from datetime import datetime, timedelta
import gzip
from http.client import HTTPConnection
from http.cookies import SimpleCookie
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase
from unittest.mock import patch

import web_fixture as fixture
from internet_preview import Gateway, PORTAL_LOGIN


class InternetPreviewTest(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name) / "state.json"
        self.at = [datetime(2026, 12, 1, 9, 45, tzinfo=fixture.SHANGHAI)]
        fixture.seed(self.at)
        fixture.save_preview_data(self.data)
        self.upstream = fixture.PreviewServer(("127.0.0.1", 0), fixture.Handler)
        self.gateway = Gateway(0, self.upstream.server_port,
                               {"front": "fixture-password-technical", "store": "fixture-manager-password"}, self.data)
        for server in (self.upstream, self.gateway):
            receiver = Thread(target=server.serve_forever, kwargs={"poll_interval": .025}, daemon=True)
            receiver.start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
        self.client = HTTPConnection("127.0.0.1", self.gateway.server_port, timeout=3)
        self.addCleanup(self.client.close)

    def send(self, path, payload=None, cookie="", chunked=False, headers=None):
        body = json.dumps(payload).encode() if payload is not None else None
        content = (body[i:i + 32] for i in range(0, len(body), 32)) if chunked else body
        self.client.request("GET" if body is None else "POST", path, content,
                            headers={**({"Cookie": cookie} if cookie else {}),
                                     **({"Content-Type":"application/json", "X-Frappe-CSRF-Token":"preview-csrf"} if body is not None else {}),
                                     **(headers or {})}, encode_chunked=chunked)
        response = self.client.getresponse()
        return response.status, response.headers, response.read()

    def test_store_manager_can_create_and_disable_a_public_employee_account(self):
        base = "/api/method/taoshe_sop.api."
        account, password = "reception@example.invalid", "049527"

        def sign_in(account, password, expected=200, path="/api/method/login"):
            status, headers, _ = self.send(path, {"usr":account, "pwd":password})
            self.assertEqual(status, expected)
            if status == 200:
                cookie = SimpleCookie(headers["Set-Cookie"])["__Host-taoshe-trial"].value
                return "__Host-taoshe-trial=" + cookie

        manager = sign_in("YSDZ", "fixture-manager-password", path=PORTAL_LOGIN)
        front = sign_in("front", "fixture-password-technical")
        sign_in("owner", "local-demo-only", expected=401)
        sign_in(account, password, expected=401)
        payload = {"account": account, "password": password, "display_name": "测试接待", "site": "西站店",
                   "position": "前厅接待", "department": "前厅部", "access": "employee"}

        def staff_record(staff_id):
            status, _, body = self.send(base+"staff_management", cookie=manager)
            self.assertEqual(status, 200)
            return next(row for row in json.loads(body)["message"]["staff"] if row["id"] == staff_id)

        with patch.object(fixture, "data_path", self.data):
            self.assertEqual(self.send(base+"save_staff", cookie=manager)[0], 405)
            self.assertEqual(self.send(base+"save_staff", {"payload":payload}, front)[0], 403)
            for invalid in ("04952", "04952A", "049527\n", "０４９５２７", "9" * 129, 495270):
                with self.subTest(invalid=invalid):
                    status, _, body = self.send(base+"save_staff", {"payload": {**payload, "password":invalid}}, manager)
                    self.assertEqual(status, 417)
                    self.assertIn("6 至 128 位数字", json.loads(body)["message"])
            status, _, body = self.send(base+"save_staff", {"payload":payload}, manager)
            self.assertEqual(status, 200)
            staff_id = json.loads(body)["message"]["id"]
            item = staff_record(staff_id)
            self.assertTrue(item["enabled"])
            self.assertEqual((item["account"], item["position"]), (account, "前厅接待"))
            self.assertEqual(item["login_account"], "CSJD")
            self.assertEqual(self.send(base+"save_staff", {"payload":payload}, manager)[0], 417)
            saved = self.data.read_text(encoding="utf-8")
            self.assertNotIn(json.dumps(password), saved)
            fixture.load_preview_data(self.data)

            sign_in(account, "local-demo-only", expected=401)
            employee = sign_in(" CSJD ", password, path=PORTAL_LOGIN)
            sign_in("测试接待", password, expected=401, path=PORTAL_LOGIN)
            sign_in(" 测试接待 ", password)
            sign_in(account.upper(), password)
            status, _, body = self.send(base+"bootstrap", cookie=employee)
            self.assertEqual(status, 200)
            profile = json.loads(body)["message"]
            self.assertEqual(profile["position"], "前厅接待")
            self.assertFalse(profile["can_manage_staff"])

            changes = {"id":staff_id, "revision":item["revision"], "display_name": "测试接待",
                       "position":"PA保洁", "department":"客房部", "access":"employee", "staff_admin":True}
            self.assertEqual(self.send(base+"save_staff", {"payload":changes}, manager)[0], 200)
            self.assertEqual(self.send(base+"save_staff", {"payload":changes}, manager)[0], 417)
            item = staff_record(staff_id)
            self.assertEqual((item["position"],item["management_level"]), ("PA保洁",2))
            self.assertEqual(self.send(base+"disable_staff", {"staff_id":staff_id,"revision":item["revision"]}, manager)[0], 200)
            sign_in(account, password, expected=401)
            sign_in("测试接待", password, expected=401)
            sign_in("CSJD", password, expected=401, path=PORTAL_LOGIN)
            self.assertEqual(self.send(base+"bootstrap", cookie=employee)[0], 403)

    def test_persistent_local_preview_accepts_its_configured_demo_password(self):
        credentials = self.data.with_name("internet-passwords.json")
        credentials.write_text(json.dumps({"store":"fresh-shared-preview-password"}), encoding="utf-8")
        connection = HTTPConnection("127.0.0.1", self.upstream.server_port, timeout=3)
        self.addCleanup(connection.close)

        def sign_in(password):
            connection.request("POST", PORTAL_LOGIN, json.dumps({"usr":"YSDZ", "pwd":password}),
                               headers={"Content-Type":"application/json"})
            response = connection.getresponse()
            response.read()
            return response.status

        with patch.object(fixture, "data_path", self.data):
            self.assertEqual(sign_in("fresh-shared-preview-password"), 200)
            self.assertEqual(sign_in("old-shared-preview-password"), 401)
            credentials.write_text(json.dumps({"store":"rotated-shared-preview-password"}), encoding="utf-8")
            self.assertEqual(sign_in("fresh-shared-preview-password"), 401)
            self.assertEqual(sign_in("rotated-shared-preview-password"), 200)

    def test_staff_can_be_added_without_email_and_namesakes_use_distinct_logins(self):
        status, headers, _ = self.send(PORTAL_LOGIN, {"usr":"YSDZ","pwd":"fixture-manager-password"})
        self.assertEqual(status, 200)
        cookie = "__Host-taoshe-trial=" + SimpleCookie(headers["Set-Cookie"])["__Host-taoshe-trial"].value
        base = "/api/method/taoshe_sop.api."
        passwords = ["69348527", "89172534"]
        with patch.object(fixture, "data_path", self.data):
            for password in passwords:
                status, _, _ = self.send(base+"save_staff", {"payload":{
                    "display_name":"同名接待", "password":password, "site":"西站店",
                    "position":"前厅接待", "department":"前厅部", "access":"employee",
                }}, cookie)
                self.assertEqual(status, 200)
                if password == passwords[0]:
                    self.assertEqual(self.send(PORTAL_LOGIN, {"usr":"TMJD", "pwd":password})[0], 200)
        status, _, body = self.send(base+"staff_management", cookie=cookie)
        self.assertEqual(status, 200)
        namesakes = sorted((row for row in json.loads(body)["message"]["staff"] if row["display_name"] == "同名接待"),
                           key=lambda row: row["id"])
        self.assertEqual(len(namesakes), 2)
        self.assertEqual(self.send(PORTAL_LOGIN, {"usr":"TMJD","pwd":passwords[0]})[0], 401)
        for index, (row, password) in enumerate(zip(namesakes, passwords)):
            self.assertEqual(row["login_account"], "TMJD" + "AB"[index])
            self.assertEqual(self.send(PORTAL_LOGIN, {"usr":row["login_account"],"pwd":password})[0], 200)
            self.assertEqual(self.send(PORTAL_LOGIN, {"usr":row["login_account"],"pwd":passwords[1 - index]})[0], 401)
        retired, _ = namesakes
        with patch.object(fixture, "data_path", self.data):
            self.assertEqual(self.send(base+"disable_staff", {
                "staff_id":retired["id"], "revision":retired["revision"],
            }, cookie)[0], 200)
        self.assertEqual(self.send(PORTAL_LOGIN, {"usr":"TMJD", "pwd":passwords[1]})[0], 200)
        self.assertEqual(self.send("/api/method/login", {"usr":"同名接待", "pwd":passwords[1]})[0], 200)
        self.assertEqual(self.send(PORTAL_LOGIN, {"usr":retired["login_account"], "pwd":passwords[0]})[0], 401)

    def test_store_manager_can_save_a_reception_shift_through_the_web(self):
        fixture.add_staff("reception", "测试前厅接待", "前厅接待", "前厅部", "employee")
        fixture.add_staff("outside", "外店测试", "前厅接待", "前厅部", "employee", site="外店")
        fixture.frappe.get_doc({
            "doctype": fixture.api.TEMPLATE, "site":"西站店", "department":"前厅部", "position":"前厅接待",
            "shift":"早班", "enabled":1, "assignment":"person", "title":"前台交接测试", "instructions":"填写交接记录",
            "starts_at":"08:00", "ends_at":"17:00", "photo_count":0,
        }).insert(set_name="reception-morning")
        status, headers, _ = self.send(PORTAL_LOGIN,{"usr":"YSDZ","pwd":"fixture-manager-password"})
        self.assertEqual(status,200)
        cookie = "__Host-taoshe-trial=" + SimpleCookie(headers["Set-Cookie"])["__Host-taoshe-trial"].value
        prefix = "/api/method/taoshe_sop.api."
        status, _, body = self.send(prefix+"state?list_view=management",cookie=cookie)
        self.assertEqual(status,200)
        self.assertIn("reception", {row["name"] for row in json.loads(body)["message"]["shift_staff"]})
        payload = {"staff":"reception","date":self.at[0].date().isoformat(),"shift":"早班",
                   "locations":["前厅","前厅"],"is_lead":False}
        with patch.object(fixture, "data_path", self.data):
            for excluded in ("owner", "outside"):
                status, _, _ = self.send(prefix+"save_shift", {"payload":{**payload,"staff":excluded}}, cookie)
                self.assertEqual(status,403)
            status, _, _ = self.send(prefix+"save_shift", {"payload":payload}, cookie)
            self.assertEqual(status,200)
            self.assertEqual(self.send(prefix+"save_shift", {"payload":payload}, cookie)[0],417)
            fixture.load_preview_data(self.data)
        status, _, body = self.send(prefix+"state?list_view=management",cookie=cookie)
        self.assertEqual(status,200)
        self.assertIn({"name":"测试前厅接待","position":"前厅接待","department":"前厅部",
                       "date":payload["date"],"shift":"早班","site":"西站店",
                       "is_lead":False,"locations":["前厅"]}, json.loads(body)["message"]["roster"])
        tasks = [row for row in fixture.database[fixture.api.TASK].values() if row.template == "reception-morning"]
        self.assertEqual([(row.user,row.department,row.shift) for row in tasks],[("reception","前厅部","早班")])

    def test_chunked_photo_submission_and_connection_reuse(self):
        status, headers, _ = self.send("/api/method/login",
                                       {"usr":"front","pwd":"fixture-password-technical"}, chunked=True)
        self.assertEqual(status, 200)
        cookie = SimpleCookie(headers["Set-Cookie"])
        cookie_header = "__Host-taoshe-trial=" + cookie["__Host-taoshe-trial"].value
        original_connection = self.client.sock
        base = "/api/method/taoshe_sop.api."
        task = next(row for row in fixture.database[fixture.api.TASK].values()
                    if row.inspection_slot == "front-02")
        coords = fixture.api.PHOTO_SITE
        captured = self.at[0].isoformat()
        payload = {
            "task_id": task.name,
            "photos": [base64.b64encode(b"\xff\xd8\xfffixture\xff\xd9").decode()],
            "locations": [{"captured_at": captured}],
            "location_enabled": True,
            "upload_location": {"latitude":coords["latitude"],"longitude":coords["longitude"],
                                "accuracy":8,"observed_at":captured},
            "submission_note": "已巡查交接",
            "inspection_results": [{"outcome":"pass"} for _ in fixture.inspections.projection(task)["inspection_checks"]],
        }
        self.assertEqual(self.send(base+"submit", payload, cookie_header, chunked=True)[0], 200)
        self.assertIs(self.client.sock, original_connection)
        status, _, data = self.send(base+"notice_task?task_id="+task.name, cookie=cookie_header)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data)["message"]["status"], "pending")

    def test_fresh_location_allows_more_than_five_photos_after_a_slow_upload(self):
        status, headers, _ = self.send("/api/method/login",
                                       {"usr":"front", "pwd":"fixture-password-technical"})
        self.assertEqual(status, 200)
        cookie = SimpleCookie(headers["Set-Cookie"])["__Host-taoshe-trial"].value
        cookie_header = "__Host-taoshe-trial=" + cookie
        base = "/api/method/taoshe_sop.api."
        task = next(row for row in fixture.database[fixture.api.TASK].values()
                    if row.inspection_slot == "front-02")
        coords = fixture.api.PHOTO_SITE
        captured = self.at[0].isoformat()
        fix = {"latitude":coords["latitude"], "longitude":coords["longitude"],
               "accuracy":8, "observed_at":captured}
        proof = {"task_id":task.name, "photo_count":8, "upload_location":fix}
        clock_url, authorize_url = base+"photo_location_clock", base+"authorize_photo_upload"
        self.assertEqual(self.send(clock_url)[0], 403)
        status, _, data = self.send(clock_url, cookie=cookie_header)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data)["message"]["server_time_ms"], int(self.at[0].timestamp() * 1000))
        check = {**proof, "verify_only": True}
        status, _, data = self.send(authorize_url, check, cookie_header)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data)["message"], {"verified": True})
        outside = {**fix, "latitude": fix["latitude"] + .01}
        self.assertEqual(self.send(authorize_url, {**check, "upload_location":outside}, cookie_header)[0], 417)
        self.assertEqual(task.status, "todo")
        status, _, data = self.send(base+"authorize_photo_upload", proof, cookie_header)
        self.assertEqual(status, 200)
        ticket = json.loads(data)["message"]["ticket"]
        self.at[0] += timedelta(seconds=75)
        self.assertEqual(self.send(authorize_url, check, cookie_header)[0], 417)
        self.assertEqual(self.send(base+"authorize_photo_upload", proof, cookie_header)[0], 417)
        photos = [base64.b64encode(b"\xff\xd8\xfffixture\xff\xd9").decode()] * proof["photo_count"]
        payload = {
            "task_id":task.name, "photos":photos, "submission_note":"现场交接已核对",
            "locations":[{"captured_at":captured}] * len(photos), "location_enabled":True,
            "inspection_results":[{"outcome":"pass"} for _ in fixture.inspections.projection(task)["inspection_checks"]],
        }
        self.assertEqual(self.send(base+"submit", {**payload, "upload_location":fix}, cookie_header)[0], 417)
        self.assertEqual(self.send(base+"submit", {**payload, "photo_upload_ticket":ticket,
                                                   "photos":photos[:-1], "locations":payload["locations"][:-1]}, cookie_header)[0], 417)
        self.assertEqual(self.send(base+"submit", {**payload, "photo_upload_ticket":ticket}, cookie_header, chunked=True)[0], 200)
        self.assertEqual(fixture.database[fixture.api.TASK][task.name]["status"], "pending")

    def test_task_batches_can_exceed_the_gateway_request_size(self):
        status, headers, _ = self.send("/api/method/login", {"usr":"front", "pwd":"fixture-password-technical"})
        self.assertEqual(status, 200)
        cookie = SimpleCookie(headers["Set-Cookie"])["__Host-taoshe-trial"].value
        cookie_header = "__Host-taoshe-trial=" + cookie
        base = "/api/method/taoshe_sop.api."
        task = next(row for row in fixture.database[fixture.api.TASK].values()
                    if row.inspection_slot == "front-02")
        site = fixture.api.PHOTO_SITE
        captured = self.at[0].isoformat()
        photo_count = 7
        fix = {"latitude":site["latitude"], "longitude":site["longitude"], "accuracy":8, "observed_at":captured}
        status, _, data = self.send(base+"authorize_photo_upload", {
            "task_id":task.name, "photo_count":photo_count, "upload_location":fix,
        }, cookie_header)
        self.assertEqual(status, 200)
        ticket = json.loads(data)["message"]["ticket"]
        result = {"task_id":task.name, "photos":[], "locations":[], "location_enabled":True,
                  "submission_note":"交接已完成", "inspection_results":[{"outcome":"pass"} for _ in
                      fixture.inspections.projection(task)["inspection_checks"]]}
        status, _, data = self.send(base+"submit", result, cookie_header)
        self.assertEqual(status, 417)
        self.assertIn("至少上传 1 张", json.loads(data)["message"])
        staged = {**result, "photo_upload_ticket":ticket, "staged_photo_count":photo_count}
        self.assertEqual(self.send(base+"submit", staged, cookie_header)[0], 417)
        self.assertEqual(task.status, "todo")

        images = [b"\xff\xd8\xff" + bytes([index]) * (fixture.api.IMAGE_LIMIT - 5) + b"\xff\xd9"
                  for index in range(photo_count)]
        encoded = [base64.b64encode(image).decode() for image in images]
        self.assertGreater(sum(map(len, encoded)), 16 * 1024 * 1024)
        for index, photo in enumerate(encoded):
            batch = {"task_id":task.name, "ticket":ticket, "photo_count":photo_count,
                     "start":index, "photos":[photo], "locations":[{"captured_at":captured}]}
            self.assertEqual(self.send(base+"upload_task_photo_batch", batch, cookie_header)[0], 200)
        self.assertEqual(self.send(base+"submit", staged, cookie_header)[0], 200)
        self.assertEqual(task.status, "pending")
        attempt = fixture.database[fixture.api.SUBMISSION][task.submission]
        names = json.loads(attempt.photos)
        self.assertEqual([fixture.database["File"][name].get_content() for name in names], images)

    def test_versioned_scripts_are_compressed_and_revalidate(self):
        path = "/assets/taoshe_sop/portal/work.js?v=20261201-2"
        status, headers, packed = self.send(path, headers={"Accept-Encoding": "gzip"})
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Encoding"], "gzip")
        self.assertIn(b"syncInternetPreview", gzip.decompress(packed))
        self.assertIn("public", headers["Cache-Control"])
        self.assertEqual(self.send(path, headers={"Accept-Encoding":"gzip",
                                                 "If-None-Match":headers["ETag"]})[0], 304)
        status, headers, html = self.send("/taoshe-work")
        self.assertEqual(status, 200)
        self.assertIn(b'data-login-ready="true"', html)
        self.assertNotIn(b'socket.io.min.js', html)
        self.assertEqual(headers["Cache-Control"], "no-store")
