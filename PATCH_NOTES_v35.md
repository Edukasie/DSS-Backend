# DSS Backend v35 — Explicit Approval Routing

## Release Scope

This release introduces explicit Employee → KaSie → Supervisor → Manager approval routing.

The changes were prepared and validated in a separate staging environment. They have NOT been deployed to PythonAnywhere production and have NOT modified the production database.

## Files Changed

- `app/migrations.py`
- `app/approvals.py`
- `app/suggestions.py`
- `app/suggestion_details.py`
- `app/individual_reports.py`
- `app/__init__.py`
- `app/routing.py` (new)

## Approval Routing Model

- `EMPLOYEE_KASIE`: Each Employee has exactly one active KaSie assignment.
- `KASIE_SUPERVISOR`: Each KaSie has exactly one active Supervisor assignment. A Supervisor may supervise multiple KaSie.
- `GLOBAL_MANAGER`: Exactly one active Manager is assigned globally across departments.
- An Employee cannot be assigned to a KaSie until that KaSie has an active Supervisor assignment.
- Reassignment deactivates the previous mapping and creates a new record. Assignment history is retained.
- Existing pending approval recipient records are not silently rewritten when reporting lines change.
- KaSie can view SS within the same department, but department-wide visibility does not grant editing or approval rights.
- A KaSie submitting their own SS skips the KaSie approval stage and proceeds to Supervisor, then Manager.
- For multiple recipients at an approval stage, the first valid decision completes that stage.

## New API

- `GET /api/approvals/routing` — Admin only; returns people, departments, and active routing assignments.
- `PUT /api/approvals/routing` — Admin only; creates or changes a routing assignment.

Example request payloads:

```json
{"assignment_type":"KASIE_SUPERVISOR","source_user_id":12,"target_user_id":18}
{"assignment_type":"EMPLOYEE_KASIE","source_user_id":31,"target_user_id":12}
{"assignment_type":"GLOBAL_MANAGER","target_user_id":4}


Kirim hasilnya ke sini. Kalau bersih, kita sudah bisa masuk ke keputusan final pembuatan **merge commit v35**. Tetap belum ada push, merge ke `main`, atau deployment production tanpa persetujuan kang.

cd /home/singgihedu/DSS-v35-conflict-check

cat > PATCH_NOTES_v35.md <<'EOF'
# DSS Backend v35 — Explicit Approval Routing

## Release Scope
This release introduces Employee → KaSie → Supervisor → Manager approval routing.

The changes were prepared and validated in a separate staging environment. They have NOT been deployed to PythonAnywhere production and have NOT modified the production database.

## Files Changed
- app/migrations.py
- app/approvals.py
- app/suggestions.py
- app/suggestion_details.py
- app/individual_reports.py
- app/__init__.py
- app/routing.py (new)

## Approval Routing Model
- EMPLOYEE_KASIE: Each Employee has exactly one active KaSie assignment.
- KASIE_SUPERVISOR: Each KaSie has exactly one active Supervisor assignment. A Supervisor may supervise multiple KaSie.
- GLOBAL_MANAGER: Exactly one active Manager is assigned globally across departments.
- An Employee cannot be assigned to a KaSie until that KaSie has an active Supervisor assignment.
- Reassignment deactivates the previous mapping and creates a new record. Assignment history is retained.
- Existing pending approval recipient records are not silently rewritten when reporting lines change.
- KaSie can view SS within the same department, but department-wide visibility does not grant editing or approval rights.
- A KaSie submitting their own SS skips the KaSie approval stage and proceeds to Supervisor, then Manager.
- For multiple recipients at an approval stage, the first valid decision completes that stage.

## New API
- GET /api/approvals/routing — Admin only; returns people, departments, and active routing assignments.
- PUT /api/approvals/routing — Admin only; creates or changes a routing assignment.

Example request payloads:

    {"assignment_type":"KASIE_SUPERVISOR","source_user_id":12,"target_user_id":18}
    {"assignment_type":"EMPLOYEE_KASIE","source_user_id":31,"target_user_id":12}
    {"assignment_type":"GLOBAL_MANAGER","target_user_id":4}

Configure KaSie → Supervisor before Employee → KaSie.

## Database Migration
Adds migration 005_explicit_approval_routing and table ss_routing_assignments.
The migration is idempotent. Existing assignment and approval records are preserved.
Migration 004 provides multi-recipient approval support through ss_approval_recipients.

## Verification Completed
The following checks were completed in the isolated v35 staging environment:
- Python compilation passed for the backend.
- Migration 005 applied successfully; database integrity check returned ok.
- Routing API authorization checks passed.
- Routing assignment, reassignment, validation, and assignment-history checks passed.
- Employee submission followed KaSie → Supervisor → Manager.
- KaSie submission correctly skipped the KaSie stage and followed Supervisor → Manager.
- Unauthorized KaSie approval was rejected.
- Department-wide KaSie read-only access was verified.
- Sequential approval reached APPROVED_FINAL for both Employee and KaSie submissions.
- Multiple-recipient first-valid-decision behavior was retained.
- Git conflict resolution, staged whitespace checks, and recipient-column reference checks passed.
- Frontend JavaScript parsing was checked separately in Edukasie/DSS-IFM PR #4.

## Release Status and Remaining Work
- Backend v35 has passed the described staging checks.
- Backend changes have NOT yet been deployed to PythonAnywhere production.
- Frontend PR #4 has NOT yet been merged or deployed to GitHub Pages.
- Production database has NOT been migrated or modified.
- Production deployment must be performed separately after release approval and backup.

The matching frontend change is tracked separately in Edukasie/DSS-IFM PR #4 and consumes /api/approvals/routing.
