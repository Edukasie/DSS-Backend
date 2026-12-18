"""Individual A4 portrait PDF export for a single DSS suggestion."""
from datetime import datetime
from functools import wraps
from pathlib import Path
import json
import os
from xml.sax.saxutils import escape

from flask import Blueprint, current_app, jsonify, send_file
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    Image, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate,
    Spacer, Table, TableStyle
)

from app.auth import get_current_user
from app.db import get_db_connection

individual_reports_bp = Blueprint(
    "individual_reports", __name__, url_prefix="/api/reports"
)

NAVY = colors.HexColor("#17324D")
TEAL = colors.HexColor("#147D70")
PALE = colors.HexColor("#EAF1F5")
GRID = colors.HexColor("#CCD6DF")
MUTED = colors.HexColor("#5C6B78")


def require_user(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = get_current_user()
        if not user:
            return jsonify(success=False, message="Sesi tidak valid atau sudah berakhir."), 401
        return fn(user, *args, **kwargs)
    return wrapper


def _paragraph(value, style):
    text = "-" if value is None or str(value).strip() == "" else str(value)
    text = escape(text).replace("\r\n", "\n").replace("\n", "<br/>")
    return Paragraph(text, style)


def _can_access(conn, user, submission_id):
    if user["role"] == "ADMIN":
        return True
    row = conn.execute("""
        SELECT 1
        FROM ss_submissions s
        WHERE s.id = ? AND (
            s.submitted_by = ?
            OR EXISTS (
                SELECT 1 FROM ss_contributors c
                WHERE c.submission_id=s.id AND c.user_id=?
            )
            OR EXISTS (
                SELECT 1
                FROM ss_approvals a
                LEFT JOIN ss_approval_recipients ar ON ar.approval_id=a.id
                WHERE a.submission_id=s.id
                  AND (a.reviewer_id=? OR ar.reviewer_id=?)
            )
            OR (?='LEADER' AND s.department_id=(SELECT department_id FROM users WHERE id=?))
            OR (?='SUPERVISOR')
        )
    """, (submission_id, user["id"], user["id"], user["id"], user["id"], user["role"], user["id"], user["role"])).fetchone()
    return bool(row)


@individual_reports_bp.get("/suggestions/<int:submission_id>.pdf")
@require_user
def export_individual_pdf(user, submission_id):
    with get_db_connection() as conn:
        if not _can_access(conn, user, submission_id):
            return jsonify(
                success=False,
                message="Suggestion tidak ditemukan atau Anda tidak memiliki akses."
            ), 404

        row = conn.execute("""
            SELECT s.*, d.name AS department_name, u.full_name AS submitter_name,
                   u.employee_id AS submitter_employee_id,
                   cat.name AS category_name
            FROM ss_submissions s
            LEFT JOIN departments d ON d.id=s.department_id
            LEFT JOIN users u ON u.id=s.submitted_by
            LEFT JOIN suggestion_categories cat ON cat.id=s.category_id
            WHERE s.id=?
        """, (submission_id,)).fetchone()
        if not row:
            return jsonify(success=False, message="Suggestion tidak ditemukan."), 404
        suggestion = dict(row)

        contributors = [dict(r) for r in conn.execute("""
            SELECT u.employee_id, u.full_name, c.contribution_note
            FROM ss_contributors c JOIN users u ON u.id=c.user_id
            WHERE c.submission_id=?
            ORDER BY CASE WHEN u.id=? THEN 0 ELSE 1 END, u.full_name COLLATE NOCASE
        """, (submission_id, suggestion["submitted_by"])).fetchall()]

        details = conn.execute("""
            SELECT location_machine, risk_before, risk_reduced,
                   work_process_before, work_process_after
            FROM ss_submissions WHERE id=?
        """, (submission_id,)).fetchone()
        aspects = [r["aspect"] for r in conn.execute("""
            SELECT aspect FROM ss_submission_aspects
            WHERE submission_id=? ORDER BY aspect
        """, (submission_id,)).fetchall()]
        indicators = [dict(r) for r in conn.execute("""
            SELECT indicator_name, unit, before_value, after_value,
                   saving_value, pic, measured_at, notes
            FROM ss_result_indicators
            WHERE submission_id=? ORDER BY sort_order,id
        """, (submission_id,)).fetchall()]
        approvals = [dict(r) for r in conn.execute("""
            SELECT h.approval_level, h.decision, h.note, h.decided_at,
                   h.created_at, u.full_name AS reviewer_name
            FROM ss_approval_history h
            LEFT JOIN users u ON u.id=h.reviewer_id
            WHERE h.submission_id=?
            ORDER BY h.id
        """, (submission_id,)).fetchall()]
        attachments = [dict(r) for r in conn.execute("""
            SELECT id, original_name, stored_name, relative_path, mime_type
            FROM ss_attachments WHERE submission_id=? ORDER BY id
        """, (submission_id,)).fetchall()]
        upload_types = {}
        for log in conn.execute("""
            SELECT metadata_json FROM ss_activity_logs
            WHERE submission_id=? AND action='UPLOAD_ATTACHMENT'
        """, (submission_id,)).fetchall():
            try:
                meta = json.loads(log["metadata_json"] or "{}")
                upload_types[int(meta.get("attachment_id"))] = meta.get("attachment_type", "SUPPORTING")
            except (ValueError, TypeError):
                continue

    output = __import__("io").BytesIO()
    page_width, page_height = A4
    doc = SimpleDocTemplate(
        output, pagesize=A4,
        rightMargin=17 * mm, leftMargin=17 * mm,
        topMargin=17 * mm, bottomMargin=19 * mm,
        title=f"DSS {suggestion.get('ss_number') or submission_id} - {suggestion.get('title') or ''}",
        author="Digital Suggestion System"
    )
    base = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "DSSDocTitle", parent=base["Title"], fontName="Helvetica-Bold",
        fontSize=14, leading=17, alignment=TA_CENTER, textColor=NAVY, spaceAfter=2
    )
    subtitle_style = ParagraphStyle(
        "DSSSubtitle", parent=base["Normal"], fontSize=8, leading=11,
        alignment=TA_CENTER, textColor=MUTED
    )
    section_style = ParagraphStyle(
        "DSSSection", parent=base["Heading3"], fontName="Helvetica-Bold",
        fontSize=9, leading=12, textColor=NAVY, spaceBefore=7, spaceAfter=4
    )
    body_style = ParagraphStyle(
        "DSSBody", parent=base["BodyText"], fontName="Helvetica",
        fontSize=8, leading=11, alignment=TA_LEFT, spaceAfter=1
    )
    small_style = ParagraphStyle(
        "DSSSmall", parent=body_style, fontSize=7, leading=9
    )
    center_style = ParagraphStyle(
        "DSSCenter", parent=small_style, alignment=TA_CENTER
    )

    from app.pdf_branding import draw_dss_pdf_branding

    def draw_page(canvas, document):
        draw_dss_pdf_branding(
            canvas, document, A4,
            left_margin=17 * mm, right_margin=17 * mm,
            status=suggestion.get("status")
        )

    story = []
    logo_path = Path(current_app.root_path).parent / "assets" / "company-logo.png"
    if logo_path.is_file():
        logo = Image(str(logo_path), width=34 * mm, height=17 * mm, kind="proportional")
        logo.hAlign = "CENTER"
        story.append(logo)
        story.append(Spacer(1, 2 * mm))
    story.extend([
        Paragraph("PT INDOFOOD FORTUNA MAKMUR", title_style),
        Paragraph("FORMULIR DIGITAL SUGGESTION / IMPROVEMENT", subtitle_style),
        Spacer(1, 4 * mm)
    ])

    meta = [
        [Paragraph("<b>Nomor Suggestion</b>", small_style), _paragraph(suggestion.get("ss_number"), body_style),
         Paragraph("<b>Status</b>", small_style), _paragraph(suggestion.get("status"), body_style)],
        [Paragraph("<b>Tanggal Dibuat</b>", small_style), _paragraph(suggestion.get("created_at"), body_style),
         Paragraph("<b>Tanggal Submit</b>", small_style), _paragraph(suggestion.get("submitted_at"), body_style)],
        [Paragraph("<b>Departemen</b>", small_style), _paragraph(suggestion.get("department_name"), body_style),
         Paragraph("<b>Kategori</b>", small_style), _paragraph(suggestion.get("category_name"), body_style)],
        [Paragraph("<b>Pengusul</b>", small_style), _paragraph(
            f'{suggestion.get("submitter_name") or "-"} ({suggestion.get("submitter_employee_id") or "-"})', body_style
         ), Paragraph("<b>Judul</b>", small_style), _paragraph(suggestion.get("title"), body_style)]
    ]
    meta_table = Table(meta, colWidths=[27 * mm, 58 * mm, 25 * mm, 56 * mm])
    meta_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, -1), PALE),
        ("BACKGROUND", (2, 0), (2, -1), PALE),
        ("GRID", (0, 0), (-1, -1), 0.4, GRID),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    story.extend([meta_table, Paragraph("1. KONDISI AWAL / PERMASALAHAN", section_style),
                  _paragraph(suggestion.get("condition_before"), body_style),
                  Paragraph("2. USULAN / TINDAKAN IMPROVEMENT", section_style),
                  _paragraph(suggestion.get("improvement_action"), body_style),
                  Paragraph("3. HASIL SETELAH IMPROVEMENT", section_style),
                  _paragraph(suggestion.get("result_after"), body_style),
                  Paragraph("4. MANFAAT IMPROVEMENT", section_style),
                  Paragraph("<b>Manfaat yang diharapkan</b>", small_style),
                  _paragraph(suggestion.get("expected_benefit"), body_style),
                  Spacer(1, 2 * mm),
                  Paragraph("<b>Manfaat aktual</b>", small_style),
                  _paragraph(suggestion.get("actual_benefit"), body_style)])

    if details:
        detail_values = [
            ("Lokasi / Mesin", details["location_machine"]),
            ("Risiko sebelum", details["risk_before"]),
            ("Risiko yang dikurangi", details["risk_reduced"]),
            ("Proses kerja sebelum", details["work_process_before"]),
            ("Proses kerja sesudah", details["work_process_after"]),
            ("Aspek improvement", ", ".join(aspects) if aspects else "-"),
        ]
        story.append(Paragraph("5. DETAIL TEKNIS", section_style))
        detail_table = Table(
            [[Paragraph(f"<b>{escape(label)}</b>", small_style), _paragraph(value, body_style)]
             for label, value in detail_values],
            colWidths=[48 * mm, 118 * mm]
        )
        detail_table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (0, -1), PALE),
            ("GRID", (0, 0), (-1, -1), 0.4, GRID),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        story.append(detail_table)

    if indicators:
        story.append(Paragraph("6. INDIKATOR HASIL / PENGUKURAN", section_style))
        header = ["Indikator", "Satuan", "Sebelum", "Sesudah", "Saving", "PIC", "Tanggal"]
        data = [[Paragraph(f"<b>{escape(x)}</b>", small_style) for x in header]]
        for item in indicators:
            data.append([_paragraph(item.get(key), small_style) for key in
                         ("indicator_name", "unit", "before_value", "after_value",
                          "saving_value", "pic", "measured_at")])
        widths = [39, 18, 20, 20, 20, 25, 24]
        table = Table(data, colWidths=[w * mm for w in widths], repeatRows=1)
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), PALE),
            ("GRID", (0, 0), (-1, -1), 0.35, GRID),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("FONTSIZE", (0, 0), (-1, -1), 7),
        ]))
        story.append(table)

    story.append(Paragraph("7. PENGUSUL DAN KONTRIBUTOR", section_style))
    people = [["No.", "NIK", "Nama", "Kontribusi"]]
    for index, person in enumerate(contributors, 1):
        people.append([str(index), person.get("employee_id") or "-",
                       person.get("full_name") or "-", person.get("contribution_note") or "-"])
    people_table = Table(
        [[_paragraph(value, small_style) for value in line] for line in people],
        colWidths=[10 * mm, 28 * mm, 55 * mm, 73 * mm], repeatRows=1
    )
    people_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), PALE),
        ("GRID", (0, 0), (-1, -1), 0.35, GRID),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(people_table)

    if attachments:
        story.append(Paragraph("8. DOKUMENTASI", section_style))
        from app.suggestion_details import (
            _stored_attachment_path, _legacy_attachment_path
        )
        for item in attachments:
            attachment_type = upload_types.get(item["id"], "SUPPORTING")
            file_path = _stored_attachment_path(submission_id, item.get("stored_name"))
            if not file_path or not file_path.is_file():
                file_path = _legacy_attachment_path(submission_id, item.get("relative_path"))
            if not file_path or not file_path.is_file():
                continue
            if (item.get("mime_type") or "").lower().startswith("image/"):
                try:
                    image = Image(str(file_path), width=78 * mm, height=54 * mm, kind="proportional")
                    image.hAlign = "LEFT"
                    story.extend([
                        Paragraph(f"<b>{escape(attachment_type)}:</b> {escape(item['original_name'])}", small_style),
                        image, Spacer(1, 2 * mm)
                    ])
                except Exception:
                    current_app.logger.warning("Could not include DSS attachment %s in PDF", item["id"])
            else:
                story.append(_paragraph(
                    f"{attachment_type}: {item['original_name']} (lampiran tersimpan di aplikasi)",
                    small_style
                ))

    story.append(Paragraph("9. RIWAYAT PERSETUJUAN", section_style))
    approval_rows = [["Tahap", "Approver", "Keputusan", "Catatan", "Waktu"]]
    for item in approvals:
        approval_rows.append([
            item.get("approval_level") or "-", item.get("reviewer_name") or "-",
            item.get("decision") or "-", item.get("note") or "-",
            item.get("decided_at") or item.get("created_at") or "-"
        ])
    approval_table = Table(
        [[_paragraph(value, small_style) for value in line] for line in approval_rows],
        colWidths=[25 * mm, 34 * mm, 25 * mm, 48 * mm, 34 * mm], repeatRows=1
    )
    approval_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), PALE),
        ("GRID", (0, 0), (-1, -1), 0.35, GRID),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.extend([approval_table, Spacer(1, 8 * mm),
                  Paragraph("10. PENGESAHAN", section_style)])

    sign_data = [[
        Paragraph("Diajukan oleh,<br/><br/><br/><br/>(________________________)<br/>Pengusul", center_style),
        Paragraph("Diperiksa oleh,<br/><br/><br/><br/>(________________________)<br/>KaSie / Leader", center_style),
        Paragraph("Disetujui oleh,<br/><br/><br/><br/>(________________________)<br/>Supervisor", center_style),
        Paragraph("Pengesahan akhir,<br/><br/><br/><br/>(________________________)<br/>Manager", center_style)
    ]]
    sign_table = Table(sign_data, colWidths=[41.5 * mm] * 4, rowHeights=[34 * mm])
    sign_table.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.5, GRID),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, GRID),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
    ]))
    story.append(sign_table)

    doc.build(story, onFirstPage=draw_page, onLaterPages=draw_page)
    output.seek(0)
    filename = f"DSS-{suggestion.get('ss_number') or submission_id}-Resmi.pdf"
    filename = filename.replace("/", "-").replace("\\", "-").replace(" ", "_")
    return send_file(output, as_attachment=True, download_name=filename, mimetype="application/pdf")
