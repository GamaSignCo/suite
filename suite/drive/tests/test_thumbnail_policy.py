import struct
import unittest
import zipfile
from io import BytesIO
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe
from PIL import Image

from suite.drive.utils.files import FileManager, storage_key


class TestThumbnailPolicy(unittest.TestCase):
    def setUp(self):
        self.manager = object.__new__(FileManager)

    def test_cad_and_coreldraw_extensions_override_preview_mime(self):
        for filename in (
            "drawing.dwg",
            "drawing.DWG",
            "drawing.DxF",
            "drawing.dxf",
            "design.cdr",
            "design.CDR",
        ):
            for mime in ("image/vnd.dwg", "image/x-coreldraw", "application/pdf", "video/mp4"):
                with self.subTest(filename=filename, mime=mime):
                    doc = frappe._dict(file_name=filename, mime_type=mime)
                    self.assertEqual(self.manager.can_create_thumbnail(doc), not filename.lower().endswith(".dxf"))

    def test_original_name_wins_over_an_opaque_storage_key(self):
        doc = frappe._dict(
            file_name="Türkçe çizim son.DWG",
            file_url="private/files/file-id.0123456789ab.putgen",
            mime_type="image/vnd.dwg",
        )
        self.assertTrue(self.manager.can_create_thumbnail(doc))

    def test_missing_or_empty_name_falls_back_to_file_url(self):
        for doc in (
            SimpleNamespace(file_url="private/files/design.CDR", mime_type="image/x-coreldraw"),
            frappe._dict(file_name="", file_url="private/files/drawing.DXF", mime_type="image/vnd.dxf"),
        ):
            with self.subTest(doc=doc):
                self.assertEqual(self.manager.can_create_thumbnail(doc), doc.file_url.endswith(".CDR"))

    def test_only_the_final_filename_extension_is_excluded(self):
        for filename in ("drawing.dwg.bak", "design.cdr.png", "dxf", "report.pdf"):
            with self.subTest(filename=filename):
                self.assertTrue(
                    self.manager.can_create_thumbnail(frappe._dict(file_name=filename, mime_type="image/png"))
                )
        doc = frappe._dict(file_name="photo.png", file_url="legacy.dwg", mime_type="image/png")
        self.assertTrue(self.manager.can_create_thumbnail(doc))

    def test_existing_image_video_and_pdf_policy_is_preserved(self):
        cases = (
            ("photo.jpg", "image/jpeg"),
            ("photo.png", "image/png"),
            ("photo.webp", "image/webp"),
            ("animation.gif", "image/gif"),
            ("clip.mp4", "video/mp4"),
            ("paper.pdf", "application/pdf"),
            ("legacy", "image-custom"),
            ("legacy", "video-custom"),
        )
        for filename, mime in cases:
            with self.subTest(filename=filename, mime=mime):
                self.assertTrue(
                    self.manager.can_create_thumbnail(frappe._dict(file_name=filename, mime_type=mime))
                )

    def test_minimal_documents_and_non_preview_types_are_safe(self):
        for doc in (
            None,
            {},
            {"file_name": "photo.png", "mime_type": "image/png"},
            SimpleNamespace(),
            frappe._dict(),
            frappe._dict(file_name="photo.png", mime_type=None),
            frappe._dict(file_name="note.txt", mime_type="text/plain"),
            frappe._dict(file_name="drawing.dxf", mime_type="application/octet-stream"),
        ):
            with self.subTest(doc=doc):
                self.assertFalse(self.manager.can_create_thumbnail(doc))
        self.assertTrue(self.manager.can_create_thumbnail(SimpleNamespace(mime_type="image/jpeg")))

    def test_matching_a_document_does_not_change_its_metadata(self):
        doc = frappe._dict(
            file_name="plan.DWG",
            mime_type="image/vnd.dwg",
            file_url="private/files/plan.DWG",
            content_hash="unchanged",
        )
        original = dict(doc)
        self.assertTrue(self.manager.can_create_thumbnail(doc))
        self.assertEqual(dict(doc), original)


