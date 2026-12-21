"""Index exceptional legacy URL spellings without rewriting their values."""

import re

import frappe

ANOMALY_COLUMN = "suite_drive_url_anomaly"
ANOMALY_INDEX = "suite_drive_url_anomaly"
ANOMALY_PATTERNS = ("%/./%", "%/../%", "%//%", "%/.", "%/..")


def ensure_index():
    if frappe.db.db_type != "mariadb":
        raise NotImplementedError("Legacy Drive path guards currently require MariaDB.")
    columns = frappe.db.sql("SHOW COLUMNS FROM `tabFile` WHERE `Field` = %s", (ANOMALY_COLUMN,), as_dict=True)
    if not columns:
        frappe.db.sql_ddl(
            """
            ALTER TABLE `tabFile` ADD COLUMN `suite_drive_url_anomaly` TINYINT
            GENERATED ALWAYS AS (
                CASE WHEN file_url LIKE '%/./%' OR file_url LIKE '%/../%'
                    OR file_url LIKE '%//%' OR file_url LIKE '%/.'
                    OR file_url LIKE '%/..' THEN 1 ELSE 0 END
            ) PERSISTENT
            """
        )
        frappe.client_cache.delete_value("table_columns::tabFile")
    elif "GENERATED" not in columns[0].get("Extra", ""):
        raise RuntimeError("The Drive URL index column exists but is not generated.")
    expression = frappe.db.sql(
        """
        SELECT GENERATION_EXPRESSION FROM information_schema.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'tabFile' AND COLUMN_NAME = %s
        """,
        (ANOMALY_COLUMN,),
    )[0][0]
    expected = "CASE WHEN " + " OR ".join(f"file_url LIKE '{value}'" for value in ANOMALY_PATTERNS)
    expected += " THEN 1 ELSE 0 END"
    if _normalize_expression(expression) != _normalize_expression(expected):
        raise RuntimeError("The Drive URL index column has an unexpected expression.")
    if not frappe.db.sql("SHOW INDEX FROM `tabFile` WHERE Key_name = %s", (ANOMALY_INDEX,)):
        frappe.db.add_index("File", [ANOMALY_COLUMN, "status", "name"], index_name=ANOMALY_INDEX)


def _normalize_expression(value):
    parts = re.split(r"('(?:''|[^'])*')", value)
    return "".join(
        part if index % 2 else re.sub(r"\s+|`|_utf8mb4", "", part).lower() for index, part in enumerate(parts)
    )
