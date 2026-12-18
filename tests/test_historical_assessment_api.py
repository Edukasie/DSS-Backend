
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import create_app
from app.auth import create_token
from app.db import get_db_connection
from config import Config


class HistoricalAssessmentApiTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        database_path = str(Path(self.temp_dir.name) / "dss-assessment-test.sqlite3")
        with patch.object(Config, "DATABASE_PATH", database_path):
            self.app = create_app()
        self.app.config.update(TESTING=True)
        self.client = self.app.test_client()

        with self.app.app_context():
            with get_db_connection() as conn:
                department_id = conn.execute(
                    "SELECT id FROM departments WHERE code='MTC'"
                ).fetchone()["id"]

                self.submitter_id = self._create_user(
                    conn, department_id, "EMPLOYEE", "historical-submitter"
                )
                self.contributor_id = self._create_user(
                    conn, department_id, "EMPLOYEE", "historical-contributor"
                )
                self.kasie_id = self._create_user(
                    conn, department_id, "LEADER", "historical-kasie"
                )
                self.supervisor_id = self._create_user(
                    conn, department_id, "SUPERVISOR", "historical-supervisor"
                )
                self.supervisor_token = self._token(conn, self.supervisor_id)

                conn.execute(
                    """
                    INSERT INTO ss_routing_assignments(
                        assignment_type, source_user_id, target_user_id,
                        department_id, is_active
                    ) VALUES('EMPLOYEE_KASIE', ?, ?, ?, 1)
                    """,
                    (self.submitter_id, self.kasie_id, department_id),
                )

                conn.execute(
                    """
                    INSERT INTO ss_routing_assignments(
                        assignment_type, source_user_id, target_user_id,
                        department_id, is_active
                    ) VALUES('KASIE_SUPERVISOR', ?, ?, ?, 1)
                    """,
                    (self.kasie_id, self.supervisor_id, department_id),
                )

                cursor = conn.execute(
                    """
                    INSERT INTO ss_submissions(
                        ss_number, title, submitted_by, department_id,
                        status, submitted_at, final_approved_at
                    ) VALUES(?,?,?,?, 'APPROVED_FINAL', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                    """,
                    (
                        "DSS-TEST-HIST-001",
                        "Historical KPI test",
                        self.submitter_id,
                        department_id,
                    ),
                )
                self.submission_id = cursor.lastrowid

                conn.execute(
                    """
                    INSERT INTO ss_contributors(
                        submission_id, user_id, contribution_note
                    )
                    VALUES(?,?,?)
                    """,
                    (
                        self.submission_id,
                        self.contributor_id,
                        "Kontributor pengujian",
                    ),
                )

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
                f"TEST-{suffix}",
                f"Test {role}",
                suffix,
                "not-used-by-token-tests",
                department_id,
                role,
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

    def _headers(self):
        return {"Authorization": f"Bearer {self.supervisor_token}"}

    def _assessment(
        self,
        impact,
        effort,
        sustainability,
        submitter_share,
        contributor_share,
    ):
        return {
            "impact_score": impact,
            "effort_score": effort,
            "sustainability_score": sustainability,
            "assessment_note": "Penilaian untuk pengujian API.",
            "members": [
                {
                    "user_id": self.submitter_id,
                    "contribution_percent": submitter_share,
                },
                {
                    "user_id": self.contributor_id,
                    "contribution_percent": contributor_share,
                },
            ],
        }

    def test_historical_assessment_awards_weighted_points_once(self):
        response = self.client.post(
            f"/api/approvals/{self.submission_id}/historical-assessment",
            json={"assessment": self._assessment(4, 2, 1, 60, 40)},
            headers=self._headers(),
        )
        self.assertEqual(response.status_code, 200)

        with self.app.app_context():
            with get_db_connection() as conn:
                points = conn.execute(
                    """
                    SELECT user_id, points, reason
                    FROM ss_kpi_points
                    WHERE submission_id=?
                    ORDER BY user_id
                    """,
                    (self.submission_id,),
                ).fetchall()

                self.assertEqual(len(points), 2)
                self.assertAlmostEqual(
                    sum(row["points"] for row in points), 7.0
                )
                self.assertTrue(
                    all(
                        row["reason"] == "HISTORICAL_WEIGHTED_ASSESSMENT"
                        for row in points
                    )
                )

        duplicate = self.client.post(
            f"/api/approvals/{self.submission_id}/historical-assessment",
            json={"assessment": self._assessment(4, 2, 1, 60, 40)},
            headers=self._headers(),
        )
        self.assertEqual(duplicate.status_code, 409)

    def test_correction_creates_new_version_and_point_adjustments(self):
        initial = self.client.post(
            f"/api/approvals/{self.submission_id}/historical-assessment",
            json={"assessment": self._assessment(4, 2, 1, 60, 40)},
            headers=self._headers(),
        )
        self.assertEqual(initial.status_code, 200)

        correction = self.client.post(
            f"/api/approvals/{self.submission_id}/assessment-correction",
            json={
                "reason": "Perbaikan pembagian kontribusi",
                "assessment": self._assessment(5, 2, 1, 50, 50),
            },
            headers=self._headers(),
        )
        self.assertEqual(correction.status_code, 200)

        with self.app.app_context():
            with get_db_connection() as conn:
                versions = conn.execute(
                    """
                    SELECT assessment_version, assessment_type, revision_reason
                    FROM ss_kpi_assessments
                    WHERE submission_id=?
                    ORDER BY assessment_version
                    """,
                    (self.submission_id,),
                ).fetchall()

                self.assertEqual(
                    [row["assessment_version"] for row in versions],
                    [1, 2],
                )
                self.assertEqual(versions[0]["assessment_type"], "HISTORICAL")
                self.assertEqual(versions[1]["assessment_type"], "CORRECTION")
                self.assertEqual(
                    versions[1]["revision_reason"],
                    "Perbaikan pembagian kontribusi",
                )

                adjustments = conn.execute(
                    """
                    SELECT user_id, delta_points
                    FROM ss_kpi_point_adjustments
                    WHERE submission_id=?
                    """,
                    (self.submission_id,),
                ).fetchall()

                self.assertEqual(len(adjustments), 2)
                self.assertAlmostEqual(
                    sum(row["delta_points"] for row in adjustments),
                    1.0,
                )

                history = self.client.get(
                    "/api/approvals/assessment-history",
                    headers=self._headers(),
                )
                self.assertEqual(history.status_code, 200)

                history_items = history.get_json()["data"]
                self.assertEqual(len(history_items), 2)
                self.assertEqual(
                    sum(bool(row["is_latest"]) for row in history_items),
                    1,
                )

    def test_multiple_corrections_accumulate_without_double_counting(self):
        # Penilaian awal: 7 poin.
        initial = self.client.post(
            f"/api/approvals/{self.submission_id}/historical-assessment",
            json={"assessment": self._assessment(4, 2, 1, 60, 40)},
            headers=self._headers(),
        )
        self.assertEqual(initial.status_code, 200)

        # Koreksi pertama: 8 poin. Delta +1.
        correction_1 = self.client.post(
            f"/api/approvals/{self.submission_id}/assessment-correction",
            json={
                "reason": "Koreksi pertama hasil evaluasi",
                "assessment": self._assessment(5, 2, 1, 50, 50),
            },
            headers=self._headers(),
        )
        self.assertEqual(correction_1.status_code, 200)

        # Koreksi kedua: 9 poin. Delta +1 dari versi kedua.
        correction_2 = self.client.post(
            f"/api/approvals/{self.submission_id}/assessment-correction",
            json={
                "reason": "Koreksi kedua hasil evaluasi",
                "assessment": self._assessment(5, 3, 1, 40, 60),
            },
            headers=self._headers(),
        )
        self.assertEqual(correction_2.status_code, 200)

        with self.app.app_context():
            with get_db_connection() as conn:
                versions = conn.execute(
                    """
                    SELECT assessment_version, total_score
                    FROM ss_kpi_assessments
                    WHERE submission_id=?
                    ORDER BY assessment_version
                    """,
                    (self.submission_id,),
                ).fetchall()

                self.assertEqual(
                    [row["assessment_version"] for row in versions],
                    [1, 2, 3],
                )
                self.assertEqual(
                    [row["total_score"] for row in versions],
                    [7, 8, 9],
                )

                # Saldo akhir = poin awal + seluruh penyesuaian.
                balance = conn.execute(
                    """
                    SELECT user_id, SUM(points) AS balance
                    FROM (
                        SELECT user_id, points
                        FROM ss_kpi_points
                        WHERE submission_id=?

                        UNION ALL

                        SELECT user_id, delta_points AS points
                        FROM ss_kpi_point_adjustments
                        WHERE submission_id=?
                    )
                    GROUP BY user_id
                    """,
                    (self.submission_id, self.submission_id),
                ).fetchall()

                balances = {
                    row["user_id"]: round(row["balance"], 2)
                    for row in balance
                }

                self.assertEqual(
                    balances,
                    {
                        self.submitter_id: 3.6,
                        self.contributor_id: 5.4,
                    },
                )
                self.assertAlmostEqual(sum(balances.values()), 9.0)

                adjustments = conn.execute(
                    """
                    SELECT SUM(delta_points)
                    FROM ss_kpi_point_adjustments
                    WHERE submission_id=?
                    """,
                    (self.submission_id,),
                ).fetchone()[0]

                self.assertAlmostEqual(adjustments, 2.0)

                # Pastikan ketiga versi penilaian tetap tercatat.
                history = self.client.get(
                    "/api/approvals/assessment-history",
                    headers=self._headers(),
                )
                self.assertEqual(history.status_code, 200)

                history_items = history.get_json()["data"]
                self.assertEqual(len(history_items), 3)
                self.assertEqual(
                    sum(bool(row["is_latest"]) for row in history_items),
                    1,
                )


if __name__ == "__main__":
    unittest.main()
