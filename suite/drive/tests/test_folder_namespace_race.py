"""Run only on a disposable Suite site: these tests commit independent connections."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

import frappe
from frappe.tests import IntegrationTestCase

from suite.drive.api.files import create_folder, ensure_path, remove_or_restore
from suite.drive.utils import get_user_folder
from suite.drive.utils.files import FileManager
from suite.tests.utils import ensure_user

OWNER = "drive-folder-race-owner@example.test"
OTHER = "drive-folder-race-other@example.test"


class TestFolderNamespaceRace(IntegrationTestCase):
    def setUp(self):
        super().setUp()
        frappe.set_user("Administrator")
        ensure_user(OWNER)
        ensure_user(OTHER)
        self.manager = FileManager()
        if self.manager.s3_enabled or self.manager.flat:
            self.skipTest("Requires a disposable non-flat local-storage site")
        self.assertTrue(
            frappe.db.sql("SHOW INDEX FROM `tabFile` WHERE Column_name = 'folder' AND Seq_in_index = 1"),
            "The existing index_file_folder patch must have run before concurrency acceptance",
        )
        frappe.set_user(OWNER)
        self.home = get_user_folder(OWNER).name
        self.sandbox = create_folder(f"folder-race-{uuid4().hex}", self.home)
        self.path = self.manager.get_local_path(self.sandbox.file_url)
        frappe.db.commit()

    def tearDown(self):
        frappe.db.rollback()
        if hasattr(self, "sandbox"):
            frappe.set_user("Administrator")
            # Only this test's unique sandbox, never a user's home.
            for name in frappe.get_all("File", filters={"folder": self.sandbox.name}, pluck="name"):
                frappe.delete_doc("File", name, ignore_permissions=True)
            frappe.delete_doc("File", self.sandbox.name, ignore_permissions=True)
            frappe.db.commit()
            if self.path.exists():
                for child in self.path.iterdir():
                    child.rmdir()
                self.path.rmdir()
        frappe.set_user("Administrator")
        super().tearDown()

    def race(self, operation):
        site = frappe.local.site
        sites_path = frappe.local.sites_path
        barrier = Barrier(2)

        def attempt():
            frappe.init(site, sites_path=sites_path, force=True)
            frappe.connect()
            frappe.set_user(OWNER)
            frappe.flags.mute_drive_activity_log = True
            try:
                # Establish an old repeatable-read view before either writer starts.
                frappe.db.sql("SELECT COUNT(*) FROM `tabFile`")
                connection_id = frappe.db.sql("SELECT CONNECTION_ID()")[0][0]
                barrier.wait(timeout=15)
                for retry in range(3):
                    try:
                        result = operation()
                        frappe.db.commit()
                        return connection_id, "created", result, retry
                    except frappe.QueryDeadlockError:
                        # Only the transaction owner may retry an old-snapshot conflict.
                        frappe.db.rollback()
                        if retry == 2:
                            raise
                    except frappe.ValidationError:
                        frappe.db.rollback()
                        return connection_id, "refused", None, retry
            finally:
                frappe.destroy()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(attempt) for _ in range(2)]
            results = [future.result(timeout=45) for future in futures]
        frappe.db.rollback()
        self.assertEqual(len({result[0] for result in results}), 2)
        print("FOLDER_RACE_RETRIES", [result[3] for result in results])
        return results

    def test_two_create_transactions_cannot_duplicate_folders_after_conflict_retry(self):
        parent = self.sandbox.name
        results = self.race(lambda: create_folder("same", parent).name)
        self.assertEqual(sorted(result[1] for result in results), ["created", "refused"])
        self.assertEqual(
            frappe.db.count("File", {"folder": parent, "file_name": "same", "status": "Active"}), 1
        )
        self.assertTrue((self.path / "same").is_dir())

    def test_two_ensure_path_transactions_return_one_folder_after_conflict_retry(self):
        parent = self.sandbox.name
        results = self.race(lambda: ensure_path("same/file.txt", parent))
        self.assertEqual([result[1] for result in results], ["created", "created"])
        self.assertEqual(len({result[2] for result in results}), 1)
        self.assertEqual(
            frappe.db.count("File", {"folder": parent, "file_name": "same", "status": "Active"}), 1
        )

    def test_unauthorized_user_cannot_create_a_folder(self):
        frappe.set_user(OTHER)
        with self.assertRaises(frappe.PermissionError):
            create_folder("denied", self.sandbox.name)
        self.assertFalse((self.path / "denied").exists())

    def test_case_distinct_names_remain_distinct_on_local_storage(self):
        first = create_folder("case", self.sandbox.name)
        second = create_folder("Case", self.sandbox.name)
        self.assertNotEqual(first.name, second.name)
        self.assertTrue((self.path / "case").is_dir())
        self.assertTrue((self.path / "Case").is_dir())

    def test_prefix_query_finds_an_external_descendant_reference(self):
        normal = self.sandbox.file_url.rstrip("/") + "/external.txt"
        for url in (normal, normal.replace("private/files/", "private/files/./", 1)):
            with self.subTest(url=url):
                row = frappe.get_doc(
                    {
                        "doctype": "File",
                        "file_name": "external.txt",
                        "folder": self.home,
                        "file_url": url,
                        "file_type": "Text",
                        "mime_type": "text/plain",
                        "is_private": 1,
                    }
                )
                row.flags.file_created = True
                row.insert(ignore_permissions=True)
                try:
                    with self.assertRaises(frappe.ValidationError):
                        self.sandbox.permanent_delete()
                    self.assertTrue(self.path.is_dir())
                    self.assertEqual(frappe.db.get_value("File", self.sandbox.name, "status"), "Active")
                finally:
                    # This reference has no bytes. Remove it by rollback, not physical purge.
                    frappe.db.rollback()

    def test_generated_flag_tracks_raw_url_changes_without_rewriting_metadata(self):
        name = "index-flag-" + frappe.generate_hash(length=10)
        frappe.db.sql(
            """
            INSERT INTO `tabFile` (name, file_name, folder, status, file_type, mime_type, is_private)
            VALUES (%s, 'index-flag.txt', %s, 'Active', 'Text', 'application/x-lab', 1)
            """,
            (name, self.home),
        )
        for url, expected in [
            ("private/files/normal.txt", 0),
            ("private/files/./normal.txt", 1),
            ("private/files//normal.txt", 1),
            ("private/files/normal/.", 1),
            ("private/files/normal.txt", 0),
        ]:
            frappe.db.sql("UPDATE `tabFile` SET file_url = %s WHERE name = %s", (url, name))
            row = frappe.db.sql(
                """
                SELECT file_url, file_name, mime_type, suite_drive_url_anomaly
                FROM `tabFile` WHERE name = %s
                """,
                (name,),
            )[0]
            self.assertEqual(tuple(row), (url, "index-flag.txt", "application/x-lab", expected))

    def test_recursive_delete_preserves_child_permission_overrides(self):
        child = create_folder("protected-child", self.sandbox.name)
        with (
            patch.object(self.sandbox, "get_children", return_value=[child]),
            patch.object(child, "permanent_delete", side_effect=frappe.PermissionError),
            self.assertRaises(frappe.PermissionError),
        ):
            self.sandbox.permanent_delete()
        self.assertEqual(frappe.db.get_value("File", child.name, "status"), "Active")
        self.assertEqual(frappe.db.get_value("File", self.sandbox.name, "status"), "Active")
        self.assertNotIn("drive_inside_trashed_directory", child.flags)
        self.assertTrue((self.path / "protected-child").is_dir())

    def test_purging_a_trashed_tree_keeps_new_bytes_at_its_reused_original_path(self):
        from suite.drive.webdav.tests.utils import write_file_fixture

        old_root = self.sandbox
        child = write_file_fixture(old_root.name, "reused.txt", b"old trash bytes")
        thumbnail = self.manager.site_folder / self.manager.get_thumbnail_path(child.name)
        thumbnail.parent.mkdir(parents=True, exist_ok=True)
        thumbnail.write_bytes(b"old thumbnail")
        remove_or_restore([old_root.name])
        old_root.reload()
        trash = self.manager.site_folder / self.manager.get_trash_path(old_root)
        self.assertEqual((trash / "reused.txt").read_bytes(), b"old trash bytes")
        # An external writer may reuse an unregistered original directory.
        self.path.mkdir()
        replacement = self.path / "reused.txt"
        replacement.write_bytes(b"new untracked bytes")
        frappe.db.commit()
        try:
            old_root.permanent_delete()
            frappe.db.commit()
            self.assertTrue(replacement.exists())
            self.assertEqual(replacement.read_bytes(), b"new untracked bytes")
            self.assertFalse(trash.exists())
            self.assertFalse(thumbnail.exists())
            self.assertEqual(frappe.db.get_value("File", child.name, "status"), "Removed")
        finally:
            replacement.unlink(missing_ok=True)
            thumbnail.unlink(missing_ok=True)

    def test_repeating_permanent_delete_keeps_new_untracked_bytes(self):
        from suite.drive.webdav.tests.utils import write_file_fixture

        doc = write_file_fixture(self.sandbox.name, "repeat.txt", b"old bytes")
        path = self.manager.get_local_path(doc.file_url)
        doc.permanent_delete()
        frappe.db.commit()
        path.write_bytes(b"new untracked bytes")
        try:
            doc.permanent_delete()
            frappe.db.commit()
            self.assertTrue(path.exists())
            self.assertEqual(path.read_bytes(), b"new untracked bytes")
        finally:
            path.unlink(missing_ok=True)

    def test_native_delete_of_removed_metadata_does_not_delete_reused_bytes(self):
        from suite.drive.webdav.tests.utils import write_file_fixture

        doc = write_file_fixture(self.sandbox.name, "removed.txt", b"old bytes")
        path = self.manager.get_local_path(doc.file_url)
        doc.permanent_delete()
        frappe.db.commit()
        path.write_bytes(b"new untracked bytes")
        try:
            frappe.delete_doc("File", doc.name, ignore_permissions=True)
            frappe.db.commit()
            self.assertTrue(path.exists())
            self.assertEqual(path.read_bytes(), b"new untracked bytes")
        finally:
            path.unlink(missing_ok=True)
