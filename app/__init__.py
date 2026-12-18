import sqlite3
from contextlib import closing
from pathlib import Path

from flask import Flask, jsonify
from flask_cors import CORS

from config import Config
from app.db import get_db_connection
from app.auth import auth_bp
from app.admin import admin_bp
from app.migrations import apply_dss_migrations
from app.suggestions import suggestions_bp
from app.suggestion_details import suggestion_details_bp
from app.approvals import approvals_bp
from app.kpi import kpi_bp
from app.profile import profile_bp
from app.reports import reports_bp
from app.individual_reports import individual_reports_bp
from app.routing import routing_bp
from app.dashboard import dashboard_bp


def init_database(app):
    db_path = Path(app.config["DATABASE_PATH"])
    db_path.parent.mkdir(parents=True, exist_ok=True)

    schema_path = Path(app.root_path).parent / "database" / "schema.sql"
    seed_path = Path(app.root_path).parent / "database" / "seed.sql"

    with closing(sqlite3.connect(str(db_path))) as conn:
        with conn:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.executescript(schema_path.read_text(encoding="utf-8"))
            apply_dss_migrations(conn)
            if seed_path.exists():
                conn.executescript(seed_path.read_text(encoding="utf-8"))


def create_app():
    app = Flask(__name__)
    app.config.from_object(Config)

    # Accept either the parsed list from config.py or a comma-separated
    # environment value supplied by a hosting WSGI configuration.
    configured_origins = app.config.get("FRONTEND_ORIGINS", [])
    if isinstance(configured_origins, str):
        configured_origins = configured_origins.split(",")
    frontend_origins = [
        str(origin).strip().rstrip("/")
        for origin in configured_origins
        if str(origin).strip()
    ]

    # Match every nested API endpoint. The previous /api/* expression
    # matched only the /api/ prefix and did not cover /api/dashboard/summary.
    CORS(
        app,
        resources={
            r"^/api/.*$": {
                "origins": frontend_origins,
                "methods": ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
                "allow_headers": ["Authorization", "Content-Type"],
                "max_age": 600,
            }
        },
        supports_credentials=True,
    )

    app.register_blueprint(auth_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(suggestions_bp)
    app.register_blueprint(suggestion_details_bp)
    app.register_blueprint(approvals_bp)
    app.register_blueprint(kpi_bp)
    app.register_blueprint(profile_bp)
    app.register_blueprint(reports_bp)
    app.register_blueprint(individual_reports_bp)
    app.register_blueprint(routing_bp)
    app.register_blueprint(dashboard_bp)

    init_database(app)

    @app.get("/api/health")
    def health():
        try:
            with get_db_connection() as conn:
                conn.execute("SELECT 1").fetchone()

            return jsonify(
                success=True,
                application="DSS API",
                status="online",
                database="connected"
            ), 200

        except Exception:
            app.logger.exception("DSS health check failed")
            return jsonify(
                success=False,
                application="DSS API",
                status="degraded",
                database="disconnected"
            ), 503

    return app
