"""FastAPI orchestrator serving Vanilla JS UI, In-App WebSocket, Twilio Media Streams, and 1930 Operator Desk."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import desc

from backend.config import (
    DEFAULT_DISPUTE_EMAIL,
    FRONTEND_DIR,
    GEMINI_LIVE_MODEL,
    GOOGLE_CLOUD_LOCATION,
    GOOGLE_CLOUD_PROJECT,
    PUBLIC_BASE_URL,
    SMTP_APP_PASSWORD,
    SMTP_USER,
    TWILIO_PHONE_NUMBER,
    USE_VERTEXAI,
    VERTEX_RAG_CORPUS,
)
from backend.database import (
    AuditLog,
    Customer,
    IncidentCase,
    SessionLocal,
    Transaction,
    db_health_summary,
    get_or_create_case,
    init_db_and_seed,
    inject_fraud_transaction,
    log_audit,
    normalize_phone,
    reset_customer_demo_state,
    serialize_audit,
    serialize_case,
    serialize_customer,
    serialize_txn,
    update_case_fields,
)
from backend.live_orchestrator import KavachLiveBridge
from backend.prompts import LANGUAGE_PROFILES
from backend.rag_service import query_rbi_npci_rag
from backend.session_hub import hub

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("kavachlive.api")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db_and_seed()
    logger.info("KavachLive initialized | DB=%s | VertexAI=%s | Model=%s", db_health_summary()["mode"], USE_VERTEXAI, GEMINI_LIVE_MODEL)
    yield


app = FastAPI(title="KavachLive - Golden Hour UPI Fraud Responder", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class InjectFraudBody(BaseModel):
    amount_inr: float = 49500.0


class ResolveCaseBody(BaseModel):
    operator_notes: str = "Layer-1 mule lien requested via CFCFRMS; case closed by 1930 operator."


class RagTestBody(BaseModel):
    query: str = "RBI zero liability 3 working days"


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "project": GOOGLE_CLOUD_PROJECT,
        "location": GOOGLE_CLOUD_LOCATION,
        "use_vertexai": USE_VERTEXAI,
        "model": GEMINI_LIVE_MODEL,
        "db": db_health_summary(),
        "rag_mode": "Vertex AI RAG Engine" if VERTEX_RAG_CORPUS else "Local Policy Corpus (Vertex AI RAG Ready)",
    }


@app.get("/api/config")
async def get_public_config() -> dict[str, Any]:
    return {
        "twilio_phone_number": TWILIO_PHONE_NUMBER,
        "languages": [{"code": k, "label": v["label"]} for k, v in LANGUAGE_PROFILES.items()],
        "model": GEMINI_LIVE_MODEL,
        "project": GOOGLE_CLOUD_PROJECT,
        "db": db_health_summary(),
        "rag_engine": "Vertex AI RAG Engine" if VERTEX_RAG_CORPUS else "Local Policy Corpus (Vertex AI RAG Ready)",
        "vertex_rag_corpus": VERTEX_RAG_CORPUS or None,
        "smtp_configured": bool(SMTP_USER and SMTP_APP_PASSWORD),
        "default_dispute_email": DEFAULT_DISPUTE_EMAIL,
        "latest_telephony_session_id": hub.latest_telephony_session_id,
    }


@app.get("/api/customers")
async def list_customers() -> list[dict[str, Any]]:
    with SessionLocal() as db:
        rows = db.query(Customer).order_by(Customer.id).all()
        return [serialize_customer(c) for c in rows]


@app.get("/api/ledger/{customer_id}")
async def get_customer_ledger(customer_id: int) -> dict[str, Any]:
    with SessionLocal() as db:
        cust = db.query(Customer).filter(Customer.id == customer_id).first()
        if not cust:
            raise HTTPException(status_code=404, detail="Customer not found")
        txns = (
            db.query(Transaction)
            .filter(Transaction.customer_id == customer_id)
            .order_by(desc(Transaction.created_at))
            .limit(15)
            .all()
        )
        audits = (
            db.query(AuditLog)
            .filter((AuditLog.customer_id == customer_id) | (AuditLog.customer_id.is_(None)))
            .order_by(desc(AuditLog.created_at))
            .limit(25)
            .all()
        )
        return {
            "customer": serialize_customer(cust),
            "transactions": [serialize_txn(t) for t in txns],
            "audit_logs": [serialize_audit(a) for a in audits],
        }


@app.post("/api/ledger/{customer_id}/inject-fraud")
async def api_inject_fraud(customer_id: int, body: InjectFraudBody) -> dict[str, Any]:
    try:
        txn = inject_fraud_transaction(customer_id=customer_id, amount_inr=body.amount_inr)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"injected": True, "transaction": txn}


@app.post("/api/ledger/{customer_id}/reset")
async def api_reset_customer(customer_id: int) -> dict[str, Any]:
    try:
        cust = reset_customer_demo_state(customer_id=customer_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"reset": True, "customer": cust}


@app.get("/api/cases")
async def list_cases() -> list[dict[str, Any]]:
    with SessionLocal() as db:
        rows = db.query(IncidentCase).order_by(desc(IncidentCase.updated_at)).limit(30).all()
        return [serialize_case(c) for c in rows]


@app.get("/api/cases/{session_id}")
async def get_case(session_id: str) -> dict[str, Any]:
    with SessionLocal() as db:
        row = db.query(IncidentCase).filter(IncidentCase.session_id == session_id).first()
        if not row:
            raise HTTPException(status_code=404, detail="Case not found")
        cust_data = None
        if row.customer_id:
            cust = db.query(Customer).filter(Customer.id == row.customer_id).first()
            if cust:
                cust_data = serialize_customer(cust)
        return {"case": serialize_case(row), "customer": cust_data}


@app.get("/api/cases/{session_id}/packet.pdf")
async def download_packet_pdf(session_id: str):
    with SessionLocal() as db:
        row = db.query(IncidentCase).filter(IncidentCase.session_id == session_id).first()
        if not row or not row.chargeback_pdf_path:
            raise HTTPException(status_code=404, detail="Chargeback PDF not generated yet")
        pdf_file = Path(row.chargeback_pdf_path)
        if not pdf_file.exists():
            raise HTTPException(status_code=404, detail="PDF file missing on disk")
        return FileResponse(
            path=str(pdf_file),
            media_type="application/pdf",
            filename=pdf_file.name,
            headers={"Content-Disposition": f'inline; filename="{pdf_file.name}"'},
        )


@app.post("/api/operator/cases/{session_id}/resolve")
async def resolve_operator_case(session_id: str, body: ResolveCaseBody) -> dict[str, Any]:
    case = update_case_fields(
        session_id,
        status="RESOLVED",
        operator_notes=body.operator_notes,
    )
    if not case:
        raise HTTPException(status_code=404, detail="Case not found")
    with SessionLocal() as db:
        log_audit(
            db,
            session_id=session_id,
            channel=case["channel"],
            event_type="OPERATOR_1930_RESOLVED",
            details={"notes": body.operator_notes},
            customer_id=case.get("customer_id"),
            caller_from_number=case.get("caller_from_number"),
        )
    await hub.broadcast_session(session_id, {"type": "operator_resolved", "case": case})
    await hub.broadcast_operator({"type": "case_updated", "case": case})
    return {"resolved": True, "case": case}


@app.post("/api/rag/test")
async def test_rag(body: RagTestBody) -> dict[str, Any]:
    return await query_rbi_npci_rag(body.query, top_k=3)


# ---------------------------------------------------------------------------
# Entry Channel 2: Twilio Voice Webhook & Bidirectional Media Streams
# ---------------------------------------------------------------------------

@app.post("/twilio/voice")
async def twilio_voice_webhook(request: Request) -> Response:
    form = await request.form()
    from_number = str(form.get("From", "Unknown"))
    to_number = str(form.get("To", TWILIO_PHONE_NUMBER))
    lang = request.query_params.get("lang", "hi-IN")

    # Derive wss:// URL cleanly behind Cloud Run / reverse proxy
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    host = request.headers.get("x-forwarded-host", request.headers.get("host", "localhost:8080"))
    ws_scheme = "wss" if proto == "https" else "ws"
    stream_url = f"{ws_scheme}://{host}/ws/twilio"

    twiml = f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
    <Connect>
        <Stream url="{escape(stream_url)}">
            <Parameter name="from_number" value="{escape(from_number)}" />
            <Parameter name="to_number" value="{escape(to_number)}" />
            <Parameter name="lang" value="{escape(lang)}" />
        </Stream>
    </Connect>
</Response>"""
    return Response(content=twiml, media_type="application/xml")


