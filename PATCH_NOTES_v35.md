# DSS Backend v35 — explicit approval routing

This patch is based on the backend source snapshot supplied from PythonAnywhere (`DSS-Backend-source.zip`). It is a staging patch only. It has NOT been deployed to PythonAnywhere and does NOT alter the production database.

## Files

Copy these files into the backend repository, preserving paths:

- `app/migrations.py`
- `app/approvals.py`
- `app/suggestions.py`
- `app/suggestion_details.py`
- `app/individual_reports.py`
- `app/__init__.py`
- `app/routing.py` (new)

## New routing model

- `EMPLOYEE_KASIE`: one active mapping per Employee.
- `KASIE_SUPERVISOR`: one active mapping per KaSie; one Supervisor can own several KaSie mappings.
- `GLOBAL_MANAGER`: exactly one active Manager across all departments.
- Reassignment deactivates the previous mapping and inserts a new row; assignment history is retained.
- An Employee cannot be mapped to a KaSie until that KaSie has a Supervisor mapping.
- Existing pending approval recipient rows are not silently rewritten when reporting lines change.

## New API

- `GET /api/approvals/routing` — Admin only; returns people, departments, and active routing assignments.
- `PUT /api/approvals/routing` — Admin only; saves one routing assignment.

Request examples:

```json
{"assignment_type":"KASIE_SUPERVISOR","source_user_id":12,"target_user_id":18}
{"assignment_type":"EMPLOYEE_KASIE","source_user_id":31,"target_user_id":12}
{"assignment_type":"GLOBAL_MANAGER","target_user_id":4}
```

For Employee → KaSie, the KaSie must already have an active Supervisor mapping. Configure KaSie → Supervisor first.

## Migration

Adds migration `005_explicit_approval_routing` and table `ss_routing_assignments`. It is idempotent and preserves prior assignment/approval records.

## Verification performed

- Python syntax compilation passed for all backend `.py` files.
- SQLite migration 005 applied twice successfully (idempotency).
- SQLite smoke tests passed for Employee → KaSie → Supervisor routing, KaSie submitter bypass to Supervisor, global Manager selection, and unique active assignment constraints.
- Fixed supervisor resolver SQL ordering to use the derived-table alias (`routed.full_name`).
- Frontend JavaScript parsed successfully in the separate `Edukasie/DSS-IFM` PR #4; new control IDs are present.

## Not yet verified

- Full Flask endpoint/integration tests have NOT been run in this environment because Flask and flask-cors are not installed here.
- The patch and frontend PR have NOT been deployed to PythonAnywhere or GitHub Pages.
- Existing production data has NOT been migrated or modified.

The matching frontend change is tracked separately in `Edukasie/DSS-IFM` PR #4 and consumes `/api/approvals/routing`. Do not merge or deploy either side until backend and frontend pass end-to-end staging tests.
