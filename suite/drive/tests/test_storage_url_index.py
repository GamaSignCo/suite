import unittest
from unittest.mock import patch

import frappe

from suite.drive.utils.storage_url_index import ANOMALY_PATTERNS, ensure_index


class TestStorageURLIndex(unittest.TestCase):
    def test_non_mariadb_target_is_refused_without_schema_changes(self):
        with (
            patch.object(frappe.db, "db_type", "postgres"),
            patch.object(frappe.db, "sql_ddl") as ddl,
            self.assertRaises(NotImplementedError),
        ):
            ensure_index()
        ddl.assert_not_called()

    def test_an_unrelated_plain_column_is_not_replaced(self):
        with (
            patch.object(frappe.db, "db_type", "mariadb"),
            patch.object(frappe.db, "sql", return_value=[{"Extra": ""}]),
            patch.object(frappe.db, "sql_ddl") as ddl,
            self.assertRaises(RuntimeError),
        ):
            ensure_index()
        ddl.assert_not_called()

    def test_a_different_generated_expression_is_refused(self):
        wrong = (
            "CASE WHEN "
            + " OR ".join(f"file_url LIKE '{value.replace('/', ' /', 1)}'" for value in ANOMALY_PATTERNS)
            + " THEN 1 ELSE 0 END"
        )
        for expression in ("0", wrong):
            with (
                self.subTest(expression=expression),
                patch.object(frappe.db, "db_type", "mariadb"),
                patch.object(
                    frappe.db, "sql", side_effect=[[{"Extra": "STORED GENERATED"}], [(expression,)]]
                ),
                patch.object(frappe.db, "add_index") as add_index,
                self.assertRaises(RuntimeError),
            ):
                ensure_index()
            add_index.assert_not_called()

    def test_existing_verified_index_makes_reapplication_a_noop(self):
        expression = "CASE WHEN " + " OR ".join(f"file_url LIKE '{value}'" for value in ANOMALY_PATTERNS)
        expression += " THEN 1 ELSE 0 END"
        results = [[{"Extra": "STORED GENERATED"}], [(expression,)], [("existing-index",)]]
        with (
            patch.object(frappe.db, "db_type", "mariadb"),
            patch.object(frappe.db, "sql", side_effect=results * 2),
            patch.object(frappe.db, "sql_ddl") as ddl,
            patch.object(frappe.db, "add_index") as add_index,
        ):
            ensure_index()
            ensure_index()
        ddl.assert_not_called()
        add_index.assert_not_called()