@app.websocket("/ws/twilio")
async def twilio_media_stream(ws: WebSocket) -> None:
    await ws.accept()
    session_id = f"tel-{uuid.uuid4().hex[:10]}"
    stream_sid: str | None = None
    bridge: KavachLiveBridge | None = None
    live_task: asyncio.Task | None = None

    async def send_twilio_audio(pcm24: bytes) -> None:
        if not bridge or not stream_sid:
            return
        payload = bridge.pcm24_to_twilio_mulaw_b64(pcm24)
        await ws.send_json({"event": "media", "streamSid": stream_sid, "media": {"payload": payload}})

    async def send_twilio_clear() -> None:
        if stream_sid:
            await ws.send_json({"event": "clear", "streamSid": stream_sid})

    try:
        while True:
            raw_msg = await ws.receive_text()
            data = json.loads(raw_msg)
            event = data.get("event")

            if event == "start":
                start_info = data.get("start", {})
                stream_sid = start_info.get("streamSid")
                custom = start_info.get("customParameters", {}) or {}
                from_number = custom.get("from_number", "Unknown")
                lang_key = custom.get("lang", "hi-IN")

                norm_from = normalize_phone(from_number)
                matched_customer = None
                with SessionLocal() as db:
                    cust = db.query(Customer).filter(Customer.phone_number == norm_from).first()
                    if not cust and len(norm_from) >= 10:
                        cust = db.query(Customer).filter(Customer.phone_number.like(f"%{norm_from[-10:]}")).first()
                    if cust:
                        matched_customer = serialize_customer(cust)
                        log_audit(
                            db, session_id, "TELEPHONY_1930", "TELEPHONY_CALL_MATCHED",
                            {"from_number": from_number},
                            customer_id=cust.id,
                            caller_from_number=from_number,
                            registered_phone=cust.phone_number,
                        )
                    else:
                        log_audit(
                            db, session_id, "TELEPHONY_1930", "TELEPHONY_CALL_UNRECOGNIZED_NUMBER",
                            {"from_number": from_number, "note": "Will ask caller for UPI-registered mobile number."},
                            caller_from_number=from_number,
                        )

                if matched_customer:
                    ctx = (
                        f"Caller dialed from {from_number}, which matched customer_id={matched_customer['id']} "
                        f"({matched_customer['name']}, {matched_customer['bank_name']}). "
                        f"Still ask for Date of Birth and 4-digit Demo Verification PIN before calling verify_caller_identity."
                    )
                else:
                    ctx = (
                        f"Caller dialed from {from_number}, which did NOT auto-match any customer in the ledger "
                        f"(they may be calling from an alternate phone because theirs is compromised). "
                        f"Ask for their UPI-registered 10-digit mobile number and call lookup_customer_by_phone first."
                    )

                case = get_or_create_case(
                    session_id=session_id,
                    channel="TELEPHONY_1930",
                    customer_id=matched_customer["id"] if matched_customer else None,
                    caller_from_number=from_number,
                    language_code=lang_key,
                )
                hub.latest_telephony_session_id = session_id
                await hub.broadcast_session(
                    session_id,
                    {"type": "telephony_call_started", "case": case, "customer": matched_customer, "from_number": from_number},
                )
                await hub.broadcast_operator({"type": "case_updated", "case": case})

                bridge = KavachLiveBridge(
                    session_id=session_id,
                    channel="TELEPHONY_1930",
                    language_key=lang_key,
                    customer_context=ctx,
                    on_audio_out=send_twilio_audio,
                    on_interrupt=send_twilio_clear,
                    caller_from_number=from_number,
                    recipient_email=DEFAULT_DISPUTE_EMAIL or None,
                    noisy_mode=False,
                )
                live_task = asyncio.create_task(bridge.run())

            elif event == "media" and bridge:
                payload = data.get("media", {}).get("payload")
                if payload:
                    await bridge.send_twilio_mulaw(payload)

            elif event == "stop":
                break

    except WebSocketDisconnect:
        logger.info("Twilio media stream disconnected: %s", session_id)
    finally:
        if bridge:
            await bridge.close()
        if live_task:
            live_task.cancel()


