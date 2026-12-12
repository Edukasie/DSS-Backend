from functools import wraps

from flask import Blueprint, jsonify

from app.auth import get_current_user
from app.db import get_db_connection


dashboard_bp = Blueprint("dashboard", __name__, url_prefix="/api/dashboard")


def require_user(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = get_current_user()
        if not user:
            return jsonify(success=False, message="Sesi tidak valid atau sudah berakhir."), 401
        return fn(user, *args, **kwargs)
    return wrapper


def _visibility_clause(user):
    role = str(user["role"] or "").upper()
    if role in {"ADMIN", "MANAGER"}:
        return "", []

    if role == "LEADER":
        return " AND s.department_id = ?", [user["department_id"]]

    if role == "SUPERVISOR":
        return """
            AND (
                EXISTS (
                    SELECT 1
                    FROM ss_routing_assignments ks
                    JOIN ss_routing_assignments ek
                      ON ek.assignment_type='EMPLOYEE_KASIE'
                     AND ek.target_user_id=ks.source_user_id
                     AND ek.is_active=1
                    WHERE ks.assignment_type='KASIE_SUPERVISOR'
                      AND ks.target_user_id=?
                      AND ks.is_active=1
                      AND (
                          s.submitted_by=ks.source_user_id
                          OR s.submitted_by=ek.source_user_id
                      )
                )
                OR EXISTS (
                    SELECT 1
                    FROM ss_approval_recipients ar
                    JOIN ss_approvals a ON a.id=ar.approval_id
                    WHERE a.submission_id=s.id AND ar.reviewer_id=?
                )
            )
        """, [user["id"], user["id"]]

    # Employees see their own submissions, contributions, and any items
    # explicitly assigned to them as an approval recipient.
    return """
        AND (
            s.submitted_by=?
            OR EXISTS (
                SELECT 1 FROM ss_contributors c
                WHERE c.submission_id=s.id AND c.user_id=?
            )
            OR EXISTS (
                SELECT 1
                FROM ss_approval_recipients ar
                JOIN ss_approvals a ON a.id=ar.approval_id
                WHERE a.submission_id=s.id AND ar.reviewer_id=?
            )
        )
    """, [user["id"], user["id"], user["id"]]


@dashboard_bp.get("/summary")
@require_user
def dashboard_summary(user):
    """Role-scoped suggestion counters for the dashboard."""
    clause, params = _visibility_clause(user)

    with get_db_connection() as conn:
        row = conn.execute(f"""
            SELECT
                COUNT(*) AS total_suggestion,
                SUM(CASE WHEN UPPER(COALESCE(s.status,'')) IN
                    ('WAITING_KASIE','WAITING_SUPERVISOR','WAITING_MANAGER')
                    THEN 1 ELSE 0 END) AS waiting_approval,
                SUM(CASE WHEN UPPER(COALESCE(s.status,''))='WAITING_KASIE'
                    THEN 1 ELSE 0 END) AS waiting_kasie,
                SUM(CASE WHEN UPPER(COALESCE(s.status,''))='WAITING_SUPERVISOR'
                    THEN 1 ELSE 0 END) AS waiting_supervisor,
                SUM(CASE WHEN UPPER(COALESCE(s.status,''))='WAITING_MANAGER'
                    THEN 1 ELSE 0 END) AS waiting_manager,
                SUM(CASE WHEN UPPER(COALESCE(s.status,''))='APPROVED_FINAL'
                    THEN 1 ELSE 0 END) AS approved,
                SUM(CASE WHEN UPPER(COALESCE(s.status,''))='REJECTED'
                    THEN 1 ELSE 0 END) AS rejected
            FROM ss_submissions s
            WHERE 1=1 {clause}
        """, params).fetchone()

        active_employees = None
        if str(user["role"] or "").upper() in {"ADMIN", "MANAGER"}:
            active_employees = conn.execute(
                "SELECT COUNT(*) AS n FROM users WHERE is_active=1"
            ).fetchone()["n"]
        elif user["department_id"] is not None:
            active_employees = conn.execute(
                "SELECT COUNT(*) AS n FROM users WHERE is_active=1 AND department_id=?",
                (user["department_id"],)
            ).fetchone()["n"]

    data = {key: int(row[key] or 0) for key in (
        "total_suggestion", "waiting_approval", "waiting_kasie",
        "waiting_supervisor", "waiting_manager", "approved", "rejected"
    )}
    if active_employees is not None:
        data["active_employees"] = int(active_employees)
    data["scope"] = {
        "ADMIN": "Semua departemen",
        "MANAGER": "Semua departemen",
        "SUPERVISOR": "KaSie dan karyawan dalam jalur approval Anda",
        "LEADER": "Seluruh departemen",
        "EMPLOYEE": "Suggestion milik dan kontribusi Anda",
    }.get(str(user["role"] or "").upper(), "Sesuai hak akses")
    return jsonify(success=True, data=data), 200
