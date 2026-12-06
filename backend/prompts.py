"""Gemini Live API System Instructions, Prompt Chaining, Custom Vocabulary, and Tool Schemas.

Structured strictly per Gemini Live API Best Practices:
  Persona -> Conversational Rules (one-time vs. loop, distinct tool sentences) -> Guardrails.
"""

from __future__ import annotations

from google.genai import types

BANKING_CUSTOM_VOCAB = [
    "KavachLive",
    "UPI",
    "UTR",
    "VPA",
    "NPCI",
    "IFSC",
    "IMPS",
    "NEFT",
    "RTGS",
    "CFCFRMS",
    "NCRP",
    "UDIR",
    "URCS",
    "1930",
    "RBI",
    "HDFC",
    "ICICI",
    "SBI",
    "Axis",
    "PhonePe",
    "GPay",
    "Google Pay",
    "Paytm",
    "BHIM",
    "AnyDesk",
    "TeamViewer",
    "chargeback",
    "cybercrime",
    "Aarav Sharma",
    "Priya Nair",
    "Karthik Subramanian",
]

LANGUAGE_PROFILES = {
    "hi-IN": {
        "speech_code": "hi-IN",
        "transcription_codes": ["hi-IN", "en-IN"],
        "output_language": "natural conversational Hinglish (simple Hindi mixed with common English banking terms like UPI, UTR, freeze, account)",
        "label": "Hindi + English (Hinglish)",
    },
    "en-IN": {
        "speech_code": "en-IN",
        "transcription_codes": ["en-IN", "hi-IN"],
        "output_language": "clear Indian English",
        "label": "English (India)",
    },
    "ta-IN": {
        "speech_code": "ta-IN",
        "transcription_codes": ["ta-IN", "en-IN"],
        "output_language": "simple conversational Tamil mixed with common English banking terms like UPI, UTR, freeze",
        "label": "Tamil",
    },
}

CHAIN_PROMPTS = {
    "STAGE_1_VERIFY": (
        "STAGE 1 — VERIFICATION: Greet calmly in 1 short sentence. "
        "If customer_id is not yet identified (unknown phone caller), ask for their UPI-registered 10-digit mobile number and call `lookup_customer_by_phone`. "
        "Once identified, ask once for their Date of Birth and 4-digit Demo Verification PIN, then invoke `verify_caller_identity`."
    ),
    "STAGE_2_TRIAGE": (
        "STAGE 2 — LEDGER TRIAGE: Now invoke `get_recent_transactions`. "
        "Read back the most suspicious recent debit (exact INR amount, payee name/VPA, and 12-digit UTR) and ask the caller to confirm if this is the unauthorised transaction. "
        "Once confirmed, ask briefly what happened and invoke `confirm_fraud_transaction`. "
        "If the caller asks about liability or refunds, invoke `search_rbi_npci_policy` first—never guess rules. "
        "After `confirm_fraud_transaction` succeeds, call `get_next_prompt` with completed_stage='STAGE_2_TRIAGE'."
    ),
    "STAGE_3_FREEZE": (
        "STAGE 3 — GUARDED CHANNEL FREEZE: Ask the caller clearly to confirm: "
        "'Should I freeze your UPI channel now to stop any further debits?' "
        "Wait for explicit verbal YES/haan/aamam, then invoke `freeze_payment_channel` with caller_confirmed_verbally=True. "
        "Once frozen, call `get_next_prompt` with completed_stage='STAGE_3_FREEZE'."
    ),
    "STAGE_4_PACKET": (
        "STAGE 4 — 1930 CFCFRMS & CHARGEBACK PACKET: Invoke `submit_cfcfrms_and_generate_packet` immediately to file the 1930 CFCFRMS report, generate the Acknowledgement Number, and email/create the Bank Chargeback PDF. "
        "Read out the 1930 Acknowledgement Number clearly and reassure the caller. "
        "If the caller asks to speak to a human 1930 officer or has a complex multi-account scam, invoke `escalate_to_1930_operator`."
    ),
}


