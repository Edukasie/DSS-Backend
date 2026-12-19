"""Sequential DSS approval workflow with multiple eligible reviewers per stage."""
from functools import wraps
import json

from flask import Blueprint, jsonify, request

from app.auth import get_current_user
from app.db import get_db_connection

approvals_bp = Blueprint("approvals", __name__, url_prefix="/api/approvals")
# LEVELS includes all historical stages so legacy WAITING_MANAGER records remain actionable.
# NEW_SUBMISSION_LEVELS controls only the route for newly submitted SS.
LEVELS = ("LEADER", "SUPERVISOR", "MANAGER")
NEW_SUBMISSION_LEVELS = ("LEADER", "SUPERVISOR")
LEVEL_LABELS = {"LEADER": "KaSie", "SUPERVISOR": "Supervisor", "MANAGER": "Manager"}
LEVEL_ORDER = {"LEADER": 0, "SUPERVISOR": 1, "MANAGER": 2}
NEXT_STATUS = {"LEADER": "WAITING_SUPERVISOR", "SUPERVISOR": "APPROVED_FINAL", "MANAGER": "APPROVED_FINAL"}
EXPECTED_STATUS = {"LEADER": "WAITING_KASIE", "SUPERVISOR": "WAITING_SUPERVISOR", "MANAGER": "WAITING_MANAGER"}



def _has_existing_kpi_points(conn, submission_id, user_id):
    """True if this member already has an initial KPI ledger entry for this SS."""
    return conn.execute(
        """
        SELECT 1
        FROM ss_kpi_points
        WHERE submission_id=? AND user_id=?
        LIMIT 1
        """,
        (submission_id, user_id),
    ).fetchone() is not None

def _requires_weighted_assessment(conn, submission):
    """Apply weighted KPI only to SS submitted after migration 007 was activated."""
    activation = conn.execute(
        "SELECT applied_at FROM schema_migrations WHERE version='007_weighted_kpi_assessment'"
    ).fetchone()
    submitted_at = submission["submitted_at"] or submission["created_at"]
    if not activation or not submitted_at:
        return False
    row = conn.execute(
        "SELECT CASE WHEN datetime(?) >= datetime(?) THEN 1 ELSE 0 END AS required",
        (submitted_at, activation["applied_at"])
    ).fetchone()
    return bool(row["required"])


def _build_weighted_assessment(conn, submission, payload):
    """Validate a Supervisor's locked score and exact 100% member allocation."""
    import math

    if not isinstance(payload, dict):
        raise ValueError("Penilaian berbobot wajib diisi sebelum approval Supervisor.")

    def score(name, label, maximum):
        try:
            value = float(payload.get(name))
        except (TypeError, ValueError):
            raise ValueError(f"Nilai {label} wajib berupa angka.")
        if not math.isfinite(value) or value < 0 or value > maximum:
            raise ValueError(f"Nilai {label} harus antara 0 sampai {maximum}.")
        return value

    impact = score("impact_score", "dampak improvement", 5)
    effort = score("effort_score", "kesulitan dan usaha", 3)
    sustainability = score("sustainability_score", "keberlanjutan", 2)
    total = round(impact + effort + sustainability, 2)
    if total <= 0 or total > 10:
        raise ValueError("Total nilai SS harus lebih dari 0 dan maksimal 10 poin.")

    expected = {int(submission["submitted_by"])}
    expected.update(int(row["user_id"]) for row in conn.execute(
        "SELECT user_id FROM ss_contributors WHERE submission_id=?",
        (submission["id"],)
    ).fetchall())

    raw_members = payload.get("members")
    if not isinstance(raw_members, list) or not raw_members:
        raise ValueError("Pembagian kontribusi seluruh anggota wajib diisi.")

    shares = {}
    for member in raw_members:
        if not isinstance(member, dict):
            raise ValueError("Format anggota penilaian tidak valid.")
        try:
            user_id = int(member.get("user_id"))
            percent = float(member.get("contribution_percent"))
        except (TypeError, ValueError):
            raise ValueError("ID anggota dan persentase kontribusi wajib berupa angka.")
        if user_id in shares:
            raise ValueError("Anggota tidak boleh tercantum lebih dari satu kali.")
        if not math.isfinite(percent) or percent < 0 or percent > 100:
            raise ValueError("Persentase kontribusi harus antara 0 sampai 100.")
        shares[user_id] = percent

    if set(shares) != expected:
        raise ValueError("Daftar anggota penilaian harus sama dengan pengusul dan seluruh kontributor SS.")
    if abs(sum(shares.values()) - 100.0) > 0.001:
        raise ValueError("Total persentase kontribusi seluruh anggota harus tepat 100%.")

    ordered_ids = sorted(shares)
    awarded = {user_id: round(total * shares[user_id] / 100.0, 2) for user_id in ordered_ids}
    if ordered_ids:
        awarded[ordered_ids[-1]] = round(
            awarded[ordered_ids[-1]] + total - sum(awarded.values()), 2
        )

    return {
        "impact_score": impact,
        "effort_score": effort,
        "sustainability_score": sustainability,
        "total_score": total,
        "assessment_note": str(payload.get("assessment_note") or "").strip()[:3000],
        "shares": shares,
        "awarded": awarded,
    }


