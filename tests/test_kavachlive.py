"""End-to-end tests for KavachLive ledger, guardrails, RAG, PDF/CFCFRMS, and FastAPI endpoints."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

from fastapi.testclient import TestClient

from backend.database import get_or_create_case, init_db_and_seed, reset_customer_demo_state
from backend.main import app
from backend.rag_service import query_rbi_npci_rag
from backend.tools import execute_tool


def test_health_and_config_and_ledger_endpoints():
    init_db_and_seed()
    with TestClient(app) as client:
        h = client.get("/health")
        assert h.status_code == 200
        assert h.json()["status"] == "ok"

        cfg = client.get("/api/config")
        assert cfg.status_code == 200
        assert len(cfg.json()["languages"]) == 3

        custs = client.get("/api/customers")
        assert custs.status_code == 200
        assert len(custs.json()) >= 3

        led = client.get("/api/ledger/1")
        assert led.status_code == 200
        assert len(led.json()["transactions"]) >= 4

        inj = client.post("/api/ledger/1/inject-fraud", json={"amount_inr": 19999})
        assert inj.status_code == 200
        assert inj.json()["transaction"]["is_suspicious"] is True

        twiml = client.post(
            "/twilio/voice",
            data={"From": "+919999888877", "To": "+15550001111"},
        )
        assert twiml.status_code == 200
        assert "<Stream url=" in twiml.text
        assert "+919999888877" in twiml.text


def test_rag_policy_retrieval():
    res = asyncio.run(query_rbi_npci_rag("RBI zero liability 3 working days shadow credit"))
    assert res["citations"]
    combined = " ".join(c["excerpt"] for c in res["citations"]).lower()
    assert "3 working days" in combined


def test_tool_guardrails_and_full_golden_hour_flow():
    init_db_and_seed()
    reset_customer_demo_state(1)
    sid = f"test-session-{uuid.uuid4().hex[:8]}"
    get_or_create_case(sid, "TELEPHONY_1930", caller_from_number="+919900112233")

    # 1. Guardrail check: cannot freeze before verification & confirmation
    blocked = asyncio.run(
        execute_tool(
            sid, "TELEPHONY_1930", "+919900112233", None,
            "freeze_payment_channel",
            {"customer_id": 1, "channel_type": "UPI", "reason": "test", "caller_confirmed_verbally": True},
        )
    )
    assert blocked["frozen"] is False
    assert "Guardrail blocked" in blocked["error"]

    # 2. Alternate phone lookup logs both calling number and registered phone
    lk = asyncio.run(
        execute_tool(
            sid, "TELEPHONY_1930", "+919900112233", None,
            "lookup_customer_by_phone",
            {"phone_number": "9876543210"},
        )
    )
    assert lk["found"] is True
    assert lk["customer_id"] == 1

    # 3. Verify caller identity
    ver = asyncio.run(
        execute_tool(
            sid, "TELEPHONY_1930", "+919900112233", None,
            "verify_caller_identity",
            {"customer_id": 1, "dob": "1994-08-15", "verification_pin": "4821"},
        )
    )
    assert ver["verified"] is True

    # 4. Fetch recent transactions
    txns = asyncio.run(
        execute_tool(
            sid, "TELEPHONY_1930", "+919900112233", None,
            "get_recent_transactions",
            {"customer_id": 1},
        )
    )
    utr = txns["transactions"][0]["utr"]

    # 5. Confirm disputed txn
    conf = asyncio.run(
        execute_tool(
            sid, "TELEPHONY_1930", "+919900112233", None,
            "confirm_fraud_transaction",
            {"customer_id": 1, "utr": utr, "incident_summary": "Phishing collect request approved by mistake"},
        )
    )
    assert conf["confirmed"] is True

    # 6. Guardrail check: cannot freeze without verbal confirmation
    blocked2 = asyncio.run(
        execute_tool(
            sid, "TELEPHONY_1930", "+919900112233", None,
            "freeze_payment_channel",
            {"customer_id": 1, "channel_type": "UPI", "reason": "fraud", "caller_confirmed_verbally": False},
        )
    )
    assert blocked2["frozen"] is False

    # 7. Freeze succeeds once confirmed
    frz = asyncio.run(
        execute_tool(
            sid, "TELEPHONY_1930", "+919900112233", None,
            "freeze_payment_channel",
            {"customer_id": 1, "channel_type": "UPI", "reason": "fraud", "caller_confirmed_verbally": True},
        )
    )
    assert frz["frozen"] is True
    assert frz["upi_status"] == "FROZEN"

    # 8. Submit CFCFRMS & generate Chargeback PDF
    pkt = asyncio.run(
        execute_tool(
            sid, "TELEPHONY_1930", "+919900112233", None,
            "submit_cfcfrms_and_generate_packet",
            {"customer_id": 1, "utr": utr, "incident_summary": "Phishing collect scam"},
        )
    )
    assert pkt["submitted"] is True
    assert pkt["ack_number"].startswith("ACK-1930-")

    # 9. Verify PDF endpoint & Operator resolution
    with TestClient(app) as client:
        pdf_resp = client.get(f"/api/cases/{sid}/packet.pdf")
        assert pdf_resp.status_code == 200
        assert pdf_resp.headers["content-type"] == "application/pdf"

        esc = asyncio.run(
            execute_tool(
                sid, "TELEPHONY_1930", "+919900112233", None,
                "escalate_to_1930_operator",
                {"customer_id": 1, "reason": "Victim also installed AnyDesk", "urgency": "CRITICAL"},
            )
        )
        assert esc["escalated"] is True

        res_resp = client.post(
            f"/api/operator/cases/{sid}/resolve",
            json={"operator_notes": "Lien placed on beneficiary ICICI mule account."},
        )
        assert res_resp.status_code == 200
        assert res_resp.json()["case"]["status"] == "RESOLVED"

    # Restore demo state cleanly
    reset_customer_demo_state(1)