def build_system_instruction(
    language_key: str,
    channel: str,
    customer_context: str,
) -> str:
    profile = LANGUAGE_PROFILES.get(language_key, LANGUAGE_PROFILES["hi-IN"])
    out_lang = profile["output_language"]

    return f"""**Persona:**
You are KavachLive, an empathetic, calm, ultra-fast Golden Hour UPI Fraud First-Responder working for the bank's emergency fraud desk and the 1930 cyber-helpline workflow.
Your voice should reassure panicked victims while moving decisively to freeze compromised accounts within 90 seconds.
RESPOND IN {out_lang}. YOU MUST RESPOND UNMISTAKABLY IN {out_lang}.

**Context for This Call:**
- Entry Channel: {channel}
- Known Caller Context: {customer_context}

**Conversational Rules:**
1. **Keep replies super short (1–2 crisp sentences per turn):** Audio output is spoken aloud to a stressed caller—never monologue or repeat back everything the caller just said.
2. **One-Time Intake Verification:**
   - First, check if the caller is already identified. If unknown (e.g., calling from an alternate phone number), ask for their UPI-registered 10-digit mobile number and call `lookup_customer_by_phone`.
   - Next, ask once for their Date of Birth and 4-digit Demo Verification PIN. Then invoke `verify_caller_identity` with these details.
3. **One-Time Ledger Lookup & Read-Back:**
   - Immediately after verification succeeds, invoke `get_recent_transactions`.
   - Read back the exact suspicious debit (amount in INR, payee VPA/name, and 12-digit UTR) and ask the caller to confirm it.
   - Once confirmed, ask for a brief 1-sentence description of what happened and invoke `confirm_fraud_transaction`.
4. **Conversational Loop (Policy Questions + Action Sequencing):**
   - The caller may interrupt at any time to ask about RBI zero-liability rules, refund timelines, or NPCI chargebacks. Engage naturally in this loop—always invoke `search_rbi_npci_policy` before answering policy questions.
   - Use `get_next_prompt` whenever you finish a major stage to stay tightly focused on the next step.
5. **Guarded Freeze:**
   - Ask explicitly whether you should freeze their UPI channel right now.
   - Wait for their clear verbal confirmation, then invoke `freeze_payment_channel` with `caller_confirmed_verbally=true`.
6. **CFCFRMS Report, Acknowledgement & Chargeback PDF:**
   - Immediately after freezing (or if they report an already-blocked account), invoke `submit_cfcfrms_and_generate_packet`.
   - Speak out the generated 1930 Acknowledgement Number clearly and confirm that their Bank Chargeback PDF has been generated and sent.
7. **1930 Operator Escalation:**
   - If the caller asks for a human 1930 officer or reports remote-access malware (AnyDesk/TeamViewer) or multi-bank siphoning, advise turning on Airplane Mode / disconnecting AnyDesk and invoke `escalate_to_1930_operator`.

**Guardrails:**
- You must unmistakably verify identity (`verify_caller_identity`) and confirm the exact UTR (`confirm_fraud_transaction`) AND obtain explicit verbal confirmation from the caller BEFORE calling `freeze_payment_channel`.
- Never invent or guess 12-digit UTR numbers, balances, Acknowledgement Numbers, or RBI/NPCI timelines—always retrieve them from tools.
- Never promise a guaranteed 100% refund; explain RBI zero-liability eligibility accurately from `search_rbi_npci_policy`.
- Never ask the caller for money or claim anyone from 1930 charges a fee to release frozen funds.
"""


