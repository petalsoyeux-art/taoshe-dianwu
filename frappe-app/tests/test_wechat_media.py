from unittest import TestCase
from unittest.mock import patch

from web_fixture import frappe
from taoshe_sop import wechat_media


class WechatMediaTest(TestCase):
    def test_signature_uses_the_exact_page_url(self):
        page = "https://work.example.com/taoshe-work?x=1"
        self.assertEqual(wechat_media.signature("ticket", "rand", 1760000000, page),
                         "6e5d1f5b490080b273bf47667fca97679521347c")
        self.assertNotEqual(wechat_media.signature("ticket", "rand", 1760000000, page + "&x=2"),
                            "6e5d1f5b490080b273bf47667fca97679521347c")

    def test_only_signs_the_configured_https_portal(self):
        origin = "https://work.example.com"
        self.assertTrue(wechat_media.valid_page(origin + "/taoshe-work?x=1", origin))
        for page in ("http://work.example.com/taoshe-work", origin + "/desk",
                     origin + "/taoshe-work#fragment",
                     "https://work.example.com.evil.invalid/taoshe-work",
                     "https://work.example.com@evil.invalid/taoshe-work"):
            with self.subTest(page=page):
                self.assertFalse(wechat_media.valid_page(page, origin))

    def test_external_media_is_disabled_until_configured(self):
        with patch.dict(frappe.conf, {}, clear=True):
            self.assertEqual(wechat_media.config(None), {"enabled": False})
