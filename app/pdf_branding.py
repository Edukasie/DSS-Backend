"""Shared visual authenticity marking for DSS-generated PDF files."""
from reportlab.lib import colors
from reportlab.lib.units import mm

DSS_WEBSITE = "https://edukasie.github.io/DSS-IFM/"


def draw_dss_pdf_branding(canvas, document, page_size, left_margin, right_margin, status=None):
    """Draw a status-aware watermark, DSS authenticity footer, and official website link."""
    canvas.saveState()
    width, height = page_size

    # Status watermark is based on the saved SS status, not approval-history rows.
    normalized_status = str(status or "").strip().upper()
    watermark = {
        "APPROVED_FINAL": "APPROVED FINAL",
        "REJECTED": "REJECTED",
        "DRAFT": "DRAFT",
        "REVISION_REQUESTED": "REVISION REQUESTED",
    }.get(normalized_status, "BELUM DISETUJUI" if normalized_status else "ORIGINAL DSS")

    # Very light diagonal watermark; kept behind the report content.
    canvas.saveState()
    canvas.translate(width / 2, height / 2)
    canvas.rotate(32)
    canvas.setFillColor(colors.HexColor("#EEF1F3"))
    canvas.setFont("Helvetica-Bold", 20)
    canvas.drawCentredString(0, 0, watermark)
    canvas.restoreState()

    # Consistent footer and clickable official application URL.
    footer_y = 8 * mm
    canvas.setStrokeColor(colors.HexColor("#D5DEE7"))
    canvas.setLineWidth(0.5)
    canvas.line(left_margin, 13 * mm, width - right_margin, 13 * mm)
    canvas.setFont("Helvetica-Bold", 6.8)
    canvas.setFillColor(colors.HexColor("#657789"))
    canvas.drawString(left_margin, footer_y, "ORIGINAL DSS | EDUKASIE")

    url_text = DSS_WEBSITE
    canvas.setFont("Helvetica", 6.8)
    url_width = canvas.stringWidth(url_text, "Helvetica", 6.8)
    url_x = width - right_margin - url_width
    canvas.drawString(url_x, footer_y, url_text)
    canvas.linkURL(
        DSS_WEBSITE,
        (url_x, footer_y - 2, url_x + url_width, footer_y + 8),
        relative=0,
        thickness=0,
    )
    canvas.setFont("Helvetica", 6.8)
    canvas.drawRightString(width - right_margin, 4 * mm, f"Halaman {document.page}")
    canvas.restoreState()