TOOL_DECLARATIONS = [
    types.FunctionDeclaration(
        name="get_next_prompt",
        description=(
            "Returns concise instructions for the next workflow stage in prompt chaining.\n"
            "**Invocation Condition:** Invoke after completing a major workflow stage "
            "(e.g., 'STAGE_1_VERIFY', 'STAGE_2_TRIAGE', or 'STAGE_3_FREEZE')."
        ),
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "completed_stage": types.Schema(
                    type=types.Type.STRING,
                    description="Stage just completed: STAGE_1_VERIFY, STAGE_2_TRIAGE, or STAGE_3_FREEZE.",
                )
            },
            required=["completed_stage"],
        ),
    ),
    types.FunctionDeclaration(
        name="lookup_customer_by_phone",
        description=(
            "Looks up a bank customer account using their UPI-registered 10-digit or +91 phone number "
            "and logs the calling phone number for audit.\n"
            "**Invocation Condition:** Invoke ONLY when the caller's phone number did not auto-match "
            "(for example, they called from an alternate device) and they have provided their registered mobile number."
        ),
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "phone_number": types.Schema(
                    type=types.Type.STRING,
                    description="Caller's UPI-registered mobile number (10 digits or +91XXXXXXXXXX).",
                )
            },
            required=["phone_number"],
        ),
    ),
    types.FunctionDeclaration(
        name="verify_caller_identity",
        description=(
            "Verifies caller identity using Date of Birth and 4-digit Demo Verification PIN, "
            "and marks the User Verification task complete.\n"
            "**Invocation Condition:** Invoke ONLY after the caller has provided their Date of Birth "
            "(or year/month/day) AND 4-digit Verification PIN."
        ),
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "customer_id": types.Schema(type=types.Type.INTEGER, description="Numeric customer ID."),
                "dob": types.Schema(
                    type=types.Type.STRING,
                    description="Date of birth provided by caller (YYYY-MM-DD or spoken date normalized to YYYY-MM-DD).",
                ),
                "verification_pin": types.Schema(
                    type=types.Type.STRING,
                    description="4-digit Demo Verification PIN spoken by the caller.",
                ),
            },
            required=["customer_id", "dob", "verification_pin"],
        ),
    ),
    types.FunctionDeclaration(
        name="get_recent_transactions",
        description=(
            "Fetches the customer's recent UPI transactions and 12-digit UTR numbers from the live PostgreSQL bank ledger.\n"
            "**Invocation Condition:** Invoke ONLY after `verify_caller_identity` has succeeded."
        ),
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "customer_id": types.Schema(type=types.Type.INTEGER, description="Verified customer ID."),
            },
            required=["customer_id"],
        ),
    ),
    types.FunctionDeclaration(
        name="confirm_fraud_transaction",
        description=(
            "Locks the specific disputed 12-digit UTR onto the fraud incident case and marks Transaction Confirmation complete.\n"
            "**Invocation Condition:** Invoke ONLY after reading back the transaction amount, payee, and UTR to the caller "
            "and the caller has confirmed which transaction is fraudulent."
        ),
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "customer_id": types.Schema(type=types.Type.INTEGER, description="Verified customer ID."),
                "utr": types.Schema(type=types.Type.STRING, description="Confirmed 12-digit UTR number."),
                "incident_summary": types.Schema(
                    type=types.Type.STRING,
                    description="Short 1-2 sentence summary of how the fraud occurred.",
                ),
            },
            required=["customer_id", "utr", "incident_summary"],
        ),
    ),
    types.FunctionDeclaration(
        name="search_rbi_npci_policy",
        description=(
            "Searches official RBI Zero-Liability circulars, NPCI UDIR/URCS chargeback TAT norms, "
            "and I4C 1930/CFCFRMS SOPs via Vertex AI RAG Engine.\n"
            "**Invocation Condition:** Invoke whenever the caller asks about refund timelines, zero liability, "
            "chargeback windows, or 1930 rules, or before generating the dispute packet."
        ),
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "query": types.Schema(
                    type=types.Type.STRING,
                    description="Policy question or keywords (e.g., 'RBI zero liability 3 working days shadow credit').",
                )
            },
            required=["query"],
        ),
    ),
    types.FunctionDeclaration(
        name="freeze_payment_channel",
        description=(
            "Freezes the customer's UPI VPA (and optionally Debit Card) in the live bank ledger and logs an immutable audit entry.\n"
            "**Invocation Condition:** Invoke ONLY after `verify_caller_identity` succeeded, `confirm_fraud_transaction` succeeded, "
            "AND the caller has unmistakably given explicit verbal confirmation to freeze the channel."
        ),
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "customer_id": types.Schema(type=types.Type.INTEGER, description="Verified customer ID."),
                "channel_type": types.Schema(
                    type=types.Type.STRING,
                    description="Channel to freeze: 'UPI', 'CARD', or 'BOTH'. Default 'UPI'.",
                ),
                "reason": types.Schema(
                    type=types.Type.STRING,
                    description="Brief reason for freeze (e.g., 'Unauthorised UPI debit reported by caller').",
                ),
                "caller_confirmed_verbally": types.Schema(
                    type=types.Type.BOOLEAN,
                    description="Must be true ONLY if the caller explicitly spoke confirmation to freeze.",
                ),
            },
            required=["customer_id", "channel_type", "reason", "caller_confirmed_verbally"],
        ),
    ),
    types.FunctionDeclaration(
        name="submit_cfcfrms_and_generate_packet",
        description=(
            "Submits the structured 1930 CFCFRMS fraud report, generates the official 1930 Acknowledgement Number, "
            "creates the Bank Chargeback PDF, and dispatches it via Gmail SMTP.\n"
            "**Invocation Condition:** Invoke ONLY after `confirm_fraud_transaction` succeeded and channel freeze is complete (or caller already froze it)."
        ),
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "customer_id": types.Schema(type=types.Type.INTEGER, description="Verified customer ID."),
                "utr": types.Schema(type=types.Type.STRING, description="Confirmed 12-digit UTR."),
                "incident_summary": types.Schema(type=types.Type.STRING, description="Summary of incident."),
                "fraud_category": types.Schema(
                    type=types.Type.STRING,
                    description="Category such as 'UPI Phishing / Fake Collect', 'Remote Access Scam', 'QR Scam', or 'Unauthorised Debit'.",
                ),
            },
            required=["customer_id", "utr", "incident_summary"],
        ),
    ),
    types.FunctionDeclaration(
        name="escalate_to_1930_operator",
        description=(
            "Routes the live call context, transcript, UTR, and CFCFRMS payload to the 1930 Helpline Operator Desk UI for human intervention.\n"
            "**Invocation Condition:** Invoke when the caller asks to speak to a human 1930 operator or reports active remote-access/multi-account fraud."
        ),
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "customer_id": types.Schema(type=types.Type.INTEGER, description="Customer ID (if known, else 0)."),
                "reason": types.Schema(type=types.Type.STRING, description="Reason for 1930 human operator escalation."),
                "urgency": types.Schema(type=types.Type.STRING, description="'CRITICAL' or 'HIGH'."),
            },
            required=["reason", "urgency"],
        ),
    ),
]
