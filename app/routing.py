"""Admin-managed, explicit DSS approval reporting lines."""
from functools import wraps
import json

from flask import Blueprint, jsonify, request

from app.auth import get_current_user
from app.db import get_db_connection

routing_bp = Blueprint("routing", __name__, url_prefix="/api/approvals/routing")

ASSIGNMENT_TYPES = {"EMPLOYEE_KASIE", "KASIE_SUPERVISOR", "GLOBAL_MANAGER"}
TYPE_LABELS = {
    "EMPLOYEE_KASIE": "Employee → KaSie",
    "KASIE_SUPERVISOR": "KaSie → Supervisor",
    "GLOBAL_MANAGER": "Manager Global",
}


def require_admin(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = get_current_user()
        if not user:
            return jsonify(success=False, message="Sesi tidak valid atau sudah berakhir."), 401
        if user["role"] != "ADMIN":
            return jsonify(success=False, message="Hanya Admin yang dapat mengatur jalur approval."), 403
        return fn(user, *args, **kwargs)
    return wrapper


def _user(conn, user_id):
    return conn.execute(
        "SELECT id, employee_id, full_name, role, department_id, is_active FROM users WHERE id=?",
        (user_id,),
    ).fetchone()


def _validate_pair(conn, assignment_type, source_id, target_id):
    target = _user(conn, target_id)
    if not target or not target["is_active"]:
        return None, "Akun tujuan tidak ditemukan atau tidak aktif."

    if assignment_type == "GLOBAL_MANAGER":
        if source_id is not None or target["role"] != "MANAGER":
            return None, "Tujuan Manager Global harus akun dengan role MANAGER."
        return target, None

    source = _user(conn, source_id)
    if not source or not source["is_active"]:
        return None, "Akun sumber tidak ditemukan atau tidak aktif."
    if source["department_id"] != target["department_id"]:
        return None, "Sumber dan tujuan harus berasal dari departemen yang sama."

    expected = {
        "EMPLOYEE_KASIE": ("EMPLOYEE", "LEADER"),
        "KASIE_SUPERVISOR": ("LEADER", "SUPERVISOR"),
    }[assignment_type]
    if (source["role"], target["role"]) != expected:
        return None, f"Relasi {TYPE_LABELS[assignment_type]} harus menggunakan role {expected[0]} dan {expected[1]}."
    return target, None


@routing_bp.get("")
@require_admin
def get_routing(user):
    with get_db_connection() as conn:
        people = [dict(r) for r in conn.execute("""
            SELECT id, employee_id, full_name, role, department_id
            FROM users WHERE is_active=1 ORDER BY full_name COLLATE NOCASE
        """).fetchall()]
        assignments = [dict(r) for r in conn.execute("""
            SELECT a.id, a.assignment_type, a.source_user_id, a.target_user_id,
                   a.department_id, d.name AS department_name, a.created_at,
                   src.full_name AS source_name, src.employee_id AS source_employee_id,
                   dst.full_name AS target_name, dst.employee_id AS target_employee_id
            FROM ss_routing_assignments a
            LEFT JOIN departments d ON d.id=a.department_id
            LEFT JOIN users src ON src.id=a.source_user_id
            JOIN users dst ON dst.id=a.target_user_id
            WHERE a.is_active=1
            ORDER BY a.assignment_type, a.department_id, source_name, target_name
        """).fetchall()]
        departments = [dict(r) for r in conn.execute(
            "SELECT id,name FROM departments WHERE is_active=1 ORDER BY name").fetchall()]
    return jsonify(success=True, data={
        "people": people,
        "departments": departments,
        "assignments": assignments,
        "assignment_types": TYPE_LABELS,
    }), 200


@routing_bp.put("")
@require_admin
def save_routing(user):
    data = request.get_json(silent=True) or {}
    assignment_type = str(data.get("assignment_type") or "").upper()
    if assignment_type not in ASSIGNMENT_TYPES:
        return jsonify(success=False, message="Jenis penugasan tidak valid."), 400
    try:
        target_id = int(data.get("target_user_id"))
        source_id = None if assignment_type == "GLOBAL_MANAGER" else int(data.get("source_user_id"))
    except (TypeError, ValueError):
        return jsonify(success=False, message="Pilih akun sumber dan tujuan dengan benar."), 400

    with get_db_connection() as conn:
        target, error = _validate_pair(conn, assignment_type, source_id, target_id)
        if error:
            return jsonify(success=False, message=error), 400

        # A KaSie must already have exactly one active Supervisor before an
        # Employee can be assigned to that KaSie.
        if assignment_type == "EMPLOYEE_KASIE":
            has_supervisor = conn.execute("""
                SELECT 1 FROM ss_routing_assignments
                WHERE assignment_type='KASIE_SUPERVISOR'
                  AND source_user_id=? AND is_active=1
            """, (target_id,)).fetchone()
            if not has_supervisor:
                return jsonify(success=False, message="Tetapkan Supervisor untuk KaSie ini terlebih dahulu."), 409

        conn.execute("BEGIN IMMEDIATE")
        # Preserve the old mapping as inactive; pending approval recipients are
        # snapshots and therefore are not silently reassigned.
        if assignment_type == "GLOBAL_MANAGER":
            conn.execute("""
                UPDATE ss_routing_assignments SET is_active=0, ended_at=CURRENT_TIMESTAMP
                WHERE assignment_type=? AND is_active=1
            """, (assignment_type,))
        else:
            conn.execute("""
                UPDATE ss_routing_assignments SET is_active=0, ended_at=CURRENT_TIMESTAMP
                WHERE assignment_type=? AND source_user_id=? AND is_active=1
            """, (assignment_type, source_id))

        conn.execute("""
            INSERT INTO ss_routing_assignments
                (assignment_type, source_user_id, target_user_id, department_id, is_active, created_by)
            VALUES (?, ?, ?, ?, 1, ?)
        """, (assignment_type, source_id, target_id,
              target["department_id"] if assignment_type != "GLOBAL_MANAGER" else None,
              user["id"]))
        conn.execute("""
            INSERT INTO ss_activity_logs(actor_id, action, description, metadata_json)
            VALUES (?, 'UPDATE_APPROVAL_ROUTING', ?, ?)
        """, (user["id"], f"Penugasan {TYPE_LABELS[assignment_type]} diperbarui",
              json.dumps({"assignment_type": assignment_type,
                         "source_user_id": source_id, "target_user_id": target_id})))
    return jsonify(success=True, message="Jalur approval berhasil disimpan."), 200
