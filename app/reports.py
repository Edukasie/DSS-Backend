"""Authenticated DSS reporting exports (Excel and PDF)."""
from datetime import date
from io import BytesIO
from functools import wraps

from flask import Blueprint, jsonify, request, send_file
from app.auth import get_current_user
from app.db import get_db_connection

reports_bp = Blueprint('reports', __name__, url_prefix='/api/reports')


def require_user(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = get_current_user()
        if not user:
            return jsonify(success=False, message='Sesi tidak valid atau sudah berakhir.'), 401
        return fn(user, *args, **kwargs)
    return wrapper


def _filters(user):
    period = (request.args.get('period') or 'all').lower()
    if period not in ('all', 'month', 'year'):
        raise ValueError('Periode tidak valid.')
    today = date.today()
    year = int(request.args.get('year', today.year))
    month = int(request.args.get('month', today.month))
    if not 2000 <= year <= 2100 or not 1 <= month <= 12:
        raise ValueError('Tahun atau bulan tidak valid.')
    department_id = request.args.get('department_id', '').strip()
    if department_id and user['role'] != 'ADMIN':
        raise PermissionError('Filter departemen hanya tersedia untuk Admin.')
    return period, year, month, department_id


def _fetch(user, period, year, month, department_id):
    clauses, params = ['1=1'], []
    if period in ('month', 'year'):
        clauses.append("strftime('%Y', s.created_at) = ?")
        params.append(f'{year:04d}')
    if period == 'month':
        clauses.append("strftime('%m', s.created_at) = ?")
        params.append(f'{month:02d}')
    if department_id:
        clauses.append('s.department_id = ?')
        params.append(int(department_id))
    if user['role'] != 'ADMIN':
        clauses.append('''(s.submitted_by = ? OR EXISTS (
            SELECT 1 FROM ss_contributors cx WHERE cx.submission_id=s.id AND cx.user_id=?))''')
        params.extend([user['id'], user['id']])
    sql = f'''SELECT s.id, s.ss_number, s.title, s.status, s.created_at, s.submitted_at,
        s.condition_before, s.improvement_action, s.result_after, s.expected_benefit, s.actual_benefit,
        d.name AS department_name, cat.name AS category_name, u.full_name AS submitter_name,
        COALESCE((SELECT GROUP_CONCAT(uc.full_name, ', ') FROM ss_contributors c JOIN users uc ON uc.id=c.user_id WHERE c.submission_id=s.id), u.full_name) AS contributors,
        COALESCE((SELECT SUM(k.points) FROM ss_kpi_points k WHERE k.submission_id=s.id), 0) AS kpi_points
        FROM ss_submissions s LEFT JOIN departments d ON d.id=s.department_id
        LEFT JOIN suggestion_categories cat ON cat.id=s.category_id
        LEFT JOIN users u ON u.id=s.submitted_by
        WHERE {' AND '.join(clauses)} ORDER BY s.created_at DESC, s.id DESC'''
    with get_db_connection() as conn:
        return [dict(row) for row in conn.execute(sql, params).fetchall()]


def _rows(user):
    try:
        return _fetch(user, *_filters(user)), None
    except (ValueError, PermissionError) as exc:
        return None, (jsonify(success=False, message=str(exc)), 400)


@reports_bp.get('/suggestions.xlsx')
@require_user
def export_excel(user):
    rows, error = _rows(user)
    if error:
        return error
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill, Alignment
        from openpyxl.utils import get_column_letter
    except ImportError:
        return jsonify(success=False, message='Dependensi openpyxl belum terpasang.'), 503
    wb = Workbook()
    ws = wb.active
    ws.title = 'Rekap Suggestion'
    ws.append(['No. DSS', 'Judul', 'Departemen', 'Kategori', 'Pengusul', 'Kontributor', 'Status', 'Tanggal Dibuat', 'Tanggal Submit', 'Kondisi Sebelum', 'Tindakan Improvement', 'Hasil Sesudah', 'Benefit Diharapkan', 'Benefit Aktual', 'Poin KPI'])
    for row in rows:
        ws.append([row.get('ss_number'), row.get('title'), row.get('department_name'), row.get('category_name'), row.get('submitter_name'), row.get('contributors'), row.get('status'), row.get('created_at'), row.get('submitted_at'), row.get('condition_before'), row.get('improvement_action'), row.get('result_after'), row.get('expected_benefit'), row.get('actual_benefit'), row.get('kpi_points')])
    ws.freeze_panes = 'A2'
    ws.auto_filter.ref = ws.dimensions
    for cell in ws[1]:
        cell.font = Font(bold=True, color='FFFFFF')
        cell.fill = PatternFill('solid', fgColor='147D70')
        cell.alignment = Alignment(vertical='center', wrap_text=True)
    widths = [18, 32, 20, 20, 22, 35, 18, 21, 21, 35, 40, 35, 30, 30, 12]
    for idx, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(idx)].width = width
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(vertical='top', wrap_text=True)
    output = BytesIO()
    wb.save(output)
    output.seek(0)
    return send_file(output, as_attachment=True, download_name='DSS-Rekap-Suggestion.xlsx', mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


@reports_bp.get('/suggestions.pdf')
@require_user
def export_pdf(user):
    rows, error = _rows(user)
    if error:
        return error
    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4, landscape
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.lib.units import mm
        from reportlab.platypus import (
            SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle,
            KeepTogether
        )
    except ImportError:
        return jsonify(success=False, message='Dependensi reportlab belum terpasang.'), 503

    # Formal company report. No company logo or signatory names are fabricated.
    output = BytesIO()
    page_size = landscape(A4)
    doc = SimpleDocTemplate(
        output, pagesize=page_size,
        rightMargin=12 * mm, leftMargin=12 * mm,
        topMargin=15 * mm, bottomMargin=19 * mm,
        title='Laporan Digital Suggestion System - PT INDOFOOD FORTUNA MAKMUR',
        author='Digital Suggestion System'
    )
    styles = getSampleStyleSheet()
    company_style = ParagraphStyle(
        'CompanyHeader', parent=styles['Title'], fontName='Helvetica-Bold',
        fontSize=15, leading=18, alignment=1, textColor=colors.HexColor('#12324A'),
        spaceAfter=2
    )
    report_style = ParagraphStyle(
        'ReportHeader', parent=styles['Heading2'], fontName='Helvetica-Bold',
        fontSize=11, leading=14, alignment=1, textColor=colors.HexColor('#147D70'),
        spaceAfter=2
    )
    meta_style = ParagraphStyle(
        'ReportMeta', parent=styles['Normal'], fontSize=8, leading=11,
        alignment=1, textColor=colors.HexColor('#526579')
    )
    small = ParagraphStyle('ReportSmall', parent=styles['BodyText'], fontSize=6.8, leading=8.4)
    small_center = ParagraphStyle('ReportSmallCenter', parent=small, alignment=1)
    section_style = ParagraphStyle(
        'ReportSection', parent=styles['Heading3'], fontSize=9,
        leading=12, textColor=colors.HexColor('#12324A'), spaceBefore=5, spaceAfter=4
    )

    period, year, month, department_id = _filters(user)
    period_label = 'Seluruh Periode'
    if period == 'year':
        period_label = f'Tahun {year}'
    elif period == 'month':
        period_label = f'{month:02d}/{year}'
    department_label = 'Seluruh Departemen'
    if department_id and rows:
        department_label = rows[0].get('department_name') or f'Departemen ID {department_id}'

    status_counts = {}
    for row in rows:
        key = (row.get('status') or 'UNKNOWN').upper()
        status_counts[key] = status_counts.get(key, 0) + 1
    approved_count = status_counts.get('APPROVED_FINAL', 0)
    pending_count = sum(v for k, v in status_counts.items() if k not in ('APPROVED_FINAL', 'REJECTED', 'CANCELLED'))
    rejected_count = status_counts.get('REJECTED', 0)
    total_points = sum(int(row.get('kpi_points') or 0) for row in rows)

    def safe(value):
        text = str(value if value not in (None, '') else '-')
        return text.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;').replace('\n', '<br/>')

    from app.pdf_branding import draw_dss_pdf_branding

    def draw_footer(canvas, document):
        draw_dss_pdf_branding(
            canvas, document, page_size,
            left_margin=12 * mm, right_margin=12 * mm
        )

    story = [
        Paragraph('PT INDOFOOD FORTUNA MAKMUR', company_style),
        Paragraph('DIGITAL SUGGESTION SYSTEM', report_style),
        Paragraph('LAPORAN RESMI REKAPITULASI SUGGESTION', styles['Heading2']),
        Paragraph(
            f'Periode: {safe(period_label)} &nbsp;&nbsp; | &nbsp;&nbsp; '
            f'Departemen: {safe(department_label)} &nbsp;&nbsp; | &nbsp;&nbsp; '
            f'Tanggal cetak: {date.today().strftime("%d-%m-%Y")}', meta_style
        ),
        Spacer(1, 5 * mm),
        Paragraph('RINGKASAN LAPORAN', section_style)
    ]

    summary_data = [[
        Paragraph('<b>Total Suggestion</b>', small_center),
        Paragraph('<b>Approved Final</b>', small_center),
        Paragraph('<b>Dalam Proses</b>', small_center),
        Paragraph('<b>Rejected</b>', small_center),
        Paragraph('<b>Total Poin KPI</b>', small_center)
    ], [str(len(rows)), str(approved_count), str(pending_count), str(rejected_count), str(total_points)]]
    summary = Table(summary_data, colWidths=[(page_size[0] - 24 * mm) / 5] * 5)
    summary.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#EAF2F5')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.HexColor('#12324A')),
        ('BACKGROUND', (0, 1), (-1, 1), colors.white),
        ('BOX', (0, 0), (-1, -1), 0.5, colors.HexColor('#CBD7E1')),
        ('INNERGRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#D8E0E8')),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('TOPPADDING', (0, 0), (-1, -1), 6),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
    ]))
    story.extend([summary, Spacer(1, 4 * mm), Paragraph('RINCIAN DATA SUGGESTION', section_style)])

    headers = ['No. DSS', 'Judul', 'Departemen', 'Kategori', 'Pengusul / Kontributor', 'Status', 'Tanggal Dibuat', 'Poin']
    data = [[Paragraph(f'<b>{safe(value)}</b>', small) for value in headers]]
    for row in rows:
        vals = [
            row.get('ss_number'), row.get('title'), row.get('department_name'),
            row.get('category_name'),
            (row.get('submitter_name') or '-') + ' / ' + (row.get('contributors') or '-'),
            row.get('status'), row.get('created_at'), str(row.get('kpi_points') or 0)
        ]
        data.append([Paragraph(safe(value), small) for value in vals])
    available_width = page_size[0] - 24 * mm
    proportions = [0.105, 0.16, 0.105, 0.09, 0.235, 0.115, 0.13, 0.06]
    table = Table(data, repeatRows=1, colWidths=[available_width * value for value in proportions])
    table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#147D70')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('GRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#D8E0E8')),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F4F7FA')]),
        ('LEFTPADDING', (0, 0), (-1, -1), 4),
        ('RIGHTPADDING', (0, 0), (-1, -1), 4),
        ('TOPPADDING', (0, 0), (-1, -1), 5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
    ]))
    story.append(table)

    signature_block = [
        Spacer(1, 10 * mm),
        Paragraph('PENGESAHAN', section_style),
    ]
    signature_data = [[
        Paragraph('Dibuat oleh,<br/><b>ADMIN DSS</b><br/><br/><br/><br/>(________________________)', small_center),
        Paragraph('Diperiksa oleh,<br/><b>MANAGER</b><br/><br/><br/><br/>(________________________)', small_center),
    ]]
    signatures = Table(signature_data, colWidths=[available_width / 2] * 2, rowHeights=[34 * mm])
    signatures.setStyle(TableStyle([
        ('BOX', (0, 0), (-1, -1), 0.5, colors.HexColor('#CBD7E1')),
        ('INNERGRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#CBD7E1')),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('TOPPADDING', (0, 0), (-1, -1), 6),
    ]))
    signature_block.append(signatures)
    story.append(KeepTogether(signature_block))

    doc.build(story, onFirstPage=draw_footer, onLaterPages=draw_footer)
    output.seek(0)
    return send_file(
        output, as_attachment=True,
        download_name='DSS-Laporan-Resmi-PT-Indofood-Fortuna-Makmur.pdf',
        mimetype='application/pdf'
    )


