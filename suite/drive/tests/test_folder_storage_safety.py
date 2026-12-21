import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import frappe

from suite.drive.utils.files import FileManager
from suite.drive.utils.storage_safety import StoragePathGuard, validate_new_folder


class TestFolderStorageSafety(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        directory = self.stack.enter_context(TemporaryDirectory())
        self.manager = object.__new__(FileManager)
        self.manager.site_folder = Path(directory)
        self.manager.s3_enabled = False
        self.manager.flat = False
        self.manager.bucket = "test-bucket"
        self.manager.conn = Mock()
        self.entity = frappe._dict(
            name="folder-a",
            folder="home",
            file_name="shared",
            is_folder=1,
            file_url="private/files/shared/",
            mime_type="folder",
            status="Active",
        )
        self.source = self.manager.site_folder / "private/files/shared"
        self.source.mkdir(parents=True)
        (self.source / "customer.txt").write_bytes(b"customer original")
        self.references = []
        self.stack.enter_context(
            patch.object(StoragePathGuard, "_references", side_effect=lambda *_args: iter(self.references))
        )
        self.stack.enter_context(
            patch("suite.drive.utils.storage_safety.get_url", return_value="https://test.invalid")
        )
        self.stack.enter_context(
            patch("suite.drive.utils.files.get_root_folder", return_value={"file_url": "private/files/"})
        )
        self.stack.enter_context(patch.object(self.manager, "delete_thumbnail"))
        self.stack.enter_context(
            patch.object(
                frappe.db,
                "get_value",
                side_effect=lambda _dt, name, *_args, **_kw: (
                    {"own-child": "folder-a", "external-parent": "other-root"}.get(name)
                    if isinstance(name, str)
                    else None
                ),
            )
        )

    def alias(self, **values):
        return frappe._dict(
            {"name": "folder-b", "folder": "other-root", "file_url": "/private/files/shared/", **values}
        )

    def assert_original(self):
        self.assertEqual((self.source / "customer.txt").read_bytes(), b"customer original")

    def test_trash_refuses_a_second_folder_at_the_same_path(self):
        self.references = [self.alias()]
        with self.assertRaises(frappe.ValidationError):
            self.manager.move_to_trash(self.entity)
        self.assert_original()
        self.assertFalse((self.manager.site_folder / "private/files/.trash/folder-a").exists())

    def test_move_refuses_a_shared_folder_before_disk_changes(self):
        self.references = [self.alias()]
        with self.assertRaises(frappe.ValidationError):
            self.manager.move(self.entity, "private/files/renamed/")
        self.assert_original()
        self.assertFalse((self.source.parent / "renamed").exists())

    def test_rename_refuses_shared_bytes(self):
        self.references = [self.alias()]
        self.entity.parent_path = "private/files"
        self.entity.file_name = "renamed"
        with self.assertRaises(frappe.ValidationError):
            self.manager.rename(self.entity)
        self.assert_original()

    def test_external_reference_to_a_descendant_blocks_the_whole_folder(self):
        self.references = [self.alias(name="external-file", file_url="private/files/shared/customer.txt")]
        with self.assertRaises(frappe.ValidationError):
            self.manager.move_to_trash(self.entity)
        self.assert_original()

    def test_own_descendants_do_not_block_folder_move(self):
        self.references = [
            self.alias(name="child", folder="folder-a", file_url="private/files/shared/customer.txt")
        ]
        self.manager.move(self.entity, "private/files/renamed/")
        self.assertFalse(self.source.exists())
        self.assertEqual((self.source.parent / "renamed/customer.txt").read_bytes(), b"customer original")

    def test_nested_own_descendants_are_allowed(self):
        self.references = [
            self.alias(name="child", folder="own-child", file_url="private/files/shared/nested/customer.txt")
        ]
        StoragePathGuard(self.manager).check(self.entity)

    def test_similar_prefix_does_not_block(self):
        self.references = [self.alias(file_url="private/files/shared-other/customer.txt")]
        self.manager.move_to_trash(self.entity)
        self.assertFalse(self.source.exists())

    def test_normalizable_alias_is_not_treated_as_a_different_disk_path(self):
        self.references = [self.alias(file_url="/private/files/./shared//")]
        with self.assertRaises(frappe.ValidationError):
            self.manager.move_to_trash(self.entity)
        self.assert_original()

    def test_same_site_full_url_alias_is_protected(self):
        self.references = [self.alias(file_url="https://test.invalid/private/files/shared/")]
        with self.assertRaises(frappe.ValidationError):
            self.manager.move_to_trash(self.entity)
        self.assert_original()

    def test_unrelated_remote_url_does_not_block_disk_operations(self):
        self.references = [self.alias(file_url="https://elsewhere.invalid/private/files/shared/")]
        self.manager.move_to_trash(self.entity)
        self.assertFalse(self.source.exists())

    def test_case_distinct_disk_path_does_not_block(self):
        self.references = [self.alias(file_url="private/files/Shared/")]
        self.manager.move_to_trash(self.entity)
        self.assertFalse(self.source.exists())

    def test_directory_delete_keeps_external_descendant_bytes(self):
        self.references = [self.alias(name="external-file", file_url="private/files/shared/customer.txt")]
        with self.assertRaises(frappe.ValidationError):
            self.manager.delete_file(self.entity)
        self.assert_original()
        self.manager.delete_thumbnail.assert_not_called()

    def test_delete_does_not_remove_bytes_with_active_children(self):
        self.references = [
            self.alias(name="child", folder="folder-a", file_url="private/files/shared/customer.txt")
        ]
        with self.assertRaises(frappe.ValidationError):
            self.manager.delete_file(self.entity)
        self.assert_original()

    def test_unreferenced_directory_can_be_deleted(self):
        self.manager.delete_file(self.entity)
        self.assertFalse(self.source.exists())
        self.manager.delete_thumbnail.assert_called_once_with("folder-a")

    def test_move_does_not_nest_inside_an_existing_destination(self):
        destination = self.source.parent / "existing"
        destination.mkdir()
        (destination / "keep.txt").write_bytes(b"keep")
        with self.assertRaises(frappe.ValidationError):
            self.manager.move(self.entity, "private/files/existing/")
        self.assert_original()
        self.assertEqual((destination / "keep.txt").read_bytes(), b"keep")
        self.assertFalse((destination / "shared").exists())

    def test_create_does_not_adopt_an_existing_directory(self):
        self.entity.parent_path = "private/files"
        with self.assertRaises(frappe.ValidationError):
            self.manager.create_folder(self.entity)
        self.assert_original()

    def test_flat_trash_does_not_touch_storage(self):
        self.manager.flat = True
        self.references = [self.alias()]
        self.manager.move_to_trash(self.entity)
        self.assert_original()

    def test_s3_shared_source_is_refused_before_copy_or_delete(self):
        self.manager.s3_enabled = True
        self.references = [self.alias(file_url="private/files/shared/")]
        with self.assertRaises(frappe.ValidationError):
            self.manager.move_to_trash(self.entity)
        self.manager.conn.copy_object.assert_not_called()
        self.manager.conn.delete_object.assert_not_called()

    def test_shared_single_file_cannot_be_trashed(self):
        self.entity.is_folder = 0
        self.entity.file_url = "private/files/shared/customer.txt"
        self.references = [self.alias(file_url="/private/files/shared/customer.txt")]
        with self.assertRaises(frappe.ValidationError):
            self.manager.move_to_trash(self.entity)
        self.assert_original()

    def test_trash_then_restore_preserves_an_ordinary_folder(self):
        self.references = [
            self.alias(name="child", folder="folder-a", file_url="private/files/shared/customer.txt")
        ]
        self.manager.move_to_trash(self.entity)
        self.assertFalse(self.source.exists())
        self.manager.restore(self.entity)
        self.assert_original()

    def test_restore_does_not_overwrite_a_new_folder(self):
        self.manager.move_to_trash(self.entity)
        self.source.mkdir()
        (self.source / "new.txt").write_bytes(b"new")
        with self.assertRaises(frappe.ValidationError):
            self.manager.restore(self.entity)
        trash = self.manager.site_folder / "private/files/.trash/folder-a"
        self.assertEqual((trash / "customer.txt").read_bytes(), b"customer original")
        self.assertEqual((self.source / "new.txt").read_bytes(), b"new")

    def test_trash_delete_keeps_an_active_reference_inside_the_trash_path(self):
        trash = self.manager.site_folder / "private/files/.trash/folder-a"
        trash.parent.mkdir()
        self.source.rename(trash)
        self.references = [self.alias(file_url="private/files/.trash/folder-a/customer.txt")]
        with self.assertRaises(frappe.ValidationError):
            self.manager.delete_from_trash(self.entity)
        self.assertEqual((trash / "customer.txt").read_bytes(), b"customer original")


class TestFolderNamespace(unittest.TestCase):
    def test_duplicate_is_refused_after_parent_and_current_sibling_reads(self):
        doc = frappe._dict(is_folder=1, folder="parent", file_name="same", status="Active")
        with (
            patch.object(frappe.db, "get_value", return_value="parent") as read,
            patch.object(frappe.db, "sql", return_value=[("winner",)]) as siblings,
            self.assertRaises(frappe.ValidationError),
        ):
            validate_new_folder(doc)
        self.assertEqual(read.call_args_list[0].args, ("File", "parent", "name"))
        self.assertTrue(read.call_args_list[0].kwargs["for_update"])
        self.assertIn("FOR UPDATE", siblings.call_args.args[0])

    def test_an_empty_namespace_accepts_a_folder(self):
        doc = frappe._dict(is_folder=1, folder="parent", file_name="new", status="Active")
        with (
            patch.object(frappe.db, "get_value", side_effect=["parent", None]),
            patch.object(frappe.db, "sql", return_value=[]),
        ):
            validate_new_folder(doc)

    def test_a_shared_physical_parent_refuses_new_children(self):
        doc = frappe._dict(is_folder=1, folder="parent", file_name="new", status="Active")
        with (
            patch.object(frappe.db, "get_value", side_effect=["parent", "private/files/shared/"]),
            patch.object(frappe.db, "sql", return_value=[]),
            patch("suite.drive.utils.storage_safety.files_using_stored_file", return_value=["alias"]),
            self.assertRaises(frappe.ValidationError),
        ):
            validate_new_folder(doc)

    def test_a_missing_parent_is_refused(self):
        doc = frappe._dict(is_folder=1, folder="missing", file_name="new")
        with (
            patch.object(frappe.db, "get_value", return_value=None),
            self.assertRaises(frappe.DoesNotExistError),
        ):
            validate_new_folder(doc)

    def test_nonfolder_inserts_are_not_changed(self):
        with patch.object(frappe.db, "get_value") as read:
            validate_new_folder(frappe._dict(is_folder=0, folder="parent"))
        read.assert_not_called()

    def test_filter_shaped_parent_is_refused_before_any_database_lookup(self):
        doc = frappe._dict(is_folder=1, folder=["!=", ""], file_name="new")
        with (
            patch.object(frappe.db, "get_value") as read,
            self.assertRaises(frappe.ValidationError),
        ):
            validate_new_folder(doc)
        read.assert_not_called()
