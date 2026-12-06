"""Bank Chargeback PDF generator and Gmail SMTP email dispatcher."""

from __future__ import annotations

import smtplib
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from backend.config import (
    DEFAULT_DISPUTE_EMAIL,
    PACKETS_DIR,
    SMTP_APP_PASSWORD,
    SMTP_HOST,
    SMTP_PORT,
    SMTP_USER,
)


def generate_chargeback_pdf(
    session_id: str,
    ack_number: str,
    customer: dict[str, Any],
    txn: dict[str, Any],
    incident_summary: str,
    channel: str,
    caller_from_number: str | None,
    rbi_guidance: str,
) -> Path:
    """Create a structured Bank Chargeback & 1930 Dispute Evidence PDF."""
    pdf_path = PACKETS_DIR / f"KavachLive_Chargeback_{ack_number}.pdf"
    doc = SimpleDocTemplate(
        str(pdf_path),
        pagesize=A4,
        leftMargin=36,
        rightMargin=36,
        topMargin=36,
        bottomMargin=36,
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "KavachTitle",
        parent=styles["Heading1"],
        fontSize=16,
        textColor=colors.HexColor("#0A204A"),
        spaceAfter=6,
    )
    sub_style = ParagraphStyle(
        "KavachSub",
        parent=styles["Normal"],
        fontSize=9.5,
        textColor=colors.HexColor("#4B5563"),
        spaceAfter=14,
    )
    h2_style = ParagraphStyle(
        "KavachH2",
        parent=styles["Heading2"],
        fontSize=11.5,
        textColor=colors.HexColor("#0A204A"),
        spaceBefore=10,
        spaceAfter=6,
    )
    body_style = ParagraphStyle(
        "KavachBody",
        parent=styles["Normal"],
        fontSize=9.5,
        leading=13.5,
        textColor=colors.HexColor("#1F2937"),
    )

    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    elements = [
        Paragraph("KavachLive — Bank UPI Chargeback & 1930 Dispute Packet", title_style),
        Paragraph(
            f"1930 / CFCFRMS Ack: <b>{ack_number}</b> &nbsp;|&nbsp; Session: {session_id} &nbsp;|&nbsp; Generated: {generated_at}",
            sub_style,
        ),
        Paragraph("1. Account Holder & Verification Audit", h2_style),
    ]

    acct_rows = [
        ["Customer Name", customer.get("name", "-"), "Bank & IFSC", f"{customer.get('bank_name')} ({customer.get('ifsc')})"],
        ["Registered Mobile", customer.get("phone_number", "-"), "Account (Masked)", customer.get("account_number_masked", "-")],
        ["Calling Phone Number", caller_from_number or customer.get("phone_number", "-"), "Entry Channel", channel],
        ["Payer UPI VPA", customer.get("upi_vpa", "-"), "UPI Channel Status", customer.get("upi_status", "-")],
    ]
    t1 = Table(acct_rows, colWidths=[110, 150, 110, 150])
    t1.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#EEF2FF")),
                ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#EEF2FF")),
                ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
                ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
                ("FONTNAME", (2, 0), (2, -1), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("PADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    elements.extend([t1, Spacer(1, 10), Paragraph("2. Disputed UPI Transaction Details (NPCI UDIR / URCS)", h2_style)])

    txn_rows = [
        ["12-Digit UTR", txn.get("utr", "-"), "Amount (INR)", f"INR {txn.get('amount_inr', 0):,.2f}"],
        ["Beneficiary Name", txn.get("payee_name", "-"), "Beneficiary VPA", txn.get("payee_vpa", "-")],
        ["Beneficiary Bank", txn.get("payee_bank", "-"), "Transaction Timestamp", txn.get("created_at", "-")],
        ["Ledger Status", txn.get("status", "-"), "NPCI Chargeback Window", "45 Calendar Days (15-Day Receiver TAT)"],
    ]
    t2 = Table(txn_rows, colWidths=[110, 150, 110, 150])
    t2.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#FEF2F2")),
                ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#FEF2F2")),
                ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
                ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
                ("FONTNAME", (2, 0), (2, -1), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#FECACA")),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("PADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    elements.extend(
        [
            t2,
            Spacer(1, 10),
            Paragraph("3. Customer Incident Statement", h2_style),
            Paragraph(incident_summary or "Unauthorised UPI debit reported within Golden Hour via KavachLive.", body_style),
            Spacer(1, 8),
            Paragraph("4. RBI Zero-Liability & NPCI Grounding Summary", h2_style),
            Paragraph(
                rbi_guidance
                or "Reported within 3 working days under RBI Zero-Liability guidelines; bank shadow credit timeline is 10 working days. Benefiting Layer-1 mule lien requested via 1930 CFCFRMS.",
                body_style,
            ),
            Spacer(1, 14),
            Paragraph(
                "<i>Auto-assembled by KavachLive (Team Voice Kavach) on Gemini Enterprise / Google Cloud Run.</i>",
                sub_style,
            ),
        ]
    )

    doc.build(elements)
    return pdf_path


def send_chargeback_email(
    pdf_path: Path,
    ack_number: str,
    customer: dict[str, Any],
    txn: dict[str, Any],
    recipient_email: str | None = None,
) -> dict[str, Any]:
    """Send the generated PDF via Gmail SMTP if credentials are configured."""
    target = (recipient_email or DEFAULT_DISPUTE_EMAIL or customer.get("email") or "").strip()
    if not target:
        return {"sent": False, "status": "SKIPPED_NO_RECIPIENT", "recipient": None}

    if not SMTP_USER or not SMTP_APP_PASSWORD:
        return {
            "sent": False,
            "status": "READY_CONFIGURE_SMTP",
            "recipient": target,
            "note": "PDF generated & downloadable; set SMTP_USER + SMTP_APP_PASSWORD in .env to deliver via Gmail SMTP.",
        }

    msg = EmailMessage()
    msg["Subject"] = f"[URGENT Chargeback + 1930] Ack {ack_number} | UTR {txn.get('utr')} | INR {txn.get('amount_inr')}"
    msg["From"] = SMTP_USER
    msg["To"] = target
    msg.set_content(
        f"Dear Bank Dispute & Fraud Team,\n\n"
        f"Please find attached the Golden Hour UPI Chargeback & 1930 CFCFRMS Dispute Packet.\n\n"
        f"Customer: {customer.get('name')} ({customer.get('account_number_masked')})\n"
        f"12-Digit UTR: {txn.get('utr')}\n"
        f"Amount: INR {txn.get('amount_inr')}\n"
        f"1930 Ack Number: {ack_number}\n"
        f"UPI Channel Status: {customer.get('upi_status')}\n\n"
        f"Regards,\nKavachLive Automated Fraud Responder"
    )
    msg.add_attachment(
        pdf_path.read_bytes(),
        maintype="application",
        subtype="pdf",
        filename=pdf_path.name,
    )

    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15) as server:
        server.starttls()
        server.login(SMTP_USER, SMTP_APP_PASSWORD)
        server.send_message(msg)

    return {"sent": True, "status": "EMAIL_SENT_SMTP", "recipient": target}
