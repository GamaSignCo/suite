"""Refuse ambiguous legacy path mutations instead of moving another row's bytes."""

import frappe
from frappe.utils import get_url

from suite.drive.utils import STATUS_ACTIVE
from suite.drive.utils.files import file_url_spellings, files_using_stored_file, storage_key
from suite.drive.utils.storage_url_index import ANOMALY_COLUMN, ANOMALY_INDEX


def lock_folder_namespace(parent):
    """Hold the parent until the caller's transaction ends."""
    if not isinstance(parent, str) or not parent:
        frappe.throw("A parent folder name is required.", frappe.ValidationError)
    if not frappe.db.get_value("File", parent, "name", for_update=True):
        frappe.throw("The parent folder no longer exists.", frappe.DoesNotExistError)


def validate_new_folder(doc):
    if not doc.is_folder or not doc.folder or (doc.status and doc.status != STATUS_ACTIVE):
        return
    validate_folder_name(doc.folder, doc.file_name, exclude=doc.name)


def validate_folder_name(parent, title, *, exclude=None):
    lock_folder_namespace(parent)
    # A locking read sees the winner even if this transaction already read a snapshot.
    # MariaDB's default collation merges case and accents. Disk and S3 names do not.
    sibling = frappe.db.sql(
        """
        SELECT name FROM `tabFile`
        WHERE folder = %s AND BINARY file_name = BINARY %s AND status = %s AND name != %s
        LIMIT 1 FOR UPDATE
        """,
        (parent, title, STATUS_ACTIVE, exclude or ""),
    )
    if sibling:
        frappe.throw("An active item with this name already exists.", frappe.ValidationError)
    parent_url = frappe.db.get_value("File", parent, "file_url", for_update=True)
    if parent_url and files_using_stored_file(parent_url, status=STATUS_ACTIVE, name=("!=", parent)):
        frappe.throw(
            "The parent storage path is shared by duplicate Drive records. "
            "Ask an administrator to repair them first.",
            frappe.ValidationError,
        )


class StoragePathGuard:
    def __init__(self, manager):
        self.manager = manager

    def has_other_file_reference(self, entity):
        """Detect a shared blob before removing only an attachment reference."""
        if entity.get("is_folder") or not entity.file_url:
            return False
        source = self._key(entity.file_url)
        if source is None:
            return False
        for row in self._references(entity.file_url, False):
            if row.name == entity.get("name"):
                continue
            try:
                if self._key(row.file_url) == source:
                    return True
            except frappe.ValidationError:
                continue
        return False

    def check(self, entity, *, destination=None, deleting=False):
        if not entity.file_url and destination is None:
            return
        source = self._key(entity.file_url) if entity.file_url else None
        target = self._key(destination) if destination is not None else source
        if target is None:
            frappe.throw("This URL does not identify a Drive storage path.", frappe.ValidationError)
        folder = bool(entity.get("is_folder"))
        parents = {}
        for row in self._references(destination if destination is not None else entity.file_url, folder):
            try:
                key = self._key(row.file_url)
            except frappe.ValidationError:
                continue
            if key is None:
                continue
            if key != target and not (folder and key.startswith(target.rstrip("/") + "/")):
                continue
            if row.name == entity.get("name"):
                continue
            if not deleting and folder and self._belongs_to(row, entity, parents):
                continue
            frappe.throw(
                "This storage path is used by another active Drive item. "
                "Ask an administrator to repair the duplicate records before changing it.",
                frappe.ValidationError,
            )

    def _key(self, url):
        url = str(url)
        site_url = get_url()
        if url.startswith(site_url + "/"):
            url = url[len(site_url) :]
        elif url.startswith(("https://", "http://")):
            return None
        if not self.manager.s3_enabled:
            key = storage_key(url)
            if key.startswith("files/"):
                key = "public/" + key
            return str(self.manager.get_local_path(key)).rstrip("/")
        return storage_key(url).rstrip("/")

    def _references(self, url, folder):
        spellings = set(file_url_spellings(str(url).rstrip("/")))
        if not self.manager.s3_enabled:
            local_url = str(url)
            site_url = get_url()
            if local_url.startswith(site_url + "/"):
                local_url = local_url[len(site_url) :]
            key = storage_key(local_url.rstrip("/"))
            if key.startswith("files/"):
                spellings.update(file_url_spellings("public/" + key))
            elif key.startswith("public/files/"):
                spellings.update(file_url_spellings(key.removeprefix("public/")))
        if folder:
            spellings |= {value + "/" for value in spellings}
        spellings |= {get_url() + value for value in spellings if value.startswith("/")}
        conditions, values = [], []
        for spelling in sorted(spellings):
            conditions.append("file_url = %s")
            values.append(spelling)
            if folder:
                conditions.append("file_url LIKE %s")
                prefix = spelling.rstrip("/") + "/"
                values.append(prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
        if not conditions:
            return
        yield from self._candidate_pages("file_url_index", " OR ".join(conditions), values)
        if not self.manager.s3_enabled:
            yield from self._candidate_pages(ANOMALY_INDEX, f"`{ANOMALY_COLUMN}` = 1", [])

    def _candidate_pages(self, index, condition, values):
        after = ""
        while True:
            rows = frappe.db.sql(
                f"""
                SELECT name, folder, file_url FROM `tabFile` FORCE INDEX (`{index}`)
                WHERE status = %s AND COALESCE(file_type, '') != 'Link'
                  AND name > %s AND ({condition})
                ORDER BY name LIMIT 500
                """,
                [STATUS_ACTIVE, after, *values],
                as_dict=True,
            )
            yield from rows
            if len(rows) < 500:
                return
            after = rows[-1].name

    def _belongs_to(self, row, entity, parents):
        parent, seen = row.folder, set()
        while parent and parent not in seen:
            if parent == entity.get("name"):
                return True
            seen.add(parent)
            if parent not in parents:
                parents[parent] = frappe.db.get_value("File", parent, "folder")
            parent = parents[parent]
        return False