def _store_weighted_assessment(conn, submission_id, reviewer_id, assessment,
                              assessment_type="NEW_APPROVAL", revision_reason=None):
    version = conn.execute(
        "SELECT COALESCE(MAX(assessment_version), 0) + 1 AS next_version "
        "FROM ss_kpi_assessments WHERE submission_id=?",
        (submission_id,)
    ).fetchone()["next_version"]
    cur = conn.execute("""
        INSERT INTO ss_kpi_assessments(
            submission_id,assessment_version,reviewer_id,impact_score,
            effort_score,sustainability_score,total_score,assessment_note,
            assessment_type,revision_reason,locked_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,CURRENT_TIMESTAMP)
    """, (
        submission_id, version, reviewer_id, assessment["impact_score"],
        assessment["effort_score"], assessment["sustainability_score"],
        assessment["total_score"], assessment["assessment_note"],
        assessment_type, revision_reason
    ))
    assessment_id = cur.lastrowid
    conn.executemany("""
        INSERT INTO ss_kpi_assessment_members(
            assessment_id,user_id,contribution_percent,awarded_points
        ) VALUES(?,?,?,?)
    """, [
        (assessment_id, user_id, assessment["shares"][user_id], assessment["awarded"][user_id])
        for user_id in sorted(assessment["shares"])
    ])
    return assessment_id