# ---------------------------------------------------------------------------
# KPI-specific exports. These intentionally use the same event CTE and
# period semantics as /api/kpi/summary (approval month, including adjustments).
# ---------------------------------------------------------------------------

def _kpi_export_data(user):
    from app.kpi import KPI_EVENTS_CTE, _period_params

    period, year, month = _period_params()
    if period == "all":
        date_clause = "1=1"
        date_params = []
    else:
        date_clause = "strftime('%Y', k.kpi_at) = ?"
        date_params = [f"{year:04d}"]
        if period == "month":
            date_clause += " AND strftime('%m', k.kpi_at) = ?"
            date_params.append(f"{month:02d}")

    with get_db_connection() as conn:
        summary = conn.execute(
            KPI_EVENTS_CTE + f"""
                SELECT
                    COALESCE(SUM(k.points), 0) AS total_points,
                    COUNT(DISTINCT CASE WHEN k.event_type='AWARD'
                        THEN k.submission_id END) AS approved_suggestions,
                    COUNT(DISTINCT k.user_id) AS participating_employees
                FROM kpi_events k
                JOIN users u ON u.id=k.user_id
                WHERE {date_clause}
            """,
            date_params,
        ).fetchone()

        leaderboard = conn.execute(
            KPI_EVENTS_CTE + f"""
                SELECT
                    u.id AS user_id, u.employee_id, u.full_name, u.role,
                    d.name AS department_name,
                    COALESCE(SUM(k.points), 0) AS total_points,
                    COUNT(DISTINCT CASE WHEN k.event_type='AWARD'
                        THEN k.submission_id END) AS approved_suggestions
                FROM kpi_events k
                JOIN users u ON u.id=k.user_id
                LEFT JOIN departments d ON d.id=u.department_id
                WHERE {date_clause}
                GROUP BY u.id, u.employee_id, u.full_name, u.role, d.name
                ORDER BY total_points DESC, approved_suggestions DESC,
                         u.full_name COLLATE NOCASE ASC
            """,
            date_params,
        ).fetchall()

        if period == "all":
            trend = conn.execute(
                KPI_EVENTS_CTE + """
                    SELECT strftime('%m', k.kpi_at) AS month_number,
                           strftime('%Y', k.kpi_at) AS year_number,
                           strftime('%m/%Y', k.kpi_at) AS period_label,
                           COALESCE(SUM(k.points), 0) AS total_points,
                           COUNT(DISTINCT CASE WHEN k.event_type='AWARD'
                               THEN k.submission_id END) AS approved_suggestions
                    FROM kpi_events k
                    JOIN users u ON u.id=k.user_id
                    WHERE date(k.kpi_at) >= date('now', '-11 months', 'start of month')
                    GROUP BY strftime('%Y-%m', k.kpi_at)
                    ORDER BY strftime('%Y-%m', k.kpi_at)
                """
            ).fetchall()
        else:
            trend = conn.execute(
                KPI_EVENTS_CTE + """
                    SELECT strftime('%m', k.kpi_at) AS month_number,
                           strftime('%Y', k.kpi_at) AS year_number,
                           strftime('%m', k.kpi_at) AS period_label,
                           COALESCE(SUM(k.points), 0) AS total_points,
                           COUNT(DISTINCT CASE WHEN k.event_type='AWARD'
                               THEN k.submission_id END) AS approved_suggestions
                    FROM kpi_events k
                    JOIN users u ON u.id=k.user_id
                    WHERE strftime('%Y', k.kpi_at)=?
                    GROUP BY strftime('%m', k.kpi_at)
                    ORDER BY month_number
                """,
                [f"{year:04d}"],
            ).fetchall()

        mine = conn.execute(
            KPI_EVENTS_CTE + f"""
                SELECT
                    COALESCE(SUM(k.points), 0) AS total_points,
                    COUNT(DISTINCT CASE WHEN k.event_type='AWARD'
                        THEN k.submission_id END) AS approved_suggestions
                FROM kpi_events k
                WHERE k.user_id=? AND {date_clause}
            """,
            [user["id"]] + date_params,
        ).fetchone()

    leaderboard_data = [dict(row) for row in leaderboard]
    department_totals = {}
    for row in leaderboard_data:
        name = row.get("department_name") or "Tanpa Departemen"
        stats = department_totals.setdefault(
            name, {"department_name": name, "employees": 0,
                   "approved_suggestions": 0, "total_points": 0.0}
        )
        stats["employees"] += 1
        stats["approved_suggestions"] += int(row.get("approved_suggestions") or 0)
        stats["total_points"] += float(row.get("total_points") or 0)
    department_performance = sorted(
        department_totals.values(),
        key=lambda item: (-item["total_points"], item["department_name"].casefold()),
    )

    return {
        "period": period,
        "year": year if period != "all" else None,
        "month": month if period == "month" else None,
        "summary": dict(summary),
        "my_kpi": dict(mine),
        "leaderboard": leaderboard_data,
        "monthly_trend": [dict(row) for row in trend],
        "department_performance": department_performance,
    }