class TestDesignPreview(unittest.TestCase):
    def test_embedded_previews_and_missing_artwork_on_replace(self):
        with TemporaryDirectory() as directory:
            manager = object.__new__(FileManager)
            manager.site_folder = Path(directory)
            manager.s3_enabled = False
            manager.get_thumbnail_path = Mock(return_value=Path("id.thumbnail"))
            source = manager.site_folder / "opaque"
            target = manager.site_folder / "id.thumbnail"
            for suffix, data in self.samples():
                with self.subTest(suffix=suffix), (
                    patch("suite.drive.utils.files.DistributedLock", return_value=nullcontext())
                ):
                    source.write_bytes(data)
                    doc = frappe._dict(name="id", file_name="drawing" + suffix, mime_type=None)
                    manager.upload_thumbnail(doc, str(source))
                    self.assertEqual(source.read_bytes(), data)
                    with Image.open(target) as preview:
                        self.assertEqual(preview.format, "WEBP")
                        self.assertGreater(preview.convert("RGB").getpixel((0, 0))[0], 200)
                    source.write_bytes(b"replacement without preview")
                    with patch.object(frappe, "log_error") as log:
                        manager.upload_thumbnail(doc, str(source))
                        log.assert_not_called()
                    self.assertFalse(target.exists())
                    self.assertEqual(source.read_bytes(), b"replacement without preview")

    def samples(self):
        image = Image.new("RGB", (80, 40), "red")
        png = BytesIO()
        image.save(png, "PNG")
        cdr = BytesIO()
        with zipfile.ZipFile(cdr, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("previews/thumbnail.png", png.getvalue())
        yield ".CDR", cdr.getvalue()
        bmp = BytesIO()
        image.save(bmp, "BMP")
        for kind, data in ((2, bmp.getvalue()[14:]), (6, png.getvalue())):
            header = b"AC1024".ljust(13, b"\0") + struct.pack("<I", 448)
            marker = bytes.fromhex("1f256d07d43628289d57ca3f9d44102b")
            entry = struct.pack("<IBBII", len(data) + 10, 1, kind, 478, len(data))
            yield ".DWG", header.ljust(448, b"\0") + marker + entry + data
        header = struct.pack(">4sH6xHIIHH", b"8BPS", 1, 3, 2, 2, 8, 3)
        yield ".psd", header + bytes(14) + b"\xff" * 4 + bytes(8)

    def test_denied_preview_never_reads_storage(self):
        from suite.drive.api import files

        doc = frappe._dict(file_name="private.dwg", file_type="Unknown")
        with (
            patch.object(frappe, "get_cached_doc", return_value=doc),
            patch.object(files, "user_has_permission", return_value=False),
            patch.object(files, "FileManager") as storage,
        ):
            with self.assertRaises(frappe.PermissionError):
                files.get_thumbnail("private")
            storage.assert_not_called()


class TestThumbnailUpload(unittest.TestCase):
    def test_heif_preview_from_opaque_upload_preserves_original(self):
        import pillow_heif
        from PIL import Image

        with TemporaryDirectory() as directory:
            manager = object.__new__(FileManager)
            manager.s3_enabled = False
            manager.site_folder = Path(directory)
            manager.get_thumbnail_path = Mock(return_value=Path("preview.thumbnail"))
            source = manager.site_folder / "upload"
            pillow_heif.from_pillow(Image.new("RGB", (640, 320), "green")).save(str(source))
            before = source.read_bytes()
            for name, mime in (("phone.HEIC", "image/jpeg"), ("upload", "image/heif")):
                doc = frappe._dict(name="id", file_name=name, mime_type=mime)
                with patch("suite.drive.utils.files.DistributedLock", return_value=nullcontext()):
                    manager.upload_thumbnail(doc, str(source))
                preview = manager.site_folder / "preview.thumbnail"
                with Image.open(preview) as image:
                    self.assertEqual((image.format, image.size), ("WEBP", (512, 256)))
                    self.assertGreater(image.getpixel((200, 100))[1], 90)
                self.assertEqual(source.read_bytes(), before)
                preview.unlink()

    def test_copy_and_trash_restore_keep_cad_contents(self):
        for filename in ("plan.dwg", "plan.DXF", "design.CDR"):
            with self.subTest(filename=filename), TemporaryDirectory() as directory:
                manager = object.__new__(FileManager)
                manager.s3_enabled = False
                manager.flat = False
                manager.site_folder = Path(directory)
                manager.get_root_storage_key = Mock(return_value="files")
                manager.get_local_path = lambda url: Path(directory) / storage_key(url)
                manager.get_thumbnail_path = lambda name: Path(f"files/{name}.thumbnail")
                (Path(directory) / "files").mkdir()
                original = Path(directory) / "files" / filename
                original.write_bytes(b"original CAD bytes")
                source = frappe._dict(name="source-id", file_url=f"files/{filename}")
                target = frappe._dict(
                    name="copy-id",
                    file_name=filename,
                    mime_type="image/vnd.dwg",
                    file_url=f"files/copy-{filename}",
                )
                copied = manager.get_local_path(target.file_url)
                with patch.object(frappe, "enqueue") as enqueue:
                    manager.copy_file(source, target)
                    self.assertEqual(copied.read_bytes(), b"original CAD bytes")
                    manager.move_to_trash(target)
                    self.assertFalse(copied.exists())
                    manager.restore(target)
                self.assertEqual(original.read_bytes(), b"original CAD bytes")
                self.assertEqual(copied.read_bytes(), b"original CAD bytes")
                enqueue.assert_not_called()

    def test_local_upload_preserves_designs_and_skips_inline_dxf(self):
        for filename in ("plan.DWG", "plan.dxf", "design.CDR"):
            with self.subTest(filename=filename), TemporaryDirectory() as directory:
                manager = object.__new__(FileManager)
                manager.s3_enabled = False
                manager.site_folder = Path(directory)
                source = Path(directory) / "extensionless-upload"
                source.write_bytes(b"original CAD bytes")
                doc = frappe._dict(
                    file_name=filename, mime_type="image/vnd.dwg", file_url=f"files/{filename}"
                )
                target = Path(directory) / doc.file_url
                target.parent.mkdir()
                with patch.object(frappe, "enqueue") as enqueue:
                    manager.upload_file(source, doc)
                self.assertEqual(target.read_bytes(), b"original CAD bytes")
                self.assertFalse(source.exists())
                self.assertEqual(enqueue.call_count, int(filename != "plan.dxf"))

    def test_s3_upload_removes_only_the_uploaded_scratch_file(self):
        for filename in ("plan.dwg", "plan.DXF", "design.cdr"):
            with self.subTest(filename=filename), TemporaryDirectory() as directory:
                manager = object.__new__(FileManager)
                manager.s3_enabled = True
                manager.bucket = "test-bucket"
                manager.conn = Mock()
                objects = {}
                manager.conn.upload_file.side_effect = lambda path, _bucket, key: objects.update(
                    {key: Path(path).read_bytes()}
                )
                source = Path(directory) / "extensionless-upload"
                source.write_bytes(b"original CAD bytes")
                preserved = Path(directory) / "existing-original"
                preserved.write_bytes(b"previous original")
                doc = frappe._dict(
                    file_name=filename, mime_type="image/vnd.dwg", file_url=f"/private/files/{filename}"
                )
                manager.site_folder = Path(directory)
                manager.get_thumbnail_path = Mock(return_value=Path("id.thumbnail"))
                doc.name = "id"
                with (
                    patch.object(frappe, "enqueue", side_effect=lambda fn, **kw: fn(kw["file"], kw["file_path"])) as enqueue,
                    patch("suite.drive.utils.files.DistributedLock", return_value=nullcontext()),
                ):
                    manager.upload_file(source, doc)
                self.assertEqual(objects[filename], b"original CAD bytes")
                self.assertEqual(preserved.read_bytes(), b"previous original")
                self.assertFalse(source.exists())
                self.assertEqual(enqueue.call_count, int(filename != "plan.DXF"))

    def test_supported_images_still_enqueue_on_both_storage_backends(self):
        for s3 in (False, True):
            with self.subTest(s3=s3), TemporaryDirectory() as directory:
                manager = object.__new__(FileManager)
                manager.s3_enabled = s3
                manager.site_folder = Path(directory)
                manager.bucket = "test-bucket"
                manager.conn = Mock()
                source = Path(directory) / "upload"
                source.write_bytes(b"image payload")
                (Path(directory) / "files").mkdir()
                doc = frappe._dict(file_name="photo.jpg", mime_type="image/jpeg", file_url="files/photo.jpg")
                with patch.object(frappe, "enqueue") as enqueue:
                    manager.upload_file(source, doc)
                self.assertEqual(enqueue.call_count, 1)
                self.assertIs(enqueue.call_args.kwargs["file"], doc)
                self.assertEqual(enqueue.call_args.args[0], manager.upload_thumbnail)

    def test_corrupt_supported_image_still_logs_a_failure_without_deleting_original(self):
        with TemporaryDirectory() as directory:
            manager = object.__new__(FileManager)
            manager.s3_enabled = False
            manager.site_folder = Path(directory)
            manager.get_thumbnail_path = Mock(return_value=Path("preview.thumbnail"))
            source = Path(directory) / "corrupt.png"
            source.write_bytes(b"not a PNG")
            doc = frappe._dict(name="image-id", file_name="corrupt.png", mime_type="image/png")
            error = OSError("cannot identify image file")
            with (
                patch("suite.drive.utils.files.DistributedLock", return_value=nullcontext()),
                patch("suite.drive.utils.files.Image.open", side_effect=error),
                patch.object(frappe, "log_error") as log,
            ):
                manager.upload_thumbnail(doc, str(source))
            log.assert_called_once_with("Thumbnail failed", error)
            self.assertEqual(source.read_bytes(), b"not a PNG")
