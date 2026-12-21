import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import frappe

from suite.drive.utils.files import FileManager
from suite.drive.utils.storage_safety import StoragePathGuard
from suite.drive.webdav.copy import _Copier


class TestCopyStorageCleanup(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.manager = object.__new__(FileManager)
        self.manager.site_folder = Path(self.directory.name)
        self.manager.s3_enabled = False
        self.manager.flat = False
        self.manager.delete_thumbnail = Mock()
        self.manager._copy_thumbnail = Mock()
        self.root = frappe._dict(name="copy-root", folder="home", file_url="private/files/copy/", is_folder=1)
        self.child = frappe._dict(
            name="copy-child",
            folder="copy-root",
            file_url="private/files/copy/customer.txt",
            is_folder=0,
        )
        self.path = self.manager.site_folder / "private/files/copy"
        self.path.mkdir(parents=True)
        self.blob = self.path / "customer.txt"
        self.blob.write_bytes(b"copied bytes")
        self.rows = [self.root, self.child]
        self.copier = _Copier(self.manager, "owner@example.test", recurse=True)
        self.copier.created_blobs = [self.root, self.child]
        self.patches = [
            patch.object(StoragePathGuard, "_references", side_effect=lambda *_: iter(self.rows)),
            patch("suite.drive.utils.storage_safety.get_url", return_value="https://test.invalid"),
            patch.object(frappe.db, "get_value", return_value=None),
        ]
        for boundary in self.patches:
            boundary.start()
            self.addCleanup(boundary.stop)

    def test_failed_copy_removes_its_files_and_empty_folder_before_database_rollback(self):
        self.copier.cleanup()
        self.assertFalse(self.blob.exists())
        self.assertFalse(self.path.exists())

    def test_failed_copy_keeps_bytes_that_an_external_row_uses(self):
        self.rows.append(
            frappe._dict(
                name="external",
                folder="other-root",
                file_url=self.child.file_url,
            )
        )
        self.copier.cleanup()
        self.assertTrue(self.blob.exists())
        self.assertEqual(self.blob.read_bytes(), b"copied bytes")
        self.assertTrue(self.path.is_dir())

    def test_empty_folder_cleanup_never_recursively_deletes_untracked_bytes(self):
        untracked = self.path / "untracked.txt"
        untracked.write_bytes(b"untracked customer data")
        self.copier.cleanup()
        self.assertFalse(self.blob.exists())
        self.assertTrue(untracked.exists())
        self.assertEqual(untracked.read_bytes(), b"untracked customer data")

    def test_copy_refuses_to_overwrite_a_target_used_by_another_record(self):
        source_path = self.path.parent / "source.txt"
        source_path.write_bytes(b"source bytes")
        source = frappe._dict(name="source", file_url="private/files/source.txt")
        self.rows.append(
            frappe._dict(
                name="external",
                folder="other-root",
                file_url=self.child.file_url,
            )
        )
        with self.assertRaises(frappe.ValidationError):
            self.manager.copy_file(source, self.child)
        self.assertEqual(source_path.read_bytes(), b"source bytes")
        self.assertEqual(self.blob.read_bytes(), b"copied bytes")
