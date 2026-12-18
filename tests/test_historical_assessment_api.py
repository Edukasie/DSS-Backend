
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from app import create_app
from app.auth import create_token
from app.db import get_db_connection
from config import Config


class HistoricalAssessmentApiTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        database_path = str(
            Path(self.temp_dir.name) / "dss-assessment-test.sqlite3"
        )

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

                # Token masing-masing pengguna.
                self.submitter_token = self._token(conn, self.submitter_id)
                self.contributor_token = self._token(conn, self.contributor_id)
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
                    ) VALUES(
                        ?, ?, ?, ?, 'APPROVED_FINAL',
                        CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                    )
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
            FROM users
            WHERE id=?
            """,
            (user_id,),
        ).fetchone()

        return create_token(user)

    def _headers(self):
        """Supervisor headers for assessment and correction APIs."""
        return {
            "Authorization": f"Bearer {self.supervisor_token}"
        }

    def _user_headers(self, token):
        """Headers for user-specific KPI reporting."""
        return {
            "Authorization": f"Bearer {token}"
        }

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

    def _create_initial_assessment(self):
        return self.client.post(
            f"/api/approvals/{self.submission_id}/historical-assessment",
            json={
                "assessment": self._assessment(4, 2, 1, 60, 40)
            },
            headers=self._headers(),
        )

    def _create_correction(
        self,
        reason,
        impact,
        effort,
        sustainability,
        submitter_share,
        contributor_share,
    ):
        return self.client.post(
            f"/api/approvals/{self.submission_id}/assessment-correction",
            json={
                "reason": reason,
                "assessment": self._assessment(
                    impact,
                    effort,
                    sustainability,
                    submitter_share,
                    contributor_share,
                ),
            },
            headers=self._headers(),
        )

    def _get_kpi_summary(self, period, year, month):
        return self.client.get(
            (
                "/api/kpi/summary"
                f"?period={period}&year={year}&month={month}"
            ),
            headers=self._user_headers(self.submitter_token),
        )

    def test_historical_assessment_awards_weighted_points_once(self):
        response = self._create_initial_assessment()
        self.assertEqual(response.status_code, 200)

        with self.app.app_context():
            with get_db_connection() as conn:
                points = conn.execute(
                    """
                    SELECT user_id, delta_points, reason
                    FROM ss_kpi_point_adjustments
                    WHERE submission_id=?
                    ORDER BY user_id
                    """,
                    (self.submission_id,),
                ).fetchall()

                self.assertEqual(len(points), 2)
                self.assertAlmostEqual(
                    sum(row["delta_points"] for row in points),
                    7.0,
                )
                self.assertTrue(
                    all(
                        row["reason"] == "Rekonsiliasi penilaian KPI historis berbobot"
                        for row in points
                    )
                )

        duplicate = self._create_initial_assessment()
        self.assertEqual(duplicate.status_code, 409)

    def test_legacy_points_are_reconciled_without_duplicate_award(self):
        with self.app.app_context():
            with get_db_connection() as conn:
                conn.execute(
                    """
                    INSERT INTO ss_kpi_points(submission_id,user_id,points,reason)
                    VALUES(?,?,?,'LEGACY_IMPORT')
                    """,
                    (self.submission_id,self.submitter_id,2.0),
                )
                conn.execute(
                    """
                    INSERT INTO ss_kpi_points(submission_id,user_id,points,reason)
                    VALUES(?,?,?,'LEGACY_IMPORT')
                    """,
                    (self.submission_id,self.contributor_id,5.0),
                )

        response = self._create_initial_assessment()
        self.assertEqual(response.status_code, 200)

        with self.app.app_context():
            with get_db_connection() as conn:
                legacy = conn.execute(
                    """
                    SELECT user_id,points
                    FROM ss_kpi_points
                    WHERE submission_id=?
                    ORDER BY user_id
                    """,
                    (self.submission_id,),
                ).fetchall()
                self.assertEqual(
                    [(row["user_id"],row["points"]) for row in legacy],
                    [(self.submitter_id,2.0),(self.contributor_id,5.0)],
                )

                adjustments = conn.execute(
                    """
                    SELECT user_id,delta_points
                    FROM ss_kpi_point_adjustments
                    WHERE submission_id=?
                    ORDER BY user_id
                    """,
                    (self.submission_id,),
                ).fetchall()
                deltas = {
                    row["user_id"]: round(row["delta_points"],2)
                    for row in adjustments
                }
                self.assertEqual(
                    deltas,
                    {
                        self.submitter_id: 2.2,
                        self.contributor_id: -2.2,
                    },
                )

                assessment_count = conn.execute(
                    "SELECT COUNT(*) FROM ss_kpi_assessments WHERE submission_id=?",
                    (self.submission_id,),
                ).fetchone()[0]
                self.assertEqual(assessment_count,1)

        summary = self._get_kpi_summary("all",None,None)
        self.assertEqual(summary.status_code,200)
        self.assertAlmostEqual(
            summary.get_json()["data"]["summary"]["total_points"],
            7.0,
        )

    def test_correction_creates_new_version_and_point_adjustments(self):
        initial = self._create_initial_assessment()
        self.assertEqual(initial.status_code, 200)

        correction = self._create_correction(
            "Perbaikan pembagian kontribusi",
            5, 2, 1, 50, 50,
        )
        self.assertEqual(correction.status_code, 200)

        with self.app.app_context():
            with get_db_connection() as conn:
                versions = conn.execute(
                    """
                    SELECT assessment_version, assessment_type,
                           revision_reason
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
                self.assertEqual(
                    versions[0]["assessment_type"],
                    "HISTORICAL",
                )
                self.assertEqual(
                    versions[1]["assessment_type"],
                    "CORRECTION",
                )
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
        initial = self._create_initial_assessment()
        self.assertEqual(initial.status_code, 200)

        correction_1 = self._create_correction(
            "Koreksi pertama hasil evaluasi",
            5, 2, 1, 50, 50,
        )
        self.assertEqual(correction_1.status_code, 200)

        correction_2 = self._create_correction(
            "Koreksi kedua hasil evaluasi",
            5, 3, 1, 40, 60,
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

    def test_kpi_corrections_stay_in_original_approval_month(self):
        # Tanggal approval dibuat dinamis agar tes dapat dijalankan kapan saja.
        approval_date = date.today().replace(day=15)

        def month_offset(value, offset):
            month_index = value.month - 1 + offset

            return date(
                value.year + month_index // 12,
                month_index % 12 + 1,
                15,
            )

        correction_date_1 = month_offset(approval_date, 1)
        correction_date_2 = month_offset(approval_date, 2)

        approval_timestamp = approval_date.strftime(
            "%Y-%m-%d 10:00:00"
        )
        correction_timestamp_1 = correction_date_1.strftime(
            "%Y-%m-%d 10:00:00"
        )
        correction_timestamp_2 = correction_date_2.strftime(
            "%Y-%m-%d 10:00:00"
        )

        # Tetapkan tanggal approval SS.
        with self.app.app_context():
            with get_db_connection() as conn:
                conn.execute(
                    """
                    UPDATE ss_submissions
                    SET final_approved_at=?
                    WHERE id=?
                    """,
                    (approval_timestamp, self.submission_id),
                )

        # Penilaian awal: 7 poin.
        initial = self._create_initial_assessment()
        self.assertEqual(initial.status_code, 200)

        # Koreksi pertama: total menjadi 8 poin.
        correction_1 = self._create_correction(
            "Koreksi lintas bulan pertama",
            5, 2, 1, 50, 50,
        )
        self.assertEqual(correction_1.status_code, 200)

        # Koreksi kedua: total menjadi 9 poin.
        correction_2 = self._create_correction(
            "Koreksi lintas bulan kedua",
            5, 3, 1, 40, 60,
        )
        self.assertEqual(correction_2.status_code, 200)

        # Simulasikan koreksi yang benar-benar terjadi pada bulan berikutnya.
        with self.app.app_context():
            with get_db_connection() as conn:
                adjustments = conn.execute(
                    """
                    SELECT id
                    FROM ss_kpi_point_adjustments
                    WHERE submission_id=?
                    ORDER BY id
                    """,
                    (self.submission_id,),
                ).fetchall()

                self.assertEqual(len(adjustments), 4)

                for row in adjustments[:2]:
                    conn.execute(
                        """
                        UPDATE ss_kpi_point_adjustments
                        SET created_at=?
                        WHERE id=?
                        """,
                        (correction_timestamp_1, row["id"]),
                    )

                for row in adjustments[2:]:
                    conn.execute(
                        """
                        UPDATE ss_kpi_point_adjustments
                        SET created_at=?
                        WHERE id=?
                        """,
                        (correction_timestamp_2, row["id"]),
                    )

        # Semua poin akhir harus tetap berada pada bulan approval.
        approval_response = self._get_kpi_summary(
            "month",
            approval_date.year,
            approval_date.month,
        )

        self.assertEqual(approval_response.status_code, 200)

        approval_data = approval_response.get_json()["data"]

        self.assertAlmostEqual(
            approval_data["summary"]["total_points"],
            9.0,
        )
        self.assertEqual(
            approval_data["summary"]["approved_suggestions"],
            1,
        )
        self.assertEqual(
            approval_data["summary"]["participating_employees"],
            2,
        )

        # KPI pribadi submitter harus mendapatkan 40% dari 9 poin.
        self.assertAlmostEqual(
            approval_data["my_kpi"]["total_points"],
            3.6,
        )
        self.assertEqual(
            approval_data["my_kpi"]["approved_suggestions"],
            1,
        )

        # Periksa juga KPI pribadi contributor.
        contributor_response = self.client.get(
            (
                "/api/kpi/summary"
                f"?period=month&year={approval_date.year}"
                f"&month={approval_date.month}"
            ),
            headers=self._user_headers(self.contributor_token),
        )

        self.assertEqual(contributor_response.status_code, 200)

        contributor_data = contributor_response.get_json()["data"]

        self.assertAlmostEqual(
            contributor_data["my_kpi"]["total_points"],
            5.4,
        )

        # Bulan koreksi pertama tidak boleh menerima poin tambahan.
        correction_1_response = self._get_kpi_summary(
            "month",
            correction_date_1.year,
            correction_date_1.month,
        )

        self.assertEqual(correction_1_response.status_code, 200)

        correction_1_data = correction_1_response.get_json()["data"]

        self.assertAlmostEqual(
            correction_1_data["summary"]["total_points"],
            0.0,
        )
        self.assertAlmostEqual(
            correction_1_data["my_kpi"]["total_points"],
            0.0,
        )

        # Bulan koreksi kedua juga tidak boleh menerima poin tambahan.
        correction_2_response = self._get_kpi_summary(
            "month",
            correction_date_2.year,
            correction_date_2.month,
        )

        self.assertEqual(correction_2_response.status_code, 200)

        correction_2_data = correction_2_response.get_json()["data"]

        self.assertAlmostEqual(
            correction_2_data["summary"]["total_points"],
            0.0,
        )
        self.assertAlmostEqual(
            correction_2_data["my_kpi"]["total_points"],
            0.0,
        )


    def test_kpi_exports_match_summary_after_correction(self):
        initial = self._create_initial_assessment()
        self.assertEqual(initial.status_code, 200)

        correction = self._create_correction(
            "Validasi konsistensi file ekspor KPI",
            5, 2, 1, 50, 50,
        )
        self.assertEqual(correction.status_code, 200)

        headers = self._user_headers(self.submitter_token)

        excel_response = self.client.get(
            "/api/reports/kpi.xlsx?period=all",
            headers=headers,
        )
        self.assertEqual(excel_response.status_code, 200)
        self.assertIn(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            excel_response.content_type,
        )

        from io import BytesIO
        from openpyxl import load_workbook

        workbook = load_workbook(BytesIO(excel_response.data), data_only=True)
        self.assertEqual(
            workbook.sheetnames,
            ["Ringkasan KPI", "Ranking Karyawan", "Tren Bulanan", "Performa Departemen"],
        )
        summary = workbook["Ringkasan KPI"]
        self.assertAlmostEqual(summary["B9"].value, 8.0)
        self.assertEqual(summary["B10"].value, 1)
        self.assertEqual(summary["B11"].value, 2)
        self.assertAlmostEqual(summary["B12"].value, 4.0)

        ranking = workbook["Ranking Karyawan"]
        self.assertEqual(ranking["C2"].value, "Test EMPLOYEE")
        self.assertAlmostEqual(ranking["G2"].value, 4.0)

        pdf_response = self.client.get(
            "/api/reports/kpi.pdf?period=all",
            headers=headers,
        )
        self.assertEqual(pdf_response.status_code, 200)
        self.assertEqual(pdf_response.mimetype, "application/pdf")
        self.assertTrue(pdf_response.data.startswith(b"%PDF-"))

    def test_kpi_exports_require_authentication(self):
        for endpoint in (
            "/api/reports/kpi.xlsx?period=all",
            "/api/reports/kpi.pdf?period=all",
        ):
            response = self.client.get(endpoint)
            self.assertEqual(response.status_code, 401)


if __name__ == "__main__":
    unittest.main()
