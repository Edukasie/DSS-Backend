import sqlite3
import unittest

from app.approvals import _build_weighted_assessment, _has_existing_kpi_points


class WeightedKpiAssessmentTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("""
            CREATE TABLE ss_contributors (
                submission_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL
            )
        """)
        self.conn.executemany(
            "INSERT INTO ss_contributors(submission_id,user_id) VALUES(1,?)",
            [(2,), (3,)]
        )
        self.submission = {"id": 1, "submitted_by": 1}

    def tearDown(self):
        self.conn.close()

    def payload(self, members=None, **overrides):
        data = {
            "impact_score": 4,
            "effort_score": 2,
            "sustainability_score": 2,
            "assessment_note": "Improvement berdampak dan berkelanjutan.",
            "members": members or [
                {"user_id": 1, "contribution_percent": 50},
                {"user_id": 2, "contribution_percent": 30},
                {"user_id": 3, "contribution_percent": 20},
            ],
        }
        data.update(overrides)
        return data

    def test_existing_kpi_points_detected_even_with_different_reason(self):
        self.conn.execute("""
            CREATE TABLE ss_kpi_points (
                submission_id INTEGER,
                user_id INTEGER,
                points REAL,
                reason TEXT
            )
        """)
        self.conn.execute(
            "INSERT INTO ss_kpi_points VALUES(1, 2, 1, 'FINAL_APPROVAL')"
        )
        self.assertTrue(_has_existing_kpi_points(self.conn, 1, 2))

    def test_missing_member_kpi_points_can_still_be_awarded(self):
        self.conn.execute("""
            CREATE TABLE ss_kpi_points (
                submission_id INTEGER,
                user_id INTEGER,
                points REAL,
                reason TEXT
            )
        """)
        self.conn.execute(
            "INSERT INTO ss_kpi_points VALUES(1, 2, 1, 'FINAL_APPROVAL')"
        )
        self.assertFalse(_has_existing_kpi_points(self.conn, 1, 3))
        self.assertFalse(_has_existing_kpi_points(self.conn, 2, 2))

    def test_calculates_weighted_points_and_preserves_total(self):
        result = _build_weighted_assessment(
            self.conn, self.submission, self.payload()
        )
        self.assertEqual(result["total_score"], 8)
        self.assertEqual(result["awarded"], {1: 4.0, 2: 2.4, 3: 1.6})
        self.assertAlmostEqual(sum(result["awarded"].values()), 8.0, places=2)

    def test_rejects_contribution_total_other_than_100_percent(self):
        payload = self.payload(members=[
            {"user_id": 1, "contribution_percent": 50},
            {"user_id": 2, "contribution_percent": 30},
            {"user_id": 3, "contribution_percent": 19},
        ])
        with self.assertRaisesRegex(ValueError, "tepat 100%"):
            _build_weighted_assessment(self.conn, self.submission, payload)

    def test_rejects_99_99_percent_total(self):
        payload = self.payload(members=[
            {"user_id": 1, "contribution_percent": 50},
            {"user_id": 2, "contribution_percent": 30},
            {"user_id": 3, "contribution_percent": 19.99},
        ])
        with self.assertRaisesRegex(ValueError, "tepat 100%"):
            _build_weighted_assessment(self.conn, self.submission, payload)

    def test_requires_submitter_and_every_contributor(self):
        payload = self.payload(members=[
            {"user_id": 1, "contribution_percent": 60},
            {"user_id": 2, "contribution_percent": 40},
        ])
        with self.assertRaisesRegex(ValueError, "sama dengan pengusul"):
            _build_weighted_assessment(self.conn, self.submission, payload)

    def test_rejects_score_above_category_maximum(self):
        with self.assertRaisesRegex(ValueError, "antara 0 sampai 5"):
            _build_weighted_assessment(
                self.conn, self.submission,
                self.payload(impact_score=5.1)
            )

    def test_rounding_keeps_distributed_points_equal_to_total(self):
        payload = self.payload(
            impact_score=1,
            effort_score=0,
            sustainability_score=0,
            members=[
                {"user_id": 1, "contribution_percent": 33.33},
                {"user_id": 2, "contribution_percent": 33.33},
                {"user_id": 3, "contribution_percent": 33.34},
            ],
        )
        result = _build_weighted_assessment(
            self.conn, self.submission, payload
        )
        self.assertEqual(sum(result["awarded"].values()), 1.0)
        self.assertEqual(result["awarded"][3], 0.34)


if __name__ == "__main__":
    unittest.main()
