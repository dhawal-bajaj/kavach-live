"""PostgreSQL-ready SQLAlchemy ledger, audit log, and incident case store."""

from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    create_engine,
    desc,
)
from sqlalchemy.orm import declarative_base, relationship, sessionmaker

from backend.config import DATABASE_URL, DB_MODE

connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(DATABASE_URL, future=True, pool_pre_ping=True, connect_args=connect_args)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
Base = declarative_base()

TASK_KEYS = [
    "user_verification",
    "transaction_confirmation",
    "freeze_payment_channel",
    "cfcfrms_report_sent",
    "acknowledgement_generated",
    "chargeback_pdf_sent",
]


def default_tasks() -> dict[str, bool]:
    return {k: False for k in TASK_KEYS}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Customer(Base):
    __tablename__ = "customers"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(120), nullable=False)
    phone_number = Column(String(32), unique=True, index=True, nullable=False)
    dob = Column(String(20), nullable=False)  # YYYY-MM-DD
    verification_pin = Column(String(10), nullable=False)  # Demo 4-digit auth PIN
    email = Column(String(160), nullable=False)
    city_state = Column(String(120), nullable=False)
    bank_name = Column(String(80), nullable=False)
    account_number_masked = Column(String(32), nullable=False)
    ifsc = Column(String(20), nullable=False)
    upi_vpa = Column(String(120), nullable=False)
    upi_status = Column(String(20), default="ACTIVE", nullable=False)
    card_last4 = Column(String(8), nullable=False)
    card_status = Column(String(20), default="ACTIVE", nullable=False)
    balance_inr = Column(Float, default=100000.0, nullable=False)

    transactions = relationship("Transaction", back_populates="customer", cascade="all, delete-orphan")


