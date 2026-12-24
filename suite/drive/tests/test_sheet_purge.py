import unittest
from unittest.mock import patch

import frappe

from suite.drive.overrides.file import File


class TestSheetPurge(unittest.TestCase):
    def setUp(self):
        frappe.db.savepoint("sheet_purge")
        self.addCleanup(frappe.db.rollback, save_point="sheet_purge")
        self.sheet = frappe.get_doc({"doctype": "Sheet", "title": "Purge test"}).insert()
        self.file = frappe.get_doc("File", File.get_for_doc("Sheet", self.sheet.name))
        frappe.get_doc({"doctype": "Sheet Seq", "sheet": self.sheet.name, "next_seq": 2}).insert()

    def test_removed_file_purges_versioned_sheet(self):
        self.file.db_set("status", "Removed")
        self.assertTrue(frappe.db.exists("Sheet Seq", self.sheet.name))
        self.file.delete()
        self.assertFalse(frappe.db.exists("Sheet Seq", self.sheet.name))
        self.assertFalse(frappe.db.exists("Sheet", self.sheet.name))
        self.assertFalse(frappe.db.exists("File", self.file.name))

    def test_another_backing_file_preserves_sheet(self):
        self.file.db_set("status", "Removed")
        with patch.object(File, "get_for_doc", return_value="another-file"):
            self.file.delete()
        self.assertTrue(frappe.db.exists("Sheet Seq", self.sheet.name))
        self.assertTrue(frappe.db.exists("Sheet", self.sheet.name))