def require_user(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = get_current_user()
        if not user:
            return jsonify(success=False, message="Sesi tidak valid atau sudah berakhir."), 401
        return fn(user, *args, **kwargs)
    return wrapper


def _is_admin(user):
    return user["role"] == "ADMIN"


def _manager_final_enabled(conn):
    row = conn.execute("""
        SELECT setting_value FROM dss_system_settings
        WHERE setting_key='manager_final_enabled'
    """).fetchone()
    return bool(row and str(row["setting_value"]).strip() == "1")


def _active_approvers(conn, department_id, level, exclude_user_id=None, submitter_id=None):
    """Resolve the next approver from explicit Employee/KaSie/Supervisor routing."""
    if level == "LEADER":
        if submitter_id is None:
            return []
        sql = """
            SELECT u.id AS user_id, u.full_name, u.employee_id
            FROM ss_routing_assignments r
            JOIN users u ON u.id=r.target_user_id
            WHERE r.assignment_type='EMPLOYEE_KASIE'
              AND r.source_user_id=? AND r.is_active=1 AND u.is_active=1
              AND r.department_id=?
        """
        params = [submitter_id, department_id]
    elif level == "SUPERVISOR":
        if submitter_id is None:
            return []
        sql = """
            SELECT routed.user_id, routed.full_name, routed.employee_id
            FROM (
                SELECT u.id AS user_id, u.full_name, u.employee_id
                FROM ss_routing_assignments ks
                JOIN users u ON u.id=ks.target_user_id
                WHERE ks.assignment_type='KASIE_SUPERVISOR'
                  AND ks.source_user_id=? AND ks.is_active=1 AND u.is_active=1
                UNION
                SELECT u.id AS user_id, u.full_name, u.employee_id
                FROM ss_routing_assignments ek
                JOIN ss_routing_assignments ks
                  ON ks.assignment_type='KASIE_SUPERVISOR'
                 AND ks.source_user_id=ek.target_user_id AND ks.is_active=1
                JOIN users u ON u.id=ks.target_user_id
                WHERE ek.assignment_type='EMPLOYEE_KASIE'
                  AND ek.source_user_id=? AND ek.is_active=1
                  AND ek.department_id=? AND u.is_active=1
            ) AS routed
        """
        params = [submitter_id, submitter_id, department_id]
    elif level == "MANAGER":
        sql = """
            SELECT u.id AS user_id, u.full_name, u.employee_id
            FROM ss_routing_assignments r
            JOIN users u ON u.id=r.target_user_id
            WHERE r.assignment_type='GLOBAL_MANAGER'
              AND r.is_active=1 AND u.is_active=1
        """
        params = []
    else:
        return []
    if exclude_user_id is not None:
        sql += " WHERE routed.user_id<>?" if level == "SUPERVISOR" else " AND u.id<>?"
        params.append(exclude_user_id)
    order_column = "routed.full_name" if level == "SUPERVISOR" else "u.full_name"
    sql += f" ORDER BY {order_column}"
    return conn.execute(sql, params).fetchall()


def _is_current_routed_reviewer(conn, submission, level, user_id):
    """Enforce current explicit reporting lines in addition to legacy recipient snapshots.

    Recipient rows remain as audit/history snapshots, but they do not grant approval
    authority when the active Employee→KaSie→Supervisor/Global Manager route differs.
    """
    submitter_id = int(submission["submitted_by"])
    department_id = int(submission["department_id"])

    if level == "LEADER":
        return conn.execute("""
            SELECT 1
            FROM ss_routing_assignments r
            JOIN users source ON source.id=r.source_user_id
                              AND source.role='EMPLOYEE' AND source.is_active=1
            JOIN users target ON target.id=r.target_user_id
                              AND target.role='LEADER' AND target.is_active=1
            WHERE r.assignment_type='EMPLOYEE_KASIE'
              AND r.source_user_id=? AND r.target_user_id=?
              AND r.department_id=? AND r.is_active=1
        """, (submitter_id, user_id, department_id)).fetchone() is not None

    if level == "SUPERVISOR":
        submitter = conn.execute(
            "SELECT role FROM users WHERE id=?", (submitter_id,)
        ).fetchone()
        if not submitter:
            return False
        if submitter["role"] == "LEADER":
            return conn.execute("""
                SELECT 1
                FROM ss_routing_assignments r
                JOIN users source ON source.id=r.source_user_id
                                  AND source.role='LEADER' AND source.is_active=1
                JOIN users target ON target.id=r.target_user_id
                                  AND target.role='SUPERVISOR' AND target.is_active=1
                WHERE r.assignment_type='KASIE_SUPERVISOR'
                  AND r.source_user_id=? AND r.target_user_id=? AND r.is_active=1
            """, (submitter_id, user_id)).fetchone() is not None
        return conn.execute("""
            SELECT 1
            FROM ss_routing_assignments ek
            JOIN users kasie ON kasie.id=ek.target_user_id
                              AND kasie.role='LEADER' AND kasie.is_active=1
            JOIN ss_routing_assignments ks
              ON ks.assignment_type='KASIE_SUPERVISOR'
             AND ks.source_user_id=ek.target_user_id AND ks.is_active=1
            JOIN users target ON target.id=ks.target_user_id
                              AND target.role='SUPERVISOR' AND target.is_active=1
            WHERE ek.assignment_type='EMPLOYEE_KASIE'
              AND ek.source_user_id=? AND ek.department_id=? AND ek.is_active=1
              AND ks.target_user_id=?
        """, (submitter_id, department_id, user_id)).fetchone() is not None

    if level == "MANAGER":
        return conn.execute("""
            SELECT 1
            FROM ss_routing_assignments r
            JOIN users target ON target.id=r.target_user_id
                              AND target.role='MANAGER' AND target.is_active=1
            WHERE r.assignment_type='GLOBAL_MANAGER'
              AND r.target_user_id=? AND r.is_active=1
        """, (user_id,)).fetchone() is not None

    return False


def _create_stage(conn, submission_id, level, reviewers, note="Menunggu keputusan"):
    cur = conn.execute("""
        INSERT INTO ss_approvals(submission_id,approval_level,reviewer_id,decision)
        VALUES(?,?,NULL,'PENDING')
    """, (submission_id, level))
    approval_id = cur.lastrowid
    conn.executemany("""
        INSERT INTO ss_approval_recipients(approval_id,reviewer_id)
        VALUES(?,?)
    """, [(approval_id, int(r["user_id"])) for r in reviewers])
    # One initial event records routing; the actual decision history records the actor.
    conn.execute("""
        INSERT INTO ss_approval_history(submission_id,approval_level,reviewer_id,decision,note)
        VALUES(?,?,NULL,'PENDING',?)
    """, (submission_id, level, note))


@approvals_bp.get("/workflow")
@require_user
def workflow_overview(user):
    with get_db_connection() as conn:
        manager_enabled = _manager_final_enabled(conn)
    levels = ["LEADER", "SUPERVISOR"] + (["MANAGER"] if manager_enabled else [])
    return jsonify(success=True, data={
        "manager_final_enabled": manager_enabled,
        "levels": levels,
        "labels": [LEVEL_LABELS[level] for level in levels],
        "stage_count": len(levels),
    }), 200


@approvals_bp.get("")
@require_user
def list_approvals(user):
    status = (request.args.get("status") or "").upper()

    with get_db_connection() as conn:
        params = [user["id"]]

        sql = """
          SELECT a.id AS approval_id, a.submission_id, a.approval_level,
                 ar.reviewer_id, a.reviewer_id AS decided_by,
                 a.decision, a.note, a.decided_at, s.ss_number, s.title,
                 s.status AS submission_status, s.department_id, s.submitted_at, s.created_at,
                 d.name AS department_name, submitter.id AS submitter_id,
                 submitter.full_name AS submitter_name, submitter.role AS submitter_role
          FROM ss_approvals a
          LEFT JOIN ss_approval_recipients ar
            ON ar.approval_id=a.id AND ar.reviewer_id=?
          JOIN ss_submissions s ON s.id=a.submission_id
          LEFT JOIN departments d ON d.id=s.department_id
          LEFT JOIN users submitter ON submitter.id=s.submitted_by
          WHERE 1=1
            AND NOT (
                a.approval_level='MANAGER'
                AND a.decision='PENDING'
                AND s.status='APPROVED_FINAL'
            )
        """

        sql += " ORDER BY s.submitted_at DESC,s.id DESC,a.id"
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]

        if not _is_admin(user):
            visible_rows = []
            for row in rows:
                routed = _is_current_routed_reviewer(
                    conn,
                    {"submitted_by": row["submitter_id"], "department_id": row["department_id"]},
                    row["approval_level"],
                    user["id"],
                )
                if row["reviewer_id"] == user["id"] or routed:
                    if routed and row["decision"] == "PENDING":
                        row["reviewer_id"] = user["id"]
                    visible_rows.append(row)
            rows = visible_rows

        for row in rows:
            row["requires_weighted_kpi"] = _requires_weighted_assessment(conn, row)
            row["approval_label"] = LEVEL_LABELS.get(
                row["approval_level"], row["approval_level"]
            )

            earlier = [
                x for x in rows
                if x["submission_id"] == row["submission_id"]
                and LEVEL_ORDER.get(x["approval_level"], 99)
                    < LEVEL_ORDER.get(row["approval_level"], 99)
            ]

            submission_for_route = {
                "submitted_by": conn.execute(
                    "SELECT submitted_by FROM ss_submissions WHERE id=?",
                    (row["submission_id"],)
                ).fetchone()["submitted_by"],
                "department_id": row["department_id"],
            }
            row["can_decide"] = (
                row["decision"] == "PENDING"
                and row["reviewer_id"] == user["id"]
                and all(x["decision"] == "APPROVED" for x in earlier)
                and row["submission_status"]
                    == EXPECTED_STATUS.get(row["approval_level"])
                and _is_current_routed_reviewer(
                    conn, submission_for_route, row["approval_level"], user["id"]
                )
            )

        if status:
            rows = [
                r for r in rows
                if str(r["decision"]).upper() == status
            ]

    return jsonify(success=True, data=rows), 200