class Transaction(Base):
    __tablename__ = "transactions"

    id = Column(Integer, primary_key=True, index=True)
    customer_id = Column(Integer, ForeignKey("customers.id"), nullable=False, index=True)
    utr = Column(String(20), unique=True, index=True, nullable=False)
    amount_inr = Column(Float, nullable=False)
    payee_name = Column(String(120), nullable=False)
    payee_vpa = Column(String(120), nullable=False)
    payee_bank = Column(String(80), nullable=False)
    txn_type = Column(String(32), default="UPI_DEBIT", nullable=False)
    status = Column(String(32), default="DEBITED", nullable=False)
    is_suspicious = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)

    customer = relationship("Customer", back_populates="transactions")


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id = Column(Integer, primary_key=True, index=True)
    session_id = Column(String(80), index=True, nullable=False)
    customer_id = Column(Integer, nullable=True, index=True)
    channel = Column(String(32), nullable=False)  # IN_APP | TELEPHONY_1930
    caller_from_number = Column(String(32), nullable=True)
    registered_phone = Column(String(32), nullable=True)
    event_type = Column(String(64), nullable=False)
    details_json = Column(Text, default="{}", nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class IncidentCase(Base):
    __tablename__ = "incident_cases"

    id = Column(Integer, primary_key=True, index=True)
    session_id = Column(String(80), unique=True, index=True, nullable=False)
    customer_id = Column(Integer, nullable=True, index=True)
    channel = Column(String(32), nullable=False)
    caller_from_number = Column(String(32), nullable=True)
    language_code = Column(String(20), default="hi-IN", nullable=False)
    status = Column(String(32), default="ACTIVE_CALL", nullable=False)  # ACTIVE_CALL | ESCALATED_1930 | RESOLVED
    utr = Column(String(20), nullable=True)
    amount_inr = Column(Float, nullable=True)
    incident_summary = Column(Text, default="", nullable=False)
    ack_number = Column(String(64), nullable=True)
    tasks_json = Column(Text, default=lambda: json.dumps(default_tasks()), nullable=False)
    cfcfrms_payload_json = Column(Text, default="{}", nullable=False)
    chargeback_pdf_path = Column(String(260), nullable=True)
    email_sent_to = Column(String(160), nullable=True)
    email_status = Column(String(40), nullable=True)
    transcript_json = Column(Text, default="[]", nullable=False)
    rag_citations_json = Column(Text, default="[]", nullable=False)
    usage_tokens_json = Column(Text, default="{}", nullable=False)
    estimated_cost_inr = Column(Float, default=0.0, nullable=False)
    escalation_reason = Column(Text, nullable=True)
    operator_notes = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


def init_db_and_seed() -> None:
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        if db.query(Customer).count() > 0:
            return
        now = utcnow()
        seeds = [
            {
                "customer": Customer(
                    name="Aarav Sharma",
                    phone_number="+919876543210",
                    dob="1994-08-15",
                    verification_pin="4821",
                    email="aarav.sharma@example.com",
                    city_state="Pune, Maharashtra",
                    bank_name="HDFC Bank",
                    account_number_masked="XXXX-4821",
                    ifsc="HDFC0000794",
                    upi_vpa="aarav.sharma@okhdfcbank",
                    upi_status="ACTIVE",
                    card_last4="9014",
                    card_status="ACTIVE",
                    balance_inr=142500.0,
                ),
                "txns": [
                    ("432918472910", 45000.0, "Rajesh Enterprises", "rajesh.enterprises@okicici", "ICICI Bank", "UPI_DEBIT", "DEBITED", True, 3),
                    ("432918401122", 640.0, "Swiggy Instamart", "swiggy@ybl", "Yes Bank", "UPI_DEBIT", "SETTLED", False, 95),
                    ("432917992233", 385.0, "Uber India", "uber@axisbank", "Axis Bank", "UPI_DEBIT", "SETTLED", False, 340),
                    ("432916110044", 2150.0, "BESCOM Electricity", "bescom@okhdfcbank", "HDFC Bank", "UPI_DEBIT", "SETTLED", False, 1440),
                ],
            },
            {
                "customer": Customer(
                    name="Priya Nair",
                    phone_number="+919811223344",
                    dob="1991-03-22",
                    verification_pin="7734",
                    email="priya.nair@example.com",
                    city_state="Mumbai, Maharashtra",
                    bank_name="ICICI Bank",
                    account_number_masked="XXXX-7734",
                    ifsc="ICIC0000773",
                    upi_vpa="priya.nair@okicici",
                    upi_status="ACTIVE",
                    card_last4="3319",
                    card_status="ACTIVE",
                    balance_inr=88200.0,
                ),
                "txns": [
                    ("519082341122", 28500.0, "QuickKYC Verify Desk", "kyc.update99@paytm", "Paytm Payments", "UPI_DEBIT", "DEBITED", True, 4),
                    ("519081112233", 1299.0, "Zepto Retail", "zepto@okicici", "ICICI Bank", "UPI_DEBIT", "SETTLED", False, 180),
                    ("519080998877", 450.0, "Metro Card Recharge", "dmrc@oksbi", "SBI", "UPI_DEBIT", "SETTLED", False, 720),
                ],
            },
            {
                "customer": Customer(
                    name="Karthik Subramanian",
                    phone_number="+919840112233",
                    dob="1989-11-05",
                    verification_pin="9012",
                    email="karthik.subramanian@example.com",
                    city_state="Chennai, Tamil Nadu",
                    bank_name="State Bank of India",
                    account_number_masked="XXXX-9012",
                    ifsc="SBIN0000901",
                    upi_vpa="karthik.s@oksbi",
                    upi_status="ACTIVE",
                    card_last4="6182",
                    card_status="ACTIVE",
                    balance_inr=215000.0,
                ),
                "txns": [
                    ("608812349901", 62000.0, "Courier Parcel Refund", "parcel.claim88@ybl", "Yes Bank", "UPI_DEBIT", "DEBITED", True, 2),
                    ("608811005544", 780.0, "A2B Adyar Ananda Bhavan", "a2b@okicici", "ICICI Bank", "UPI_DEBIT", "SETTLED", False, 210),
                    ("608810223344", 1500.0, "ACT Fibernet", "act@okaxis", "Axis Bank", "UPI_DEBIT", "SETTLED", False, 1600),
                ],
            },
        ]
        for entry in seeds:
            cust = entry["customer"]
            db.add(cust)
            db.flush()
            for utr, amt, pname, pvpa, pbank, ttype, st, susp, mins_ago in entry["txns"]:
                db.add(
                    Transaction(
                        customer_id=cust.id,
                        utr=utr,
                        amount_inr=amt,
                        payee_name=pname,
                        payee_vpa=pvpa,
                        payee_bank=pbank,
                        txn_type=ttype,
                        status=st,
                        is_suspicious=susp,
                        created_at=now - timedelta(minutes=mins_ago),
                    )
                )
        db.commit()


def normalize_phone(raw: str) -> str:
    digits = "".join(ch for ch in (raw or "") if ch.isdigit())
    if len(digits) == 10:
        return f"+91{digits}"
    if len(digits) == 12 and digits.startswith("91"):
        return f"+{digits}"
    if raw and raw.startswith("+"):
        return raw.strip()
    return f"+{digits}" if digits else ""


def serialize_customer(c: Customer) -> dict[str, Any]:
    return {
        "id": c.id,
        "name": c.name,
        "phone_number": c.phone_number,
        "dob": c.dob,
        "verification_pin": c.verification_pin,
        "email": c.email,
        "city_state": c.city_state,
        "bank_name": c.bank_name,
        "account_number_masked": c.account_number_masked,
        "ifsc": c.ifsc,
        "upi_vpa": c.upi_vpa,
        "upi_status": c.upi_status,
        "card_last4": c.card_last4,
        "card_status": c.card_status,
        "balance_inr": round(c.balance_inr, 2),
    }


def serialize_txn(t: Transaction) -> dict[str, Any]:
    return {
        "id": t.id,
        "customer_id": t.customer_id,
        "utr": t.utr,
        "amount_inr": round(t.amount_inr, 2),
        "payee_name": t.payee_name,
        "payee_vpa": t.payee_vpa,
        "payee_bank": t.payee_bank,
        "txn_type": t.txn_type,
        "status": t.status,
        "is_suspicious": t.is_suspicious,
        "created_at": t.created_at.isoformat() if t.created_at else None,
    }


def serialize_audit(a: AuditLog) -> dict[str, Any]:
    return {
        "id": a.id,
        "session_id": a.session_id,
        "customer_id": a.customer_id,
        "channel": a.channel,
        "caller_from_number": a.caller_from_number,
        "registered_phone": a.registered_phone,
        "event_type": a.event_type,
        "details": json.loads(a.details_json or "{}"),
        "created_at": a.created_at.isoformat() if a.created_at else None,
    }


def serialize_case(case: IncidentCase) -> dict[str, Any]:
    return {
        "id": case.id,
        "session_id": case.session_id,
        "customer_id": case.customer_id,
        "channel": case.channel,
        "caller_from_number": case.caller_from_number,
        "language_code": case.language_code,
        "status": case.status,
        "utr": case.utr,
        "amount_inr": case.amount_inr,
        "incident_summary": case.incident_summary,
        "ack_number": case.ack_number,
        "tasks": json.loads(case.tasks_json or "{}"),
        "cfcfrms_payload": json.loads(case.cfcfrms_payload_json or "{}"),
        "chargeback_pdf_ready": bool(case.chargeback_pdf_path),
        "email_sent_to": case.email_sent_to,
        "email_status": case.email_status,
        "transcript": json.loads(case.transcript_json or "[]"),
        "rag_citations": json.loads(case.rag_citations_json or "[]"),
        "usage_tokens": json.loads(case.usage_tokens_json or "{}"),
        "estimated_cost_inr": round(case.estimated_cost_inr or 0.0, 2),
        "escalation_reason": case.escalation_reason,
        "operator_notes": case.operator_notes,
        "created_at": case.created_at.isoformat() if case.created_at else None,
        "updated_at": case.updated_at.isoformat() if case.updated_at else None,
    }


def log_audit(
    db,
    session_id: str,
    channel: str,
    event_type: str,
    details: dict[str, Any],
    customer_id: int | None = None,
    caller_from_number: str | None = None,
    registered_phone: str | None = None,
) -> dict[str, Any]:
    row = AuditLog(
        session_id=session_id,
        customer_id=customer_id,
        channel=channel,
        caller_from_number=caller_from_number,
        registered_phone=registered_phone,
        event_type=event_type,
        details_json=json.dumps(details),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return serialize_audit(row)


def get_or_create_case(
    session_id: str,
    channel: str,
    customer_id: int | None = None,
    caller_from_number: str | None = None,
    language_code: str = "hi-IN",
) -> dict[str, Any]:
    with SessionLocal() as db:
        case = db.query(IncidentCase).filter(IncidentCase.session_id == session_id).first()
        if not case:
            case = IncidentCase(
                session_id=session_id,
                customer_id=customer_id,
                channel=channel,
                caller_from_number=caller_from_number,
                language_code=language_code,
                tasks_json=json.dumps(default_tasks()),
            )
            db.add(case)
            db.commit()
            db.refresh(case)
        return serialize_case(case)


def update_case_fields(session_id: str, **updates: Any) -> dict[str, Any] | None:
    with SessionLocal() as db:
        case = db.query(IncidentCase).filter(IncidentCase.session_id == session_id).first()
        if not case:
            return None
        for key, value in updates.items():
            if key == "tasks_merge" and isinstance(value, dict):
                curr = json.loads(case.tasks_json or "{}")
                curr.update(value)
                case.tasks_json = json.dumps(curr)
            elif key == "append_transcript" and isinstance(value, dict):
                curr = json.loads(case.transcript_json or "[]")
                curr.append(value)
                case.transcript_json = json.dumps(curr[-120:])
            elif key == "append_citation" and isinstance(value, dict):
                curr = json.loads(case.rag_citations_json or "[]")
                curr.append(value)
                case.rag_citations_json = json.dumps(curr[-12:])
            elif hasattr(case, key):
                setattr(case, key, value)
        case.updated_at = utcnow()
        db.commit()
        db.refresh(case)
        return serialize_case(case)


def inject_fraud_transaction(customer_id: int, amount_inr: float = 49500.0) -> dict[str, Any]:
    with SessionLocal() as db:
        cust = db.query(Customer).filter(Customer.id == customer_id).first()
        if not cust:
            raise ValueError("Customer not found")
        utr = f"{random.randint(700000, 999999)}{random.randint(100000, 999999)}"
        txn = Transaction(
            customer_id=cust.id,
            utr=utr,
            amount_inr=amount_inr,
            payee_name="Unknown Merchant (QR Scam)",
            payee_vpa=f"refund.desk{random.randint(10,99)}@okaxis",
            payee_bank="Axis Bank",
            txn_type="UPI_DEBIT",
            status="DEBITED",
            is_suspicious=True,
            created_at=utcnow(),
        )
        cust.balance_inr = max(0.0, cust.balance_inr - amount_inr)
        db.add(txn)
        db.commit()
        db.refresh(txn)
        return serialize_txn(txn)


def reset_customer_demo_state(customer_id: int) -> dict[str, Any]:
    with SessionLocal() as db:
        cust = db.query(Customer).filter(Customer.id == customer_id).first()
        if not cust:
            raise ValueError("Customer not found")
        cust.upi_status = "ACTIVE"
        cust.card_status = "ACTIVE"
        db.commit()
        db.refresh(cust)
        return serialize_customer(cust)


def db_health_summary() -> dict[str, Any]:
    return {"mode": DB_MODE, "url_masked": DATABASE_URL.split("@")[-1] if "@" in DATABASE_URL else DATABASE_URL}