# ---------------------------------------------------------------------------
# Entry Channel 1: In-App Emergency Voice WebSocket
# ---------------------------------------------------------------------------

@app.websocket("/ws/inapp/{session_id}")
async def inapp_voice_ws(ws: WebSocket, session_id: str) -> None:
    await ws.accept()
    qp = ws.query_params
    customer_id = int(qp.get("customer_id", "1"))
    lang_key = qp.get("lang", "hi-IN")
    noisy_mode = qp.get("noisy", "false").lower() == "true"
    recipient_email = qp.get("email", "").strip() or DEFAULT_DISPUTE_EMAIL or None

    with SessionLocal() as db:
        cust = db.query(Customer).filter(Customer.id == customer_id).first()
        cust_data = serialize_customer(cust) if cust else None
        if cust:
            log_audit(
                db, session_id, "IN_APP", "IN_APP_EMERGENCY_CALL_STARTED",
                {"language": lang_key, "noisy_mode": noisy_mode},
                customer_id=cust.id,
                caller_from_number=cust.phone_number,
                registered_phone=cust.phone_number,
            )

    if cust_data:
        ctx = (
            f"In-App authenticated session for customer_id={cust_data['id']} "
            f"({cust_data['name']}, {cust_data['bank_name']}, Registered Mobile {cust_data['phone_number']}). "
            f"For strict security verification, still ask once for Date of Birth and 4-digit Demo Verification PIN "
            f"before calling verify_caller_identity."
        )
    else:
        ctx = "In-App session without pre-selected customer; ask for registered phone number first."

    case = get_or_create_case(
        session_id=session_id,
        channel="IN_APP",
        customer_id=customer_id,
        caller_from_number=cust_data["phone_number"] if cust_data else None,
        language_code=lang_key,
    )
    await ws.send_json({"type": "session_ready", "case": case, "customer": cust_data})

    async def send_browser_audio(pcm24: bytes) -> None:
        await ws.send_bytes(pcm24)

    async def send_browser_interrupt() -> None:
        await ws.send_json({"type": "interrupt"})

    bridge = KavachLiveBridge(
        session_id=session_id,
        channel="IN_APP",
        language_key=lang_key,
        customer_context=ctx,
        on_audio_out=send_browser_audio,
        on_interrupt=send_browser_interrupt,
        caller_from_number=cust_data["phone_number"] if cust_data else None,
        recipient_email=recipient_email,
        noisy_mode=noisy_mode,
    )
    live_task = asyncio.create_task(bridge.run())

    try:
        while True:
            msg = await ws.receive()
            if msg.get("bytes") is not None:
                await bridge.send_pcm16_audio(msg["bytes"])
            elif msg.get("text") is not None:
                ctrl = json.loads(msg["text"])
                ctype = ctrl.get("type")
                if ctype == "activity_start":
                    await bridge.send_activity_start()
                elif ctype == "activity_end":
                    await bridge.send_activity_end()
                elif ctype == "text":
                    await bridge.send_text(ctrl.get("text", ""))
                elif ctype == "hangup":
                    break
    except WebSocketDisconnect:
        logger.info("In-app WebSocket disconnected: %s", session_id)
    finally:
        await bridge.close()
        live_task.cancel()


# ---------------------------------------------------------------------------
# Live Monitor & 1930 Operator Desk WebSockets
# ---------------------------------------------------------------------------

@app.websocket("/ws/monitor/{session_id}")
async def monitor_ws(ws: WebSocket, session_id: str) -> None:
    await hub.register_monitor(session_id, ws)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        await hub.unregister_monitor(session_id, ws)


@app.websocket("/ws/operator")
async def operator_ws(ws: WebSocket) -> None:
    await hub.register_operator(ws)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        await hub.unregister_operator(ws)


# ---------------------------------------------------------------------------
# Serve Plain Vanilla JS Frontend
# ---------------------------------------------------------------------------

if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/")
async def serve_index():
    return FileResponse(str(FRONTEND_DIR / "index.html"))