@approvals_bp.get("/assignments")
@require_user
def get_assignments(user):
    if not _is_admin(user):
        return jsonify(success=False, message="Hanya Admin yang dapat mengatur approver."), 403
    with get_db_connection() as conn:
        departments = [dict(r) for r in conn.execute(
            "SELECT id,name FROM departments WHERE is_active=1 ORDER BY name").fetchall()]
        employees = [dict(r) for r in conn.execute(
            "SELECT id,full_name,employee_id,role,department_id FROM users WHERE is_active=1 ORDER BY full_name").fetchall()]
        assignments = [dict(r) for r in conn.execute("""
            SELECT da.id,da.department_id,d.name AS department_name,da.approval_level,
                   da.user_id,u.full_name,u.employee_id
            FROM department_approvers da
            JOIN departments d ON d.id=da.department_id
            JOIN users u ON u.id=da.user_id
            WHERE da.is_active=1 ORDER BY d.name,da.approval_level,u.full_name
        """).fetchall()]
    for row in assignments:
        row["approval_label"] = LEVEL_LABELS.get(row["approval_level"], row["approval_level"])
    return jsonify(success=True, data={"departments": departments, "employees": employees, "assignments": assignments}), 200


def _save_assignment_record(user, data):
    """Add or reactivate one approver without changing other assignments."""
    try:
        department_id = int(data.get("department_id"))
        user_id = int(data.get("user_id"))
    except (TypeError, ValueError):
        return jsonify(success=False, message="Departemen dan karyawan wajib dipilih."), 400

    level = str(data.get("approval_level") or "").upper()
    if level not in LEVELS:
        return jsonify(success=False, message="Level approval tidak valid."), 400

    with get_db_connection() as conn:
        department = conn.execute(
            "SELECT id FROM departments WHERE id=? AND is_active=1",
            (department_id,)
        ).fetchone()
        if not department:
            return jsonify(success=False, message="Departemen tidak ditemukan atau tidak aktif."), 400

        employee = conn.execute(
            "SELECT id,role,department_id,is_active FROM users WHERE id=?",
            (user_id,)
        ).fetchone()
        if (not employee or not employee["is_active"]
                or employee["department_id"] != department_id):
            return jsonify(
                success=False,
                message="Approver harus karyawan aktif dari departemen yang dipilih."
            ), 400

        if employee["role"] not in (level, "ADMIN"):
            return jsonify(
                success=False,
                message=f"Role akun harus {LEVEL_LABELS[level]} ({level}) atau ADMIN."
            ), 400

        existing = conn.execute("""
            SELECT id,is_active FROM department_approvers
            WHERE department_id=? AND approval_level=? AND user_id=?
        """, (department_id, level, user_id)).fetchone()

        if existing and existing["is_active"]:
            return jsonify(success=False, message="Karyawan tersebut sudah menjadi approver pada level ini."), 409

        conn.execute("""
            INSERT INTO department_approvers
                (department_id,approval_level,user_id,is_active,created_by)
            VALUES(?,?,?,1,?)
            ON CONFLICT(department_id,approval_level,user_id)
            DO UPDATE SET is_active=1,created_by=excluded.created_by,
                          effective_until=NULL
        """, (department_id, level, user_id, user["id"]))

        conn.execute("""
            INSERT INTO ss_activity_logs(actor_id,action,description,metadata_json)
            VALUES(?,?,?,?)
        """, (
            user["id"], "ADD_APPROVER",
            f"Approver {LEVEL_LABELS[level]} ditambahkan",
            json.dumps({
                "department_id": department_id,
                "approval_level": level,
                "user_id": user_id
            })
        ))

    return jsonify(
        success=True,
        message=f"Approver {LEVEL_LABELS[level]} berhasil ditambahkan."
    ), 201


@approvals_bp.post("/assignments")
@require_user
def add_assignment(user):
    if not _is_admin(user):
        return jsonify(success=False, message="Hanya Admin yang dapat mengatur approver."), 403
    return _save_assignment_record(user, request.get_json(silent=True) or {})


@approvals_bp.put("/assignments")
@require_user
def save_assignment(user):
    # Backward-compatible alias: PUT now adds/reactivates one assignment.
    # It deliberately does not deactivate other approvers or rewrite in-flight tasks.
    if not _is_admin(user):
        return jsonify(success=False, message="Hanya Admin yang dapat mengatur approver."), 403
    return _save_assignment_record(user, request.get_json(silent=True) or {})


