import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from taoshe_sop.catalog import import_templates


class CatalogTest(TestCase):
    def setUp(self):
        self.site = "西站店"
        self.entry = {"code": "F02", "position": "前台", "department": "前厅", "shift": "早班",
                      "starts_at": "08:00", "ends_at": "09:00"}

    def test_preview_contains_photo_instructions_and_is_disabled(self):
        result = import_templates(self.site, [self.entry])
        self.assertEqual(result["mode"], "preview")
        row = result["templates"][0]
        self.assertEqual((row["enabled"], row["photo_count"], row["position"]), (0, 2, "前厅接待"))
        self.assertEqual(row["department"], "前厅部")
        self.assertIn("水吧台面全景", row["instructions"])

    def test_monthly_and_unscoped_location_tasks_are_rejected(self):
        for code in ("F12", "H06", "H08"):
            with self.subTest(code=code), self.assertRaisesRegex(ValueError, "暂不能导入"):
                import_templates(self.site, [{**self.entry, "code": code}])
        with self.assertRaisesRegex(ValueError, "重复配置"):
            import_templates(self.site, [self.entry, self.entry])

    def test_repeated_import_preserves_existing_templates(self):
        docs = {}

        def exists(doctype, key):
            if isinstance(key, dict):
                return any(all(values[k] == v for k, v in key.items()) for values in docs.values())
            return key in docs

        def document(values):
            return SimpleNamespace(insert=lambda set_name, **_: docs.setdefault(set_name, values))

        frappe = SimpleNamespace(db=SimpleNamespace(exists=exists), get_doc=document)
        with patch.dict(sys.modules, {"frappe": frappe}):
            first = import_templates(self.site, [self.entry], apply=True)
            next(iter(docs.values()))["enabled"] = 1
            second = import_templates(self.site, [self.entry], apply=True)
        self.assertEqual((len(first["created"]), len(second["skipped_existing"])), (1, 1))
        self.assertEqual(next(iter(docs.values()))["enabled"], 1)
