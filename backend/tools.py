"""Tool execution layer connecting Gemini Live function calls to Postgres ledger, RAG, PDF/SMTP, and 1930 Operator Desk."""

from __future__ import annotations

import json
import random
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import desc

from backend.database import (
    Customer,
    IncidentCase,
    SessionLocal,
    Transaction,
    log_audit,
    normalize_phone,
    serialize_customer,
    serialize_txn,
    update_case_fields,
)
from backend.packet_service import generate_chargeback_pdf, send_chargeback_email
from backend.prompts import CHAIN_PROMPTS
from backend.rag_service import query_rbi_npci_rag
from backend.session_hub import hub


async def execute_tool(
    session_id: str,
    channel: str,
    caller_from_number: str | None,
    recipient_email_override: str | None,
    fn_name: str,
    args: dict[str, Any],
) -> dict[str, Any]:
    """Execute a tool requested by Gemini Live API and broadcast live UI updates."""

    if fn_name == "get_next_prompt":
        completed = str(args.get("completed_stage", "")).upper()
        mapping = {
            "STAGE_1_VERIFY": CHAIN_PROMPTS["STAGE_2_TRIAGE"],
            "STAGE_2_TRIAGE": CHAIN_PROMPTS["STAGE_3_FREEZE"],
            "STAGE_3_FREEZE": CHAIN_PROMPTS["STAGE_4_PACKET"],
        }
        return {"next_instruction": mapping.get(completed, CHAIN_PROMPTS["STAGE_4_PACKET"])}

    if fn_name == "lookup_customer_by_phone":
        raw_phone = str(args.get("phone_number", ""))
        norm = normalize_phone(raw_phone)
        with SessionLocal() as db:
            cust = db.query(Customer).filter(Customer.phone_number == norm).first()
            if not cust:
                # Try last 10 digits match
                last10 = "".join(c for c in raw_phone if c.isdigit())[-10:]
                if len(last10) == 10:
                    cust = db.query(Customer).filter(Customer.phone_number.like(f"%{last10}")).first()
            if not cust:
                log_audit(
                    db, session_id, channel, "PHONE_LOOKUP_MISS",
                    {"queried_phone": raw_phone}, caller_from_number=caller_from_number,
                )
                return {"found": False, "message": "No account matched that mobile number. Ask caller to repeat slowly."}

            cust_data = serialize_customer(cust)
            audit = log_audit(
                db, session_id, channel, "ALTERNATE_CALLER_PHONE_LOGGED",
                {
                    "note": "Caller dialed from another number and provided registered UPI phone.",
                    "registered_phone": cust.phone_number,
                    "caller_from_number": caller_from_number,
                },
                customer_id=cust.id,
                caller_from_number=caller_from_number,
                registered_phone=cust.phone_number,
            )
        update_case_fields(session_id, customer_id=cust_data["id"])
        await hub.broadcast_session(session_id, {"type": "customer_identified", "customer": cust_data, "audit": audit})
        return {
            "found": True,
            "customer_id": cust_data["id"],
            "customer_name": cust_data["name"],
            "bank_name": cust_data["bank_name"],
            "registered_phone": cust_data["phone_number"],
            "caller_from_number_logged": caller_from_number,
        }

    if fn_name == "verify_caller_identity":
        customer_id = int(args.get("customer_id", 0))
        dob_in = str(args.get("dob", "")).strip()
        pin_in = "".join(c for c in str(args.get("verification_pin", "")) if c.isdigit())

        with SessionLocal() as db:
            cust = db.query(Customer).filter(Customer.id == customer_id).first()
            if not cust:
                return {"verified": False, "reason": "Customer record not found."}

            dob_ok = (dob_in == cust.dob) or (cust.dob.replace("-", "") in dob_in.replace("-", ""))
            pin_ok = pin_in == cust.verification_pin
            # Demo friendliness: if user speaks DOB year + month or exact PIN, check cleanly
            if not dob_ok and len(dob_in) >= 4 and cust.dob[:4] in dob_in:
                # Allow natural spoken dates if year & day match
                day = cust.dob.split("-")[2]
                if day.lstrip("0") in dob_in:
                    dob_ok = True

            if not (dob_ok and pin_ok):
                log_audit(
                    db, session_id, channel, "VERIFICATION_FAILED",
                    {"dob_match": dob_ok, "pin_match": pin_ok},
                    customer_id=cust.id,
                    caller_from_number=caller_from_number,
                    registered_phone=cust.phone_number,
                )
                return {
                    "verified": False,
                    "dob_match": dob_ok,
                    "pin_match": pin_ok,
                    "message": "Verification mismatch. Politely ask the caller to re-confirm Date of Birth and 4-digit Demo PIN.",
                }

            cust_data = serialize_customer(cust)
            audit = log_audit(
                db, session_id, channel, "USER_VERIFIED",
                {"method": "DOB + 4-digit Demo Auth PIN", "caller_from_number": caller_from_number},
                customer_id=cust.id,
                caller_from_number=caller_from_number,
                registered_phone=cust.phone_number,
            )

        case = update_case_fields(
            session_id,
            customer_id=cust_data["id"],
            tasks_merge={"user_verification": True},
        )
        await hub.broadcast_session(
            session_id,
            {"type": "task_update", "tasks": case["tasks"], "customer": cust_data, "audit": audit},
        )
        return {
            "verified": True,
            "customer_id": cust_data["id"],
            "name": cust_data["name"],
            "bank_name": cust_data["bank_name"],
            "upi_vpa": cust_data["upi_vpa"],
        }

    if fn_name == "get_recent_transactions":
        customer_id = int(args.get("customer_id", 0))
        with SessionLocal() as db:
            case_row = db.query(IncidentCase).filter(IncidentCase.session_id == session_id).first()
            tasks = json.loads(case_row.tasks_json) if case_row else {}
            if not tasks.get("user_verification"):
                return {"error": "Blocked: Caller must pass verify_caller_identity first."}

            txns = (
                db.query(Transaction)
                .filter(Transaction.customer_id == customer_id)
                .order_by(desc(Transaction.created_at))
                .limit(5)
                .all()
            )
            serialized = [serialize_txn(t) for t in txns]
        await hub.broadcast_session(session_id, {"type": "transactions_fetched", "transactions": serialized})
        return {"transactions": serialized}

    if fn_name == "confirm_fraud_transaction":
        customer_id = int(args.get("customer_id", 0))
        utr = "".join(c for c in str(args.get("utr", "")) if c.isdigit())
        summary = str(args.get("incident_summary", "")).strip()

        with SessionLocal() as db:
            txn = db.query(Transaction).filter(Transaction.customer_id == customer_id, Transaction.utr == utr).first()
            if not txn:
                return {"confirmed": False, "error": f"UTR {utr} not found in customer ledger."}
            txn.status = "DISPUTED_FRAUD"
            txn.is_suspicious = True
            cust = db.query(Customer).filter(Customer.id == customer_id).first()
            db.commit()
            txn_data = serialize_txn(txn)
            audit = log_audit(
                db, session_id, channel, "TRANSACTION_CONFIRMED_FRAUD",
                {"utr": utr, "amount_inr": txn.amount_inr, "payee_vpa": txn.payee_vpa, "summary": summary},
                customer_id=customer_id,
                caller_from_number=caller_from_number,
                registered_phone=cust.phone_number if cust else None,
            )

        case = update_case_fields(
            session_id,
            utr=utr,
            amount_inr=txn_data["amount_inr"],
            incident_summary=summary,
            tasks_merge={"transaction_confirmation": True},
        )
        await hub.broadcast_session(
            session_id,
            {"type": "transaction_confirmed", "transaction": txn_data, "tasks": case["tasks"], "audit": audit},
        )
        return {"confirmed": True, "transaction": txn_data}

    if fn_name == "search_rbi_npci_policy":
        query = str(args.get("query", "RBI zero liability 3 working days NPCI UDIR chargeback"))
        rag_result = await query_rbi_npci_rag(query=query, top_k=3)
        update_case_fields(
            session_id,
            append_citation={
                "query": query,
                "engine": rag_result["engine"],
                "citations": rag_result["citations"],
            },
        )
        await hub.broadcast_session(session_id, {"type": "rag_citation", **rag_result})
        return rag_result

    if fn_name == "freeze_payment_channel":
        customer_id = int(args.get("customer_id", 0))
        channel_type = str(args.get("channel_type", "UPI")).upper()
        reason = str(args.get("reason", "Unauthorised UPI fraud reported"))
        confirmed_verbally = bool(args.get("caller_confirmed_verbally", False))

        with SessionLocal() as db:
            case_row = db.query(IncidentCase).filter(IncidentCase.session_id == session_id).first()
            tasks = json.loads(case_row.tasks_json) if case_row else {}
            if not tasks.get("user_verification") or not tasks.get("transaction_confirmation"):
                return {
                    "frozen": False,
                    "error": "Guardrail blocked: Must verify caller AND confirm disputed transaction before freezing.",
                }
            if not confirmed_verbally:
                return {
                    "frozen": False,
                    "error": "Guardrail blocked: Caller must unmistakably confirm verbally before freezing.",
                }

            cust = db.query(Customer).filter(Customer.id == customer_id).first()
            if not cust:
                return {"frozen": False, "error": "Customer not found."}

            if channel_type in ("UPI", "BOTH"):
                cust.upi_status = "FROZEN"
            if channel_type in ("CARD", "BOTH"):
                cust.card_status = "FROZEN"
            db.commit()
            db.refresh(cust)
            cust_data = serialize_customer(cust)
            audit = log_audit(
                db, session_id, channel, "PAYMENT_CHANNEL_FROZEN",
                {
                    "channel_type": channel_type,
                    "upi_status": cust.upi_status,
                    "card_status": cust.card_status,
                    "reason": reason,
                },
                customer_id=cust.id,
                caller_from_number=caller_from_number,
                registered_phone=cust.phone_number,
            )

        case = update_case_fields(session_id, tasks_merge={"freeze_payment_channel": True})
        await hub.broadcast_session(
            session_id,
            {"type": "channel_frozen", "customer": cust_data, "tasks": case["tasks"], "audit": audit},
        )
        return {
            "frozen": True,
            "upi_status": cust_data["upi_status"],
            "card_status": cust_data["card_status"],
            "audit_id": audit["id"],
        }

    if fn_name == "submit_cfcfrms_and_generate_packet":
        customer_id = int(args.get("customer_id", 0))
        utr = "".join(c for c in str(args.get("utr", "")) if c.isdigit())
        summary = str(args.get("incident_summary", "Unauthorised UPI debit reported during Golden Hour."))
        fraud_category = str(args.get("fraud_category", "Unauthorised UPI Debit"))

        with SessionLocal() as db:
            cust = db.query(Customer).filter(Customer.id == customer_id).first()
            if not cust:
                return {"submitted": False, "error": "Customer not found."}
            txn = db.query(Transaction).filter(Transaction.customer_id == customer_id, Transaction.utr == utr).first()
            if not txn:
                txn = (
                    db.query(Transaction)
                    .filter(Transaction.customer_id == customer_id)
                    .order_by(desc(Transaction.created_at))
                    .first()
                )
            if not txn:
                return {"submitted": False, "error": "Transaction not found."}

            cust_data = serialize_customer(cust)
            txn_data = serialize_txn(txn)

        ack_number = f"ACK-1930-{datetime.now(timezone.utc).strftime('%Y%m%d')}-{random.randint(1000, 9999)}"
        cfcfrms_payload = {
            "system": "I4C_CFCFRMS_1930",
            "acknowledgement_number": ack_number,
            "submitted_at_utc": datetime.now(timezone.utc).isoformat(),
            "entry_channel": channel,
            "caller_from_number": caller_from_number or cust_data["phone_number"],
            "victim_registered_mobile": cust_data["phone_number"],
            "victim_name": cust_data["name"],
            "victim_bank": cust_data["bank_name"],
            "victim_vpa": cust_data["upi_vpa"],
            "utr": txn_data["utr"],
            "amount_inr": txn_data["amount_inr"],
            "beneficiary_bank": txn_data["payee_bank"],
            "beneficiary_vpa": txn_data["payee_vpa"],
            "fraud_category": fraud_category,
            "layer1_lien_freeze_requested": True,
            "summary": summary,
        }

        rag_summary = await query_rbi_npci_rag("RBI zero liability 3 working days 10 working days shadow credit", top_k=1)
        rbi_text = rag_summary["citations"][0]["excerpt"][:450] if rag_summary.get("citations") else ""

        pdf_path = generate_chargeback_pdf(
            session_id=session_id,
            ack_number=ack_number,
            customer=cust_data,
            txn=txn_data,
            incident_summary=summary,
            channel=channel,
            caller_from_number=caller_from_number,
            rbi_guidance=rbi_text,
        )
        email_result = send_chargeback_email(
            pdf_path=pdf_path,
            ack_number=ack_number,
            customer=cust_data,
            txn=txn_data,
            recipient_email=recipient_email_override,
        )

        with SessionLocal() as db:
            audit = log_audit(
                db, session_id, channel, "CFCFRMS_AND_CHARGEBACK_DISPATCHED",
                {
                    "ack_number": ack_number,
                    "utr": txn_data["utr"],
                    "pdf_file": pdf_path.name,
                    "email_result": email_result,
                },
                customer_id=cust_data["id"],
                caller_from_number=caller_from_number,
                registered_phone=cust_data["phone_number"],
            )

        case = update_case_fields(
            session_id,
            utr=txn_data["utr"],
            amount_inr=txn_data["amount_inr"],
            incident_summary=summary,
            ack_number=ack_number,
            cfcfrms_payload_json=json.dumps(cfcfrms_payload),
            chargeback_pdf_path=str(pdf_path),
            email_sent_to=email_result.get("recipient"),
            email_status=email_result.get("status"),
            tasks_merge={
                "cfcfrms_report_sent": True,
                "acknowledgement_generated": True,
                "chargeback_pdf_sent": True,
            },
        )
        await hub.broadcast_session(
            session_id,
            {
                "type": "packet_dispatched",
                "ack_number": ack_number,
                "cfcfrms_payload": cfcfrms_payload,
                "pdf_url": f"/api/cases/{session_id}/packet.pdf",
                "email_result": email_result,
                "tasks": case["tasks"],
                "audit": audit,
            },
        )
        # Also notify Operator Desk so 1930 view stays synced with all reported incidents
        await hub.broadcast_operator({"type": "case_updated", "case": case})
        return {
            "submitted": True,
            "ack_number": ack_number,
            "cfcfrms_lien_status": "LAYER1_MULE_FREEZE_BROADCASTED",
            "chargeback_pdf_filename": pdf_path.name,
            "email_status": email_result["status"],
            "email_recipient": email_result.get("recipient"),
        }

    if fn_name == "escalate_to_1930_operator":
        reason = str(args.get("reason", "Caller requested 1930 human operator escalation"))
        urgency = str(args.get("urgency", "HIGH"))
        customer_id = int(args.get("customer_id", 0)) or None

        with SessionLocal() as db:
            audit = log_audit(
                db, session_id, channel, "ESCALATED_TO_1930_OPERATOR",
                {"reason": reason, "urgency": urgency},
                customer_id=customer_id,
                caller_from_number=caller_from_number,
            )
        case = update_case_fields(
            session_id,
            status="ESCALATED_1930",
            escalation_reason=f"[{urgency}] {reason}",
        )
        await hub.broadcast_session(
            session_id,
            {"type": "escalated_1930", "case": case, "audit": audit},
        )
        await hub.broadcast_operator({"type": "new_escalation", "case": case})
        return {
            "escalated": True,
            "destination": "1930 Helpline Operator Desk",
            "message": "Live call context, transcript, and UTR brief transferred to the 1930 Operator Desk.",
        }

    return {"error": f"Unknown tool {fn_name}"}