def _kpi_period_label(data):
    if data["period"] == "all":
        return "Seluruh Periode"
    if data["period"] == "year":
        return f"Tahun {data['year']}"
    return f"{data['month']:02d}/{data['year']}"


@reports_bp.get("/kpi.xlsx")
@require_user
def export_kpi_excel(user):
    try:
        data = _kpi_export_data(user)
    except ValueError as exc:
        return jsonify(success=False, message=str(exc)), 400

    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill, Alignment
        from openpyxl.utils import get_column_letter
    except ImportError:
        return jsonify(success=False, message="Dependensi openpyxl belum terpasang."), 503

    wb = Workbook()
    wb.properties.creator = "Edukasie - Digital Suggestion System"
    wb.properties.title = "Rekap KPI Digital Suggestion System"
    summary_ws = wb.active
    summary_ws.title = "Ringkasan KPI"
    summary_ws.append(["PT INDOFOOD FORTUNA MAKMUR"])
    summary_ws.merge_cells("A1:C1")
    summary_ws.append(["DIGITAL SUGGESTION SYSTEM - LAPORAN KPI"])
    summary_ws.merge_cells("A2:C2")
    summary_ws.append(["Periode", _kpi_period_label(data)])
    summary_ws.append(["Tanggal Cetak", date.today().strftime("%d-%m-%Y")])
    summary_ws.append(["Cakupan", "Seluruh Departemen"])
    summary_ws.append(["Sumber Aplikasi", "https://edukasie.github.io/DSS-IFM/"])
    summary_ws.append([])
    summary_ws.append(["INDIKATOR", "NILAI"])
    summary_ws.append(["Total Poin", float(data["summary"]["total_points"] or 0)])
    summary_ws.append(["Suggestion Final", int(data["summary"]["approved_suggestions"] or 0)])
    summary_ws.append(["Karyawan Berkontribusi", int(data["summary"]["participating_employees"] or 0)])
    summary_ws.append(["Poin Saya", float(data["my_kpi"]["total_points"] or 0)])
    summary_ws.append(["Suggestion Final Saya", int(data["my_kpi"]["approved_suggestions"] or 0)])

    ranking_ws = wb.create_sheet("Ranking Karyawan")
    ranking_ws.append(["Rank", "NIK", "Nama Karyawan", "Departemen", "Role", "Suggestion Final", "Total Poin"])
    for rank, row in enumerate(data["leaderboard"], 1):
        ranking_ws.append([
            rank, row.get("employee_id"), row.get("full_name"),
            row.get("department_name"), row.get("role"),
            int(row.get("approved_suggestions") or 0),
            float(row.get("total_points") or 0),
        ])

    trend_ws = wb.create_sheet("Tren Bulanan")
    trend_ws.append(["Periode", "Tahun", "Suggestion Final", "Total Poin"])
    for row in data["monthly_trend"]:
        label = row.get("period_label") or row.get("month_number") or ""
        if data["period"] != "all":
            label = f"{int(row.get('month_number') or 0):02d}"
        trend_ws.append([
            label, row.get("year_number"),
            int(row.get("approved_suggestions") or 0),
            float(row.get("total_points") or 0),
        ])

    department_ws = wb.create_sheet("Performa Departemen")
    department_ws.append(["Departemen", "Karyawan", "Kontribusi Final", "Total Poin"])
    for row in data["department_performance"]:
        department_ws.append([
            row["department_name"], row["employees"],
            row["approved_suggestions"], row["total_points"],
        ])

    for ws in wb.worksheets:
        ws.freeze_panes = "A9" if ws is summary_ws else "A2"
        ws.auto_filter.ref = ws.dimensions if ws is not summary_ws else "A8:B13"
        header_rows = [1] if ws is not summary_ws else [1, 2, 8]
        for header_row in header_rows:
            for cell in ws[header_row]:
                cell.font = Font(bold=True, color="FFFFFF")
                cell.fill = PatternFill(
                    "solid", fgColor="17324D" if header_row != 8 else "147D70"
                )
                cell.alignment = Alignment(vertical="center", wrap_text=True)
        for column in ws.columns:
            letter = get_column_letter(column[0].column)
            values = [len(str(cell.value or "")) for cell in column]
            ws.column_dimensions[letter].width = min(max(max(values, default=10) + 3, 14), 36)
        for row in ws.iter_rows():
            for cell in row:
                cell.alignment = Alignment(vertical="top", wrap_text=True)
        ws.sheet_view.showGridLines = False

    for ws in (summary_ws, ranking_ws, trend_ws):
        for row in ws.iter_rows():
            for cell in row:
                if isinstance(cell.value, float):
                    cell.number_format = '#,##0.00;[Red]-#,##0.00;0.00'

    output = BytesIO()
    wb.save(output)
    output.seek(0)
    return send_file(
        output, as_attachment=True,
        download_name="DSS-Rekap-KPI.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@reports_bp.get("/kpi.pdf")
@require_user
def export_kpi_pdf(user):
    try:
        data = _kpi_export_data(user)
    except ValueError as exc:
        return jsonify(success=False, message=str(exc)), 400

    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4, landscape
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.lib.units import mm
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
    except ImportError:
        return jsonify(success=False, message="Dependensi reportlab belum terpasang."), 503

    from xml.sax.saxutils import escape
    from app.pdf_branding import draw_dss_pdf_branding

    output = BytesIO()
    page_size = landscape(A4)
    left_margin = right_margin = 12 * mm
    doc = SimpleDocTemplate(
        output, pagesize=page_size,
        rightMargin=right_margin, leftMargin=left_margin,
        topMargin=17 * mm, bottomMargin=20 * mm,
        title="Laporan KPI Digital Suggestion System",
        author="Digital Suggestion System",
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "KpiReportTitle", parent=styles["Title"], fontName="Helvetica-Bold",
        fontSize=15, leading=18, alignment=1, textColor=colors.HexColor("#17324D"),
        spaceAfter=3,
    )
    subtitle_style = ParagraphStyle(
        "KpiReportSubtitle", parent=styles["Normal"], fontSize=8, leading=11,
        alignment=1, textColor=colors.HexColor("#5C6B78"),
    )
    small = ParagraphStyle(
        "KpiReportSmall", parent=styles["BodyText"], fontSize=7.5, leading=9,
    )
    small_center = ParagraphStyle(
        "KpiReportSmallCenter", parent=small, alignment=1,
    )
    section = ParagraphStyle(
        "KpiReportSection", parent=styles["Heading3"], fontSize=9,
        leading=12, textColor=colors.HexColor("#17324D"),
        spaceBefore=7, spaceAfter=4,
    )

    def safe(value):
        return escape(str(value if value not in (None, "") else "-")).replace("\n", "<br/>")

    def points(value):
        return f"{float(value or 0):,.2f}"

    def draw_page(canvas, document):
        draw_dss_pdf_branding(
            canvas, document, page_size,
            left_margin=left_margin, right_margin=right_margin,
        )

    summary = data["summary"]
    mine = data["my_kpi"]
    story = [
        Paragraph("PT INDOFOOD FORTUNA MAKMUR", title_style),
        Paragraph("DIGITAL SUGGESTION SYSTEM", subtitle_style),
        Paragraph("LAPORAN KPI IMPROVEMENT", ParagraphStyle(
            "KpiReportHeading", parent=styles["Heading2"],
            alignment=1, fontSize=11, leading=14,
            textColor=colors.HexColor("#147D70"),
        )),
        Paragraph(
            f"Periode: {safe(_kpi_period_label(data))} &nbsp; | &nbsp; "
            f"Cakupan: Seluruh Departemen &nbsp; | &nbsp; "
            f"Tanggal cetak: {date.today().strftime('%d-%m-%Y')}",
            subtitle_style,
        ),
        Spacer(1, 5 * mm),
        Paragraph("RINGKASAN KPI", section),
    ]

    summary_data = [[
        Paragraph("<b>Total Poin</b>", small_center),
        Paragraph("<b>Suggestion Final</b>", small_center),
        Paragraph("<b>Karyawan Berkontribusi</b>", small_center),
        Paragraph("<b>Poin Saya</b>", small_center),
    ], [
        points(summary["total_points"]),
        str(summary["approved_suggestions"]),
        str(summary["participating_employees"]),
        points(mine["total_points"]),
    ]]
    available_width = page_size[0] - left_margin - right_margin
    summary_table = Table(summary_data, colWidths=[available_width / 4] * 4)
    summary_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EAF1F5")),
        ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#CCD6DF")),
        ("INNERGRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#D8E0E8")),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.extend([
        summary_table,
        Spacer(1, 3 * mm),
        Paragraph(
            f"KPI pengguna aktif: <b>{safe(user['full_name'] or user['username'])}</b> "
            f"— {points(mine['total_points'])} poin, "
            f"{int(mine['approved_suggestions'] or 0)} suggestion final.",
            small,
        ),
        Paragraph("RANKING KARYAWAN", section),
    ])

    ranking_rows = [[
        Paragraph("<b>Rank</b>", small_center),
        Paragraph("<b>NIK</b>", small_center),
        Paragraph("<b>Nama Karyawan</b>", small),
        Paragraph("<b>Departemen</b>", small),
        Paragraph("<b>Suggestion Final</b>", small_center),
        Paragraph("<b>Total Poin</b>", small_center),
    ]]
    for rank, row in enumerate(data["leaderboard"], 1):
        ranking_rows.append([
            str(rank), safe(row.get("employee_id")),
            safe(row.get("full_name")), safe(row.get("department_name")),
            str(int(row.get("approved_suggestions") or 0)),
            points(row.get("total_points")),
        ])
    ranking_table = Table(
        ranking_rows, repeatRows=1,
        colWidths=[
            available_width * 0.07, available_width * 0.13,
            available_width * 0.29, available_width * 0.20,
            available_width * 0.15, available_width * 0.16,
        ],
    )
    ranking_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#147D70")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#D8E0E8")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F4F7FA")]),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN", (0, 0), (1, -1), "CENTER"),
        ("ALIGN", (4, 0), (-1, -1), "CENTER"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    story.append(ranking_table)

    story.append(Paragraph("TREN POIN BULANAN", section))
    trend_rows = [[
        Paragraph("<b>Periode</b>", small),
        Paragraph("<b>Tahun</b>", small_center),
        Paragraph("<b>Suggestion Final</b>", small_center),
        Paragraph("<b>Total Poin</b>", small_center),
    ]]
    for row in data["monthly_trend"]:
        label = row.get("period_label") or row.get("month_number") or "-"
        if data["period"] != "all":
            label = f"{int(row.get('month_number') or 0):02d}"
        trend_rows.append([
            safe(label), safe(row.get("year_number")),
            str(int(row.get("approved_suggestions") or 0)),
            points(row.get("total_points")),
        ])
    trend_table = Table(
        trend_rows, repeatRows=1,
        colWidths=[available_width * 0.4, available_width * 0.15,
                   available_width * 0.22, available_width * 0.23],
    )
    trend_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EAF1F5")),
        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#D8E0E8")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN", (1, 0), (-1, -1), "CENTER"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(trend_table)

    story.append(Paragraph("PERFORMA DEPARTEMEN", section))
    department_rows = [[
        Paragraph("<b>Departemen</b>", small),
        Paragraph("<b>Karyawan</b>", small_center),
        Paragraph("<b>Kontribusi Final</b>", small_center),
        Paragraph("<b>Total Poin</b>", small_center),
    ]]
    for row in data["department_performance"]:
        department_rows.append([
            safe(row["department_name"]), str(row["employees"]),
            str(row["approved_suggestions"]), points(row["total_points"]),
        ])
    department_table = Table(
        department_rows, repeatRows=1,
        colWidths=[available_width * 0.40, available_width * 0.18,
                   available_width * 0.22, available_width * 0.20],
    )
    department_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EAF1F5")),
        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#D8E0E8")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN", (1, 0), (-1, -1), "CENTER"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(department_table)

    doc.build(story, onFirstPage=draw_page, onLaterPages=draw_page)
    output.seek(0)
    return send_file(
        output, as_attachment=True,
        download_name="DSS-Rekap-KPI.pdf",
        mimetype="application/pdf",
    )
