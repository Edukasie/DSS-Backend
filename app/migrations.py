"""Non-destructive, idempotent SQLite schema upgrades for DSS."""

import sqlite3


def _columns(conn, table_name):
    return {
        row[1]
        for row in conn.execute(
            f"PRAGMA table_info({table_name})"
        ).fetchall()
    }


def _add_column_if_missing(conn, table_name, column_name, definition):
    if column_name not in _columns(conn, table_name):
        conn.execute(
            f"ALTER TABLE {table_name} ADD COLUMN {column_name} {definition}"
        )


def _execute_script(conn, script):
    """Execute SQL statements without executescript's implicit commit."""
    statement_buffer = ""

    for line in script.splitlines(keepends=True):
        statement_buffer += line

        if sqlite3.complete_statement(statement_buffer):
            statement = statement_buffer.strip()
            if statement:
                conn.execute(statement)
            statement_buffer = ""

    if statement_buffer.strip():
        raise ValueError("Incomplete SQL statement in migration script")


def _apply_dss_migrations(conn):
    """Internal migration implementation; transaction managed by caller."""

    # Optional self-service profile image path.
    _add_column_if_missing(conn, "users", "profile_photo", "TEXT")

    submission_columns = {
        "category_id": "INTEGER REFERENCES suggestion_categories(id)",
        "improvement_action": "TEXT",
        "expected_benefit": "TEXT",
        "actual_benefit": "TEXT",
        "updated_at": "TEXT",
        "submitted_at": "TEXT",
        "final_approved_at": "TEXT",
        "created_by": "INTEGER REFERENCES users(id)",
    }

    _execute_script(conn, """
    CREATE TABLE IF NOT EXISTS schema_migrations (
        version TEXT PRIMARY KEY,
        applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS suggestion_categories (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE,
        description TEXT,
        is_active INTEGER NOT NULL DEFAULT 1,
        sort_order INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS department_approvers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        department_id INTEGER NOT NULL REFERENCES departments(id),
        approval_level TEXT NOT NULL CHECK(approval_level IN ('LEADER','SUPERVISOR','MANAGER')),
        user_id INTEGER NOT NULL REFERENCES users(id),
        is_active INTEGER NOT NULL DEFAULT 1,
        effective_from TEXT,
        effective_until TEXT,
        created_by INTEGER REFERENCES users(id),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(department_id, approval_level, user_id)
    );

    CREATE TABLE IF NOT EXISTS ss_attachments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        submission_id INTEGER NOT NULL REFERENCES ss_submissions(id) ON DELETE CASCADE,
        uploaded_by INTEGER REFERENCES users(id),
        original_name TEXT NOT NULL,
        stored_name TEXT NOT NULL UNIQUE,
        relative_path TEXT NOT NULL,
        mime_type TEXT,
        file_size INTEGER,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS ss_revision_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        submission_id INTEGER NOT NULL REFERENCES ss_submissions(id) ON DELETE CASCADE,
        revision_no INTEGER NOT NULL,
        changed_by INTEGER REFERENCES users(id),
        change_note TEXT NOT NULL,
        snapshot_json TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(submission_id, revision_no)
    );

    CREATE TABLE IF NOT EXISTS ss_approval_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        submission_id INTEGER NOT NULL REFERENCES ss_submissions(id) ON DELETE CASCADE,
        approval_level TEXT NOT NULL CHECK(approval_level IN ('LEADER','SUPERVISOR','MANAGER')),
        reviewer_id INTEGER REFERENCES users(id),
        decision TEXT NOT NULL CHECK(decision IN ('PENDING','APPROVED','REJECTED','REVISION')),
        note TEXT,
        decided_at TEXT,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS ss_activity_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        submission_id INTEGER REFERENCES ss_submissions(id) ON DELETE SET NULL,
        actor_id INTEGER REFERENCES users(id),
        action TEXT NOT NULL,
        description TEXT,
        metadata_json TEXT,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS ss_kpi_points (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        submission_id INTEGER NOT NULL REFERENCES ss_submissions(id) ON DELETE CASCADE,
        user_id INTEGER NOT NULL REFERENCES users(id),
        points REAL NOT NULL DEFAULT 1 CHECK(points > 0),
        reason TEXT NOT NULL DEFAULT 'FINAL_APPROVAL',
        awarded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(submission_id, user_id, reason)
    );

    CREATE INDEX IF NOT EXISTS idx_submissions_department_status
        ON ss_submissions(department_id, status);
    CREATE INDEX IF NOT EXISTS idx_approvers_department_level_active
        ON department_approvers(department_id, approval_level, is_active);
    CREATE INDEX IF NOT EXISTS idx_attachments_submission
        ON ss_attachments(submission_id);
    CREATE INDEX IF NOT EXISTS idx_revision_submission
        ON ss_revision_history(submission_id, revision_no);
    CREATE INDEX IF NOT EXISTS idx_approval_history_submission
        ON ss_approval_history(submission_id, created_at);
    CREATE INDEX IF NOT EXISTS idx_activity_submission
        ON ss_activity_logs(submission_id, created_at);
    CREATE INDEX IF NOT EXISTS idx_kpi_user_awarded
        ON ss_kpi_points(user_id, awarded_at);
    """)

    for name, definition in submission_columns.items():
        _add_column_if_missing(conn, "ss_submissions", name, definition)

    form_columns = {
        "location_machine": "TEXT",
        "risk_before": "TEXT",
        "risk_reduced": "TEXT",
        "work_process_before": "TEXT",
        "work_process_after": "TEXT",
    }

    for name, definition in form_columns.items():
        _add_column_if_missing(conn, "ss_submissions", name, definition)

    _execute_script(conn, """
    CREATE TABLE IF NOT EXISTS ss_submission_aspects (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        submission_id INTEGER NOT NULL REFERENCES ss_submissions(id) ON DELETE CASCADE,
        aspect TEXT NOT NULL CHECK(aspect IN (
            'QUALITY','COST','DELIVERY','SAFETY','MORAL','PRODUCTIVITY','ENVIRONMENT'
        )),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(submission_id, aspect)
    );

    CREATE TABLE IF NOT EXISTS ss_result_indicators (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        submission_id INTEGER NOT NULL REFERENCES ss_submissions(id) ON DELETE CASCADE,
        indicator_name TEXT NOT NULL,
        unit TEXT,
        before_value TEXT,
        after_value TEXT,
        saving_value TEXT,
        pic TEXT,
        measured_at TEXT,
        notes TEXT,
        sort_order INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE INDEX IF NOT EXISTS idx_submission_aspects_submission
        ON ss_submission_aspects(submission_id);
    CREATE INDEX IF NOT EXISTS idx_result_indicators_submission
        ON ss_result_indicators(submission_id, sort_order, id);
    """)

    categories = [
        ("Safety", "Keselamatan kerja", 10),
        ("Quality", "Peningkatan kualitas", 20),
        ("Cost Reduction", "Pengurangan biaya", 30),
        ("Productivity", "Peningkatan produktivitas", 40),
        ("Delivery", "Peningkatan ketepatan dan kelancaran delivery", 50),
        ("5S / Environment", "Kerapian, kebersihan, dan lingkungan kerja", 60),
        ("Ergonomic", "Perbaikan ergonomi kerja", 70),
        ("Machine Improvement", "Peningkatan mesin dan peralatan", 80),
        ("Energy Saving", "Penghematan energi", 90),
    ]

    conn.executemany("""
        INSERT INTO suggestion_categories (name, description, sort_order)
        VALUES (?, ?, ?)
        ON CONFLICT(name) DO NOTHING
    """, categories)

    conn.execute(
        "INSERT OR IGNORE INTO schema_migrations (version) VALUES (?)",
        ("001_dss_foundation",)
    )
    conn.execute(
        "INSERT OR IGNORE INTO schema_migrations (version) VALUES (?)",
        ("002_suggestion_form_detail",)
    )

    _execute_script(conn, """
    CREATE TABLE IF NOT EXISTS ss_approvals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        submission_id INTEGER NOT NULL REFERENCES ss_submissions(id) ON DELETE CASCADE,
        approval_level TEXT NOT NULL CHECK(approval_level IN ('LEADER','SUPERVISOR','MANAGER')),
        reviewer_id INTEGER REFERENCES users(id),
        decision TEXT NOT NULL DEFAULT 'PENDING' CHECK(decision IN ('PENDING','APPROVED','REJECTED','REVISION')),
        note TEXT,
        decided_at TEXT,
        UNIQUE(submission_id, approval_level)
    );
    CREATE INDEX IF NOT EXISTS idx_ss_approvals_reviewer_decision
        ON ss_approvals(reviewer_id, decision);
    """)

    conn.execute(
        "INSERT OR IGNORE INTO schema_migrations (version) VALUES (?)",
        ("003_sequential_approval_kasie",)
    )

    _execute_script(conn, """
    CREATE TABLE IF NOT EXISTS ss_approval_recipients (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        approval_id INTEGER NOT NULL REFERENCES ss_approvals(id) ON DELETE CASCADE,
        reviewer_id INTEGER NOT NULL REFERENCES users(id),
        assigned_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(approval_id, reviewer_id)
    );
    CREATE INDEX IF NOT EXISTS idx_approval_recipients_reviewer
        ON ss_approval_recipients(reviewer_id, approval_id);
    """)

    conn.execute("""
        INSERT OR IGNORE INTO ss_approval_recipients(approval_id, reviewer_id)
        SELECT id, reviewer_id
        FROM ss_approvals
        WHERE reviewer_id IS NOT NULL
    """)
    conn.execute(
        "INSERT OR IGNORE INTO schema_migrations (version) VALUES (?)",
        ("004_multi_approver_recipients",)
    )

    _execute_script(conn, """
    CREATE TABLE IF NOT EXISTS ss_routing_assignments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        assignment_type TEXT NOT NULL CHECK(assignment_type IN (
            'EMPLOYEE_KASIE','KASIE_SUPERVISOR','GLOBAL_MANAGER'
        )),
        source_user_id INTEGER REFERENCES users(id),
        target_user_id INTEGER NOT NULL REFERENCES users(id),
        department_id INTEGER REFERENCES departments(id),
        is_active INTEGER NOT NULL DEFAULT 1 CHECK(is_active IN (0,1)),
        created_by INTEGER REFERENCES users(id),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        ended_at TEXT,
        CHECK (
            (assignment_type='GLOBAL_MANAGER' AND source_user_id IS NULL AND department_id IS NULL)
            OR
            (assignment_type IN ('EMPLOYEE_KASIE','KASIE_SUPERVISOR') AND source_user_id IS NOT NULL AND department_id IS NOT NULL)
        ),
        CHECK(source_user_id IS NULL OR source_user_id <> target_user_id)
    );
    CREATE UNIQUE INDEX IF NOT EXISTS uq_active_employee_kasie
        ON ss_routing_assignments(source_user_id)
        WHERE assignment_type='EMPLOYEE_KASIE' AND is_active=1;
    CREATE UNIQUE INDEX IF NOT EXISTS uq_active_kasie_supervisor
        ON ss_routing_assignments(source_user_id)
        WHERE assignment_type='KASIE_SUPERVISOR' AND is_active=1;
    CREATE UNIQUE INDEX IF NOT EXISTS uq_active_global_manager
        ON ss_routing_assignments(assignment_type)
        WHERE assignment_type='GLOBAL_MANAGER' AND is_active=1;
    CREATE INDEX IF NOT EXISTS idx_routing_target_active
        ON ss_routing_assignments(target_user_id, assignment_type, is_active);
    """)

    conn.execute(
        "INSERT OR IGNORE INTO schema_migrations (version) VALUES (?)",
        ("005_explicit_approval_routing",)
    )

    _execute_script(conn, """
    CREATE TABLE IF NOT EXISTS dss_system_settings (
        setting_key TEXT PRIMARY KEY,
        setting_value TEXT NOT NULL,
        updated_by INTEGER REFERENCES users(id),
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    """)

    conn.execute("""
        INSERT OR IGNORE INTO dss_system_settings(setting_key, setting_value)
        VALUES('manager_final_enabled', '0')
    """)
    conn.execute(
        "INSERT OR IGNORE INTO schema_migrations (version) VALUES (?)",
        ("006_workflow_mode_settings",)
    )

    _execute_script(conn, """
    CREATE TABLE IF NOT EXISTS ss_kpi_assessments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        submission_id INTEGER NOT NULL REFERENCES ss_submissions(id) ON DELETE CASCADE,
        assessment_version INTEGER NOT NULL,
        reviewer_id INTEGER NOT NULL REFERENCES users(id),
        impact_score REAL NOT NULL CHECK(impact_score >= 0 AND impact_score <= 5),
        effort_score REAL NOT NULL CHECK(effort_score >= 0 AND effort_score <= 3),
        sustainability_score REAL NOT NULL CHECK(sustainability_score >= 0 AND sustainability_score <= 2),
        total_score REAL NOT NULL CHECK(total_score > 0 AND total_score <= 10),
        assessment_note TEXT,
        locked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(submission_id, assessment_version)
    );

    CREATE TABLE IF NOT EXISTS ss_kpi_assessment_members (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        assessment_id INTEGER NOT NULL REFERENCES ss_kpi_assessments(id) ON DELETE CASCADE,
        user_id INTEGER NOT NULL REFERENCES users(id),
        contribution_percent REAL NOT NULL CHECK(contribution_percent >= 0 AND contribution_percent <= 100),
        awarded_points REAL NOT NULL CHECK(awarded_points >= 0),
        UNIQUE(assessment_id, user_id)
    );

    CREATE INDEX IF NOT EXISTS idx_kpi_assessment_submission
        ON ss_kpi_assessments(submission_id, assessment_version);
    CREATE INDEX IF NOT EXISTS idx_kpi_assessment_member_user
        ON ss_kpi_assessment_members(user_id, assessment_id);
    """)

    conn.execute(
        "INSERT OR IGNORE INTO schema_migrations (version) VALUES (?)",
        ("007_weighted_kpi_assessment",)
    )

    _add_column_if_missing(
        conn, "ss_kpi_assessments",
        "assessment_type",
        "TEXT NOT NULL DEFAULT 'NEW_APPROVAL'"
    )
    _add_column_if_missing(
        conn, "ss_kpi_assessments",
        "revision_reason",
        "TEXT"
    )

    _execute_script(conn, """
    CREATE TABLE IF NOT EXISTS ss_kpi_point_adjustments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        submission_id INTEGER NOT NULL REFERENCES ss_submissions(id),
        user_id INTEGER NOT NULL REFERENCES users(id),
        delta_points REAL NOT NULL CHECK(delta_points <> 0),
        reason TEXT NOT NULL,
        assessment_id INTEGER NOT NULL REFERENCES ss_kpi_assessments(id),
        created_by INTEGER NOT NULL REFERENCES users(id),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE INDEX IF NOT EXISTS idx_kpi_adjustment_user_created
        ON ss_kpi_point_adjustments(user_id, created_at);
    CREATE INDEX IF NOT EXISTS idx_kpi_adjustment_submission
        ON ss_kpi_point_adjustments(submission_id, assessment_id);
    """)

    conn.execute(
        "INSERT OR IGNORE INTO schema_migrations (version) VALUES (?)",
        ("008_historical_kpi_and_adjustments",)
    )


def apply_dss_migrations(conn):
    """Apply all DSS migrations atomically using a SQLite savepoint."""

    # Foreign keys harus aktif sebelum transaksi/savepoint dimulai.
    if not conn.in_transaction:
        conn.execute("PRAGMA foreign_keys = ON")

    foreign_keys_enabled = conn.execute(
        "PRAGMA foreign_keys"
    ).fetchone()[0]

    if not foreign_keys_enabled:
        raise RuntimeError(
            "SQLite foreign keys belum aktif. "
            "Aktifkan PRAGMA foreign_keys sebelum transaksi dimulai."
        )

    conn.execute("SAVEPOINT dss_migrations")

    try:
        _apply_dss_migrations(conn)
    except Exception:
        conn.execute("ROLLBACK TO SAVEPOINT dss_migrations")
        conn.execute("RELEASE SAVEPOINT dss_migrations")
        raise
    else:
        conn.execute("RELEASE SAVEPOINT dss_migrations")
