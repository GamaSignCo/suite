import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import frappe

from suite.drive.utils.files import FileManager
from suite.drive.utils.storage_safety import StoragePathGuard


class TestStorageReferenceQuery(unittest.TestCase):
    def setUp(self):
        self.manager = Mock(s3_enabled=True)
        self.guard = StoragePathGuard(self.manager)

    def test_directory_query_covers_both_trailing_slash_spellings(self):
        with (
            patch("suite.drive.utils.storage_safety.get_url", return_value="https://test.invalid"),
            patch.object(frappe.db, "sql", return_value=[]) as query,
        ):
            self.assertEqual(list(self.guard._references("private/files/folder/", True)), [])
        sql, values = query.call_args.args
        self.assertIn("private/files/folder", values)
        self.assertIn("private/files/folder/", values)
        self.assertIn("private/files/folder/%", values)
        self.assertNotIn("private/files/folder", sql)

    def test_literal_wildcards_cannot_expand_the_directory_prefix(self):
        with (
            patch("suite.drive.utils.storage_safety.get_url", return_value="https://test.invalid"),
            patch.object(frappe.db, "sql", return_value=[]) as query,
        ):
            list(self.guard._references("private/files/100%_done/", True))
        self.assertIn("private/files/100\\%\\_done/%", query.call_args.args[1])

    def test_reference_scan_continues_past_the_first_page(self):
        first = [frappe._dict(name=f"row-{index:04}") for index in range(500)]
        last = frappe._dict(name="row-0500")
        with (
            patch("suite.drive.utils.storage_safety.get_url", return_value="https://test.invalid"),
            patch.object(frappe.db, "sql", side_effect=[first, [last]]) as query,
        ):
            rows = list(self.guard._references("private/files/folder/", True))
        self.assertEqual(len(rows), 501)
        self.assertEqual(rows[-1].name, "row-0500")
        self.assertEqual(query.call_args.args[1][1], "row-0499")

    def test_public_framework_urls_keep_their_public_storage_identity(self):
        with TemporaryDirectory() as directory:
            manager = object.__new__(FileManager)
            manager.site_folder = Path(directory)
            manager.s3_enabled = False
            guard = StoragePathGuard(manager)
            with patch("suite.drive.utils.storage_safety.get_url", return_value="https://test.invalid"):
                self.assertEqual(
                    guard._key("/files/photo.jpg"), str(Path(directory) / "public/files/photo.jpg")
                )
                self.assertEqual(guard._key("/files/photo.jpg"), guard._key("public/files/photo.jpg"))

    def test_public_reference_query_includes_framework_and_disk_spellings(self):
        self.manager.s3_enabled = False
        with (
            patch("suite.drive.utils.storage_safety.get_url", return_value="https://test.invalid"),
            patch.object(frappe.db, "sql", return_value=[]) as query,
        ):
            list(self.guard._references("/files/photo.jpg", False))
        values = query.call_args_list[0].args[1]
        self.assertIn("/files/photo.jpg", values)
        self.assertIn("public/files/photo.jpg", values)