@approvals_bp.delete("/assignments")
@approvals_bp.delete("/assignments/<int:assignment_id>")
@require_user
def remove_assignment(user, assignment_id=None):
    """Soft-disable an assignment; supports both v35 and legacy v34 URL shapes."""
    if not _is_admin(user):
        return jsonify(success=False, message="Hanya Admin yang dapat mengatur approver."), 403

    if assignment_id is None:
        try:
            department_id = int(request.args.get("department_id"))
            user_id = int(request.args.get("user_id"))
        except (TypeError, ValueError):
            return jsonify(success=False, message="Parameter departemen dan karyawan wajib diisi."), 400
        level = str(request.args.get("approval_level") or "").upper()
        if level not in LEVELS:
            return jsonify(success=False, message="Level approval tidak valid."), 400

    with get_db_connection() as conn:
        if assignment_id is not None:
            legacy_assignment = conn.execute("""
                SELECT department_id,approval_level,user_id
                FROM department_approvers
                WHERE id=? AND is_active=1
            """, (assignment_id,)).fetchone()
            if not legacy_assignment:
                return jsonify(success=False, message="Penugasan approver tidak ditemukan atau sudah nonaktif."), 404
            department_id = int(legacy_assignment["department_id"])
            level = str(legacy_assignment["approval_level"]).upper()
            user_id = int(legacy_assignment["user_id"])

        assignment = conn.execute("""
            SELECT id FROM department_approvers
            WHERE department_id=? AND approval_level=? AND user_id=? AND is_active=1
        """, (department_id, level, user_id)).fetchone()
        if not assignment:
            return jsonify(success=False, message="Approver aktif tidak ditemukan."), 404

        active_count = conn.execute("""
            SELECT COUNT(*) AS n FROM department_approvers
            WHERE department_id=? AND approval_level=? AND is_active=1
        """, (department_id, level)).fetchone()["n"]
        if active_count <= 1:
            return jsonify(
                success=False,
                message="Tidak dapat menghapus approver terakhir pada level ini. Tambahkan pengganti terlebih dahulu."
            ), 409

        # Soft-disable only the selected assignment. Existing approval tasks and
        # their audit history remain untouched.
        conn.execute("""
            UPDATE department_approvers
            SET is_active=0,effective_until=CURRENT_TIMESTAMP
            WHERE id=?
        """, (assignment["id"],))

        conn.execute("""
            INSERT INTO ss_activity_logs(actor_id,action,description,metadata_json)
            VALUES(?,?,?,?)
        """, (
            user["id"], "REMOVE_APPROVER",
            f"Approver {LEVEL_LABELS[level]} dinonaktifkan",
            json.dumps({
                "department_id": department_id,
                "approval_level": level,
                "user_id": user_id
            })
        ))

    return jsonify(
        success=True,
        message=f"Approver {LEVEL_LABELS[level]} berhasil dihapus dari penugasan."
    ), 200


@approvals_bp.get("/<int:submission_id>/history")
@require_user
def approval_history(user, submission_id):
    with get_db_connection() as conn:
        submission = conn.execute("""
            SELECT s.submitted_by,s.department_id,u.role AS submitter_role
            FROM ss_submissions s LEFT JOIN users u ON u.id=s.submitted_by
            WHERE s.id=?
        """, (submission_id,)).fetchone()
        if not submission:
            return jsonify(success=False, message="Suggestion tidak ditemukan."), 404
        allowed = _is_admin(user) or submission["submitted_by"] == user["id"]
        if not allowed:
            allowed = conn.execute(
                "SELECT 1 FROM ss_contributors WHERE submission_id=? AND user_id=?", (submission_id, user["id"])).fetchone() is not None
        if not allowed:
            allowed = conn.execute("""
                SELECT 1 FROM ss_approval_recipients ar JOIN ss_approvals a ON a.id=ar.approval_id
                WHERE a.submission_id=? AND ar.reviewer_id=?
            """, (submission_id, user["id"])).fetchone() is not None
        if not allowed and user["role"] == "LEADER":
            allowed = submission["department_id"] == user["department_id"]
        if not allowed:
            return jsonify(success=False, message="Anda tidak memiliki akses ke riwayat approval."), 403
        rows = conn.execute("""
            SELECT h.id,h.approval_level,h.reviewer_id,u.full_name AS reviewer_name,
                   h.decision,h.note,h.decided_at,h.created_at
            FROM ss_approval_history h LEFT JOIN users u ON u.id=h.reviewer_id
            WHERE h.submission_id=? ORDER BY h.id
        """, (submission_id,)).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["approval_label"] = LEVEL_LABELS.get(item["approval_level"], item["approval_level"])
        result.append(item)
    return jsonify(success=True, data=result, submitter_role=submission["submitter_role"]), 200


