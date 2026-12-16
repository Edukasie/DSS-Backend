import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import create_app
from app.auth import create_token
from config import Config
from app.db import get_db_connection


class WorkflowSettingsApiTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        database_path = str(Path(self.temp_dir.name) / "dss-test.sqlite3")
        with patch.object(Config, "DATABASE_PATH", database_path):
            self.app = create_app()
        self.app.config.update(TESTING=True)
        self.client = self.app.test_client()

        with self.app.app_context():
            with get_db_connection() as conn:
                department_id = conn.execute(
                    "SELECT id FROM departments WHERE code='MTC'"
                ).fetchone()["id"]
                self.admin_id = self._create_user(
                    conn, department_id, "ADMIN", "admin-test"
                )
                self.employee_id = self._create_user(
                    conn, department_id, "EMPLOYEE", "employee-test"
                )
                self.manager_id = self._create_user(
                    conn, department_id, "MANAGER", "manager-test"
                )
                self.admin_token = self._token(conn, self.admin_id)
                self.employee_token = self._token(conn, self.employee_id)

    def tearDown(self):
        self.temp_dir.cleanup()

    @staticmethod
    def _create_user(conn, department_id, role, suffix):
        cursor = conn.execute(
            """
            INSERT INTO users(
                employee_id, full_name, username, password_hash,
                department_id, role, is_active
            ) VALUES(?,?,?,?,?,?,1)
            """,
            (
                f"TEST-{suffix}", f"Test {role}", suffix,
                "not-used-by-token-tests", department_id, role,
            ),
        )
        return cursor.lastrowid

    @staticmethod
    def _token(conn, user_id):
        user = conn.execute(
            """
            SELECT id, employee_id, full_name, username, email,
                   department_id, role, is_active
            FROM users WHERE id=?
            """,
            (user_id,),
        ).fetchone()
        return create_token(user)

    def _headers(self, token):
        return {"Authorization": f"Bearer {token}"}

    def _assign_global_manager(self):
        with self.app.app_context():
            with get_db_connection() as conn:
                conn.execute(
                    """
                    INSERT INTO ss_routing_assignments(
                        assignment_type, source_user_id, target_user_id,
                        department_id, is_active
                    ) VALUES('GLOBAL_MANAGER', NULL, ?, NULL, 1)
                    """,
                    (self.manager_id,),
                )

    def test_workflow_settings_requires_authentication(self):
        response = self.client.get("/api/admin/workflow-settings")
        self.assertEqual(response.status_code, 401)

    def test_non_admin_cannot_change_workflow_settings(self):
        response = self.client.put(
            "/api/admin/workflow-settings",
            json={"manager_final_enabled": True},
            headers=self._headers(self.employee_token),
        )
        self.assertEqual(response.status_code, 403)

    def test_admin_can_enable_manager_final_approval(self):
        self._assign_global_manager()

        response = self.client.put(
            "/api/admin/workflow-settings",
            json={"manager_final_enabled": True},
            headers=self._headers(self.admin_token),
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["data"]["manager_final_enabled"])

        read_response = self.client.get(
            "/api/admin/workflow-settings",
            headers=self._headers(self.admin_token),
        )
        self.assertEqual(read_response.status_code, 200)
        self.assertTrue(
            read_response.get_json()["data"]["manager_final_enabled"]
        )

    def test_admin_cannot_enable_manager_without_active_global_manager(self):
        response = self.client.put(
            "/api/admin/workflow-settings",
            json={"manager_final_enabled": True},
            headers=self._headers(self.admin_token),
        )
        self.assertEqual(response.status_code, 409)

    def test_admin_setting_requires_a_boolean(self):
        response = self.client.put(
            "/api/admin/workflow-settings",
            json={"manager_final_enabled": "true"},
            headers=self._headers(self.admin_token),
        )
        self.assertEqual(response.status_code, 400)


if __name__ == "__main__":
    unittest.main()
