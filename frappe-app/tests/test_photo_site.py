from datetime import datetime, timedelta, timezone
from unittest import TestCase

from taoshe_sop.photo_site import SITE, verify_position


class PhotoSiteTest(TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 1, 1, 38, tzinfo=timezone.utc)
        self.position = {
            "latitude": SITE["latitude"],
            "longitude": SITE["longitude"],
            "accuracy": 8,
            "observed_at": self.now.isoformat(),
        }

    def test_hotel_center_passes_and_store_name_cannot_override_an_outside_fix(self):
        verify_position(self.position, self.now)
        verify_position({**self.position, "latitude": SITE["latitude"] + .0018}, self.now)
        with self.assertRaisesRegex(ValueError, "不在陶舍酒店"):
            verify_position({**self.position, "latitude": SITE["latitude"] + .0027,
                             "address": SITE["address"]}, self.now)

    def test_rejects_a_fix_whose_error_radius_crosses_the_boundary(self):
        with self.assertRaisesRegex(ValueError, "定位精度不足"):
            verify_position({**self.position, "latitude": SITE["latitude"] + .0021,
                             "accuracy": 25}, self.now)

    def test_rejects_missing_stale_and_invalid_measurements(self):
        with self.assertRaisesRegex(ValueError, "先获取手机当前位置"):
            verify_position(None, self.now)
        with self.assertRaisesRegex(ValueError, "过期"):
            verify_position(self.position, self.now + timedelta(seconds=31))
        for latitude in (float("nan"), True, 10**1000):
            with self.subTest(latitude=latitude), self.assertRaisesRegex(ValueError, "无效"):
                verify_position({**self.position, "latitude": latitude}, self.now)