@approvals_bp.post("/<int:submission_id>/decision")
@require_user
def decide(user, submission_id):
    data = request.get_json(silent=True) or {}
    decision = str(data.get("decision") or "").upper()
    note = str(data.get("note") or "").strip()
    if decision not in ("APPROVED", "REVISION", "REJECTED"):
        return jsonify(success=False, message="Keputusan tidak valid."), 400
    if decision in ("REVISION", "REJECTED") and not note:
        return jsonify(success=False, message="Catatan wajib diisi untuk revisi atau penolakan."), 400

    with get_db_connection() as conn:
        submission = conn.execute("SELECT * FROM ss_submissions WHERE id=?", (submission_id,)).fetchone()
        if not submission:
            return jsonify(success=False, message="Suggestion tidak ditemukan."), 404

        approval = conn.execute("""
            SELECT a.* FROM ss_approvals a
            WHERE a.submission_id=? AND a.decision='PENDING'
              AND a.approval_level=?
            ORDER BY a.id
            LIMIT 1
        """, (
            submission_id,
            next((level for level, expected in EXPECTED_STATUS.items()
                  if expected == str(submission["status"] or "").upper()), ""),
        )).fetchone()
        if not approval:
            return jsonify(success=False, message="Tidak ada tahap approval aktif untuk suggestion ini."), 403

        level = approval["approval_level"]

        if not _is_current_routed_reviewer(conn, submission, level, user["id"]):
            return jsonify(
                success=False,
                message="Anda bukan approver yang ditugaskan pada jalur approval aktif untuk suggestion ini."
            ), 403

        if str(submission["status"] or "").upper() != EXPECTED_STATUS.get(level):
            return jsonify(success=False, message="Tahap approval ini belum aktif atau status suggestion sudah berubah."), 409

        previous = conn.execute("""
            SELECT approval_level,decision FROM ss_approvals
            WHERE submission_id=?
              AND CASE approval_level WHEN 'LEADER' THEN 1 WHEN 'SUPERVISOR' THEN 2 ELSE 3 END
                < CASE ? WHEN 'LEADER' THEN 1 WHEN 'SUPERVISOR' THEN 2 ELSE 3 END
        """, (submission_id, level)).fetchall()
        if any(r["decision"] != "APPROVED" for r in previous):
            return jsonify(success=False, message="Tahap sebelumnya belum disetujui."), 409

        weighted_assessment = None
        if (
            decision == "APPROVED"
            and level == "SUPERVISOR"
            and _requires_weighted_assessment(conn, submission)
        ):
            try:
                weighted_assessment = _build_weighted_assessment(
                    conn, submission, data.get("assessment")
                )
            except ValueError as exc:
                return jsonify(success=False, message=str(exc)), 400

        updated = conn.execute("""
            UPDATE ss_approvals SET decision=?,reviewer_id=?,note=?,decided_at=CURRENT_TIMESTAMP
            WHERE id=? AND decision='PENDING'
        """, (decision, user["id"], note, approval["id"]))
        if updated.rowcount != 1:
            return jsonify(success=False, message="Tahap ini sudah diputuskan approver lain."), 409

        conn.execute("""
            INSERT INTO ss_approval_history(submission_id,approval_level,reviewer_id,decision,note,decided_at)
            VALUES(?,?,?,?,?,CURRENT_TIMESTAMP)
        """, (submission_id, level, user["id"], decision, note))

        if weighted_assessment is not None:
            _store_weighted_assessment(
                conn, submission_id, user["id"], weighted_assessment
            )

        if decision == "REVISION":
            snapshot = {
                "submission": dict(submission),
                "aspects": [dict(x) for x in conn.execute("SELECT aspect FROM ss_submission_aspects WHERE submission_id=?", (submission_id,)).fetchall()],
                "indicators": [dict(x) for x in conn.execute("SELECT * FROM ss_result_indicators WHERE submission_id=?", (submission_id,)).fetchall()],
                "contributors": [dict(x) for x in conn.execute("SELECT user_id,contribution_note FROM ss_contributors WHERE submission_id=?", (submission_id,)).fetchall()]
            }
            revision_no = conn.execute(
                "SELECT COALESCE(MAX(revision_no),0)+1 AS n FROM ss_revision_history WHERE submission_id=?", (submission_id,)).fetchone()["n"]
            conn.execute("""
                INSERT INTO ss_revision_history(submission_id,revision_no,changed_by,change_note,snapshot_json)
                VALUES(?,?,?,?,?)
            """, (submission_id, revision_no, user["id"], note, json.dumps(snapshot, default=str)))

        if decision == "APPROVED":
            if level == "SUPERVISOR":
                manager_stage = conn.execute("""
                    SELECT id FROM ss_approvals
                    WHERE submission_id=? AND approval_level='MANAGER'
                """, (submission_id,)).fetchone()
                if manager_stage:
                    new_status = "WAITING_MANAGER"
                    conn.execute(
                        "UPDATE ss_submissions SET status=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                        (new_status, submission_id)
                    )
                else:
                    new_status = "APPROVED_FINAL"
                    conn.execute("""
                        UPDATE ss_submissions
                        SET status=?,final_approved_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP
                        WHERE id=?
                    """, (new_status, submission_id))
            elif level == "MANAGER":
                new_status = "APPROVED_FINAL"
                conn.execute("""
                    UPDATE ss_submissions
                    SET status=?,final_approved_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP
                    WHERE id=?
                """, (new_status, submission_id))
            else:
                new_status = NEXT_STATUS[level]
                conn.execute("UPDATE ss_submissions SET status=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                             (new_status, submission_id))

            if new_status == "APPROVED_FINAL":
                latest_assessment = conn.execute("""
                    SELECT id FROM ss_kpi_assessments
                    WHERE submission_id=?
                    ORDER BY assessment_version DESC LIMIT 1
                """, (submission_id,)).fetchone()
                if latest_assessment:
                    assessed_members = conn.execute("""
                        SELECT user_id,awarded_points
                        FROM ss_kpi_assessment_members WHERE assessment_id=?
                    """, (latest_assessment["id"],)).fetchall()
                    for member in assessed_members:
                        if float(member["awarded_points"]) <= 0:
                            continue
                        if _has_existing_kpi_points(conn, submission_id, member["user_id"]):
                            continue
                        conn.execute("""
                            INSERT OR IGNORE INTO ss_kpi_points(submission_id,user_id,points,reason)
                            VALUES(?,?,?,'WEIGHTED_FINAL_APPROVAL')
                        """, (submission_id, member["user_id"], member["awarded_points"]))
                else:
                    members = {int(submission["submitted_by"])}
                    members.update(int(m["user_id"]) for m in conn.execute(
                        "SELECT user_id FROM ss_contributors WHERE submission_id=?", (submission_id,)).fetchall())
                    for member_id in sorted(members):
                        if _has_existing_kpi_points(conn, submission_id, member_id):
                            continue
                        conn.execute("""
                            INSERT OR IGNORE INTO ss_kpi_points(submission_id,user_id,points,reason)
                            VALUES(?,?,1,'FINAL_APPROVAL')
                        """, (submission_id, member_id))
        elif decision == "REVISION":
            new_status = "REVISION_REQUESTED"
            conn.execute("UPDATE ss_submissions SET status=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                         (new_status, submission_id))
        else:
            new_status = "REJECTED"
            conn.execute("UPDATE ss_submissions SET status=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                         (new_status, submission_id))

        conn.execute("""
            INSERT INTO ss_activity_logs(submission_id,actor_id,action,description,metadata_json)
            VALUES(?,?,?,?,?)
        """, (submission_id, user["id"], "APPROVAL_" + decision,
              f"{LEVEL_LABELS[level]}: {decision}",
              json.dumps({"level": level, "note": note})))
    return jsonify(success=True, message=f"Keputusan {LEVEL_LABELS[level]} berhasil disimpan.",
                   data={"status": new_status}), 200


def _historical_assessment_rows(conn, user):
    rows = conn.execute("""
        SELECT s.id AS submission_id,s.ss_number,s.title,s.submitted_by,
               s.department_id,s.final_approved_at,s.created_at,
               u.full_name AS submitter_name,d.name AS department_name
        FROM ss_submissions s
        JOIN users u ON u.id=s.submitted_by
        LEFT JOIN departments d ON d.id=s.department_id
        WHERE s.status='APPROVED_FINAL'
          AND NOT EXISTS (
              SELECT 1 FROM ss_kpi_assessments a WHERE a.submission_id=s.id
          )
        ORDER BY COALESCE(s.final_approved_at,s.created_at),s.id
    """).fetchall()
    result=[]
    for row in rows:
        item=dict(row)
        if user["role"] != "ADMIN" and not _is_current_routed_reviewer(
            conn, {"submitted_by":row["submitted_by"],"department_id":row["department_id"]},
            "SUPERVISOR", user["id"]
        ):
            continue
        item["members"]=[dict(x) for x in conn.execute("""
            SELECT u.id AS user_id,u.full_name,u.employee_id,
                   CASE WHEN u.id=? THEN 1 ELSE 0 END AS is_submitter
            FROM users u
            WHERE u.id=? OR u.id IN (
                SELECT user_id FROM ss_contributors WHERE submission_id=?
            )
            ORDER BY is_submitter DESC,u.full_name
        """,(row["submitted_by"],row["submitted_by"],row["submission_id"])).fetchall()]
        result.append(item)
    return result


@approvals_bp.get("/historical-assessments")
@require_user
def list_historical_assessments(user):
    if user["role"] not in ("ADMIN","SUPERVISOR"):
        return jsonify(success=False,message="Hanya Supervisor dan Admin yang dapat melihat antrean penilaian historis."),403
    with get_db_connection() as conn:
        rows=_historical_assessment_rows(conn,user)
        if user["role"]=="ADMIN":
            total=conn.execute("""
                SELECT COUNT(*) AS n FROM ss_submissions WHERE status='APPROVED_FINAL'
            """).fetchone()["n"]
            assessed=conn.execute("""
                SELECT COUNT(DISTINCT a.submission_id) AS n
                FROM ss_kpi_assessments a JOIN ss_submissions s ON s.id=a.submission_id
                WHERE s.status='APPROVED_FINAL' AND a.assessment_type='HISTORICAL'
            """).fetchone()["n"]
            return jsonify(success=True,data={"items":rows,"pending_count":len(rows),"approved_final_count":total,"assessed_count":assessed}),200
    return jsonify(success=True,data={"items":rows,"pending_count":len(rows)}),200


@approvals_bp.post("/<int:submission_id>/historical-assessment")
@require_user
def create_historical_assessment(user,submission_id):
    if user["role"]!="SUPERVISOR":
        return jsonify(success=False,message="Penilaian historis hanya dapat dikunci oleh Supervisor."),403
    payload=request.get_json(silent=True) or {}
    with get_db_connection() as conn:
        submission=conn.execute("SELECT * FROM ss_submissions WHERE id=? AND status='APPROVED_FINAL'",(submission_id,)).fetchone()
        if not submission:
            return jsonify(success=False,message="SS tidak ditemukan atau belum berstatus APPROVED_FINAL."),404
        if not _is_current_routed_reviewer(conn,submission,"SUPERVISOR",user["id"]):
            return jsonify(success=False,message="Anda bukan Supervisor pada jalur SS ini."),403
        if conn.execute("SELECT 1 FROM ss_kpi_assessments WHERE submission_id=?",(submission_id,)).fetchone():
            return jsonify(success=False,message="SS ini sudah memiliki penilaian. Gunakan proses koreksi dengan alasan."),409
        try:
            assessment=_build_weighted_assessment(conn,submission,payload.get("assessment"))
        except ValueError as exc:
            return jsonify(success=False,message=str(exc)),400
        # Preserve legacy KPI ledger rows. Reconcile each member's existing
        # points to the newly locked weighted allocation through audited deltas.
        existing = {
            int(row["user_id"]): float(row["points"])
            for row in conn.execute("""
                SELECT user_id,COALESCE(SUM(points),0) AS points
                FROM (
                    SELECT user_id,points
                    FROM ss_kpi_points
                    WHERE submission_id=?
                    UNION ALL
                    SELECT user_id,delta_points AS points
                    FROM ss_kpi_point_adjustments
                    WHERE submission_id=?
                )
                GROUP BY user_id
            """, (submission_id,submission_id)).fetchall()
        }
        assessment_id=_store_weighted_assessment(conn,submission_id,user["id"],assessment,"HISTORICAL")
        if existing:
            # Legacy points already exist: reconcile the current ledger balance
            # to the new weighted allocation without rewriting historical rows.
            for uid in sorted(set(existing) | set(assessment["awarded"])):
                delta=round(float(assessment["awarded"].get(uid,0))-existing.get(uid,0),2)
                if abs(delta)>0.00001:
                    conn.execute("""
                        INSERT INTO ss_kpi_point_adjustments(
                            submission_id,user_id,delta_points,reason,assessment_id,created_by
                        ) VALUES(?,?,?,?,?,?)
                    """,(submission_id,uid,delta,"Rekonsiliasi penilaian KPI historis berbobot",assessment_id,user["id"]))
        else:
            # No legacy ledger: use the normal historical award path.
            for uid,points in assessment["awarded"].items():
                if points>0:
                    conn.execute("""
                        INSERT INTO ss_kpi_points(submission_id,user_id,points,reason)
                        VALUES(?,?,?,'HISTORICAL_WEIGHTED_ASSESSMENT')
                    """,(submission_id,uid,points))
        conn.execute("""
            INSERT INTO ss_activity_logs(submission_id,actor_id,action,description,metadata_json)
            VALUES(?,?,'HISTORICAL_KPI_ASSESSED','Penilaian KPI historis dikunci',?)
        """,(submission_id,user["id"],json.dumps({"assessment_id":assessment_id,"total_score":assessment["total_score"]})))
    return jsonify(success=True,message="Penilaian historis berhasil dikunci dan poin dicatat.",data={"assessment_id":assessment_id,"total_score":assessment["total_score"]}),200


@approvals_bp.post("/<int:submission_id>/assessment-correction")
@require_user
def correct_weighted_assessment(user,submission_id):
    if user["role"]!="SUPERVISOR":
        return jsonify(success=False,message="Koreksi penilaian hanya dapat dilakukan Supervisor."),403
    payload=request.get_json(silent=True) or {}
    reason=str(payload.get("reason") or "").strip()
    if len(reason)<10:
        return jsonify(success=False,message="Alasan koreksi wajib diisi minimal 10 karakter."),400
    with get_db_connection() as conn:
        submission=conn.execute("SELECT * FROM ss_submissions WHERE id=? AND status='APPROVED_FINAL'",(submission_id,)).fetchone()
        if not submission:
            return jsonify(success=False,message="SS tidak ditemukan atau belum final."),404
        if not _is_current_routed_reviewer(conn,submission,"SUPERVISOR",user["id"]):
            return jsonify(success=False,message="Anda bukan Supervisor pada jalur SS ini."),403
        previous=conn.execute("""
            SELECT id FROM ss_kpi_assessments WHERE submission_id=?
            ORDER BY assessment_version DESC LIMIT 1
        """,(submission_id,)).fetchone()
        if not previous:
            return jsonify(success=False,message="Belum ada penilaian yang dapat dikoreksi."),409
        try:
            assessment=_build_weighted_assessment(conn,submission,payload.get("assessment"))
        except ValueError as exc:
            return jsonify(success=False,message=str(exc)),400
        old={int(x["user_id"]):float(x["awarded_points"]) for x in conn.execute(
            "SELECT user_id,awarded_points FROM ss_kpi_assessment_members WHERE assessment_id=?",(previous["id"],)).fetchall()}
        assessment_id=_store_weighted_assessment(conn,submission_id,user["id"],assessment,"CORRECTION",reason)
        new=assessment["awarded"]
        for uid in sorted(set(old)|set(new)):
            delta=round(float(new.get(uid,0))-old.get(uid,0),2)
            if abs(delta)>0.00001:
                conn.execute("""
                    INSERT INTO ss_kpi_point_adjustments(
                        submission_id,user_id,delta_points,reason,assessment_id,created_by
                    ) VALUES(?,?,?,?,?,?)
                """,(submission_id,uid,delta,reason,assessment_id,user["id"]))
        conn.execute("""
            INSERT INTO ss_activity_logs(submission_id,actor_id,action,description,metadata_json)
            VALUES(?,?,'KPI_ASSESSMENT_CORRECTED','Koreksi penilaian KPI dengan audit trail',?)
        """,(submission_id,user["id"],json.dumps({"assessment_id":assessment_id,"previous_assessment_id":previous["id"],"reason":reason})))
    return jsonify(success=True,message="Koreksi berhasil disimpan sebagai versi baru. Riwayat dan penyesuaian poin tetap tercatat.",data={"assessment_id":assessment_id,"total_score":assessment["total_score"]}),200


@approvals_bp.get("/assessment-history")
@require_user
def list_assessment_history(user):
    if user["role"] not in ("ADMIN","SUPERVISOR"):
        return jsonify(success=False,message="Hanya Supervisor dan Admin yang dapat melihat histori penilaian."),403
    with get_db_connection() as conn:
        rows=conn.execute("""
            SELECT s.id AS submission_id,s.ss_number,s.title,s.submitted_by,s.department_id,
                   s.final_approved_at,u.full_name AS submitter_name,
                   a.id AS assessment_id,a.assessment_version,a.impact_score,a.effort_score,
                   a.sustainability_score,a.total_score,a.assessment_note,a.assessment_type,
                   a.revision_reason,a.locked_at,reviewer.full_name AS reviewer_name
            FROM ss_submissions s
            JOIN users u ON u.id=s.submitted_by
            JOIN ss_kpi_assessments a ON a.submission_id=s.id
            LEFT JOIN users reviewer ON reviewer.id=a.reviewer_id
            WHERE s.status='APPROVED_FINAL'
            ORDER BY a.locked_at DESC,s.id DESC,a.assessment_version DESC
        """).fetchall()
        items=[]
        for row in rows:
            if user["role"]!="ADMIN" and not _is_current_routed_reviewer(
                conn,{"submitted_by":row["submitted_by"],"department_id":row["department_id"]},
                "SUPERVISOR",user["id"]
            ):
                continue
            item=dict(row)
            item["is_latest"] = conn.execute(
                "SELECT MAX(assessment_version)=? FROM ss_kpi_assessments WHERE submission_id=?",
                (row["assessment_version"],row["submission_id"])
            ).fetchone()[0] == 1
            item["members"]=[dict(x) for x in conn.execute("""
                SELECT m.user_id,u.full_name,u.employee_id,m.contribution_percent,m.awarded_points
                FROM ss_kpi_assessment_members m JOIN users u ON u.id=m.user_id
                WHERE m.assessment_id=? ORDER BY m.contribution_percent DESC,u.full_name
            """,(row["assessment_id"],)).fetchall()]
            items.append(item)
    return jsonify(success=True,data=items),200
