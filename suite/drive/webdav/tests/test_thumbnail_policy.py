import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import frappe

from suite.drive.utils.files import FileManager
from suite.drive.webdav import put


class TestWebDAVThumbnailPolicy(unittest.TestCase):
    def setUp(self):
        self.commit = []
        self.rollback = []
        self.callbacks = patch.multiple(frappe.db, after_commit=Mock(), after_rollback=Mock())
        self.callbacks.start()
        self.addCleanup(self.callbacks.stop)
        frappe.db.after_commit.add.side_effect = self.commit.append
        frappe.db.after_rollback.add.side_effect = self.rollback.append
        enqueue = patch.object(frappe, "enqueue")
        self.enqueue = enqueue.start()
        self.addCleanup(enqueue.stop)

    def manager(self, directory, s3):
        manager = object.__new__(FileManager)
        manager.s3_enabled = s3
        manager.site_folder = Path(directory)
        manager.bucket = "test-bucket"
        manager.conn = Mock()
        manager.get_root_storage_key = Mock(return_value="files")
        return manager

    def test_new_put_passes_original_filename_into_thumbnail_policy(self):
        manager = Mock(s3_enabled=False)
        created = frappe._dict(
            name="file-id",
            file_name="Türkçe çizim.DWG",
            file_url="private/files/opaque-key",
            db_set=Mock(),
        )
        ctx = frappe._dict(manager=manager, segments=["Home", created.file_name])
        resolved = frappe._dict(parent=frappe._dict(name="parent-id"))
        with (
            patch.object(put.pathmap, "validate_dav_name"),
            patch.object(put, "_run_upload_validators"),
            patch.object(put, "personal_storage_owner", return_value=None),
            patch.object(put, "validate_quota"),
            patch.object(put, "_detect_mime", return_value="image/vnd.dwg"),
            patch.object(put, "create_drive_file", return_value=created),
            patch.object(put, "_Compensation"),
            patch.object(put, "_stage_disk_swap") as stage,
            patch.object(put, "_client_mtime_datetime", return_value=None),
            patch.object(put, "_bump_folder_size"),
            patch.object(put, "_response"),
        ):
            put._create(ctx, resolved, Path("extensionless-upload"), 10, "checksum")
        blob = stage.call_args.args[3]
        self.assertEqual(blob.file_name, "Türkçe çizim.DWG")
        self.assertEqual(blob.mime_type, "image/vnd.dwg")
        self.assertTrue(FileManager.can_create_thumbnail(None, blob))

    def test_local_new_and_replace_put_keep_cad_bytes_and_request_thumbnail(self):
        for replace in (False, True):
            with self.subTest(replace=replace), TemporaryDirectory() as directory:
                manager = self.manager(directory, False)
                (Path(directory) / "files").mkdir()
                scratch = Path(directory) / "extensionless-upload"
                scratch.write_bytes(b"new CAD bytes")
                target = Path(directory) / "files/plan.DWG"
                if replace:
                    target.write_bytes(b"previous CAD bytes")
                doc = frappe._dict(
                    name="file-id", file_name="plan.DWG", file_url="files/plan.DWG", mime_type="image/vnd.dwg"
                )
                compensation = Mock(stamped=doc)
                manager.get_local_path = Mock(return_value=target)
                with patch.object(put, "_swap_state", return_value=doc), patch.object(frappe.db, "commit"):
                    put._stage_disk_swap(scratch, compensation, manager, doc, expects_existing=replace)
                    self.commit.pop()()
                self.assertEqual(target.read_bytes(), b"new CAD bytes")
                self.assertFalse(scratch.exists())
                self.assertEqual(list((Path(directory) / "files/.putpending").iterdir()), [])
                self.enqueue.assert_called_once()
                self.assertEqual(self.enqueue.call_args.kwargs["file_path"], str(target))
                self.enqueue.reset_mock()
                compensation.run.assert_not_called()
                self.rollback.clear()

    def test_s3_new_and_replace_put_stage_only_embedded_previews_and_preserve_generation(self):
        for replace in (None, "previous-generation"):
            for filename in ("plan.dwg", "plan.DXF", "design.CDR"):
                with self.subTest(replace=replace, filename=filename), TemporaryDirectory() as directory:
                    manager = self.manager(directory, True)
                    objects = {"previous-generation": b"old CAD bytes"}
                    manager.conn.upload_file.side_effect = lambda path, _bucket, key: objects.update(
                        {key: Path(path).read_bytes()}
                    )
                    manager.conn.delete_object.side_effect = lambda **kwargs: objects.pop(kwargs["Key"], None)
                    scratch = Path(directory) / "extensionless-upload"
                    scratch.write_bytes(b"new CAD bytes")
                    doc = frappe._dict(
                        name="file-id",
                        file_name=filename,
                        file_url="opaque-generation",
                        mime_type="image/vnd.dwg",
                    )
                    key = put._stage_s3_generation(manager, doc, scratch, "stored-key", replaces=replace)
                    staged = filename != "plan.DXF"
                    source = scratch.with_name(scratch.name + ".thumbsrc") if staged else scratch
                    self.assertEqual(source.read_bytes(), b"new CAD bytes")
                    self.commit.pop()()
                    self.assertEqual(objects[key], b"new CAD bytes")
                    if replace:
                        self.assertNotIn(replace, objects)
                    else:
                        self.assertEqual(objects["previous-generation"], b"old CAD bytes")
                    self.assertEqual(self.enqueue.call_count, int(staged))
                    self.enqueue.reset_mock()
                    self.rollback.clear()

    def test_s3_rollback_discards_only_the_uncommitted_generation(self):
        with TemporaryDirectory() as directory:
            manager = self.manager(directory, True)
            scratch = Path(directory) / "upload"
            scratch.write_bytes(b"new CAD bytes")
            doc = frappe._dict(name="file-id", file_name="plan.dxf", mime_type="image/vnd.dxf")
            objects = {"previous-generation": b"old CAD bytes"}
            manager.conn.upload_file.side_effect = lambda path, _bucket, key: objects.update(
                {key: Path(path).read_bytes()}
            )
            manager.conn.delete_object.side_effect = lambda **kwargs: objects.pop(kwargs["Key"], None)
            key = put._stage_s3_generation(
                manager, doc, scratch, "stored-key", replaces="previous-generation"
            )
            self.rollback.pop()()
            self.assertNotIn(key, objects)
            self.assertEqual(objects["previous-generation"], b"old CAD bytes")
            self.assertTrue(scratch.is_file())
            self.assertEqual(scratch.read_bytes(), b"new CAD bytes")
            self.enqueue.assert_not_called()

    def test_supported_s3_image_enqueue_failure_still_cleans_thumbnail_scratch(self):
        with TemporaryDirectory() as directory:
            manager = self.manager(directory, True)
            scratch = Path(directory) / "upload"
            scratch.write_bytes(b"JPEG payload")
            doc = frappe._dict(name="file-id", file_name="photo.jpg", mime_type="image/jpeg")
            objects = {}
            manager.conn.upload_file.side_effect = lambda path, _bucket, key: objects.update(
                {key: Path(path).read_bytes()}
            )
            self.enqueue.side_effect = RuntimeError("queue unavailable")
            key = put._stage_s3_generation(manager, doc, scratch, "stored-key", replaces=None)
            thumbnail_source = scratch.with_name(scratch.name + ".thumbsrc")
            self.assertTrue(thumbnail_source.is_file())
            self.assertFalse(scratch.exists())
            with patch.object(frappe, "log_error") as log:
                self.commit.pop()()
            self.assertFalse(thumbnail_source.exists())
            self.assertEqual(objects[key], b"JPEG payload")
            log.assert_called_once()
