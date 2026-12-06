# KavachLive — Golden Hour UPI Fraud & Dispute Voice First-Responder

**Team Voice Kavach** (Dhawal Bajaj & Kanchan Nayal) — *Track 3: Customer & Frontline Voice Agents*

KavachLive is a dual-channel **Gemini Live API** voice agent built with **Plain Vanilla JavaScript** (`AudioWorklet` 16kHz PCM streaming) and **Python FastAPI + `google-genai`**, backed by **PostgreSQL**, **Vertex AI RAG Engine**, **Twilio Media Streams**, and **Gmail SMTP PDF dispatch**.

---

## 1. Quick Local Startup (One Command)

```bash
cd "/Users/dhawal.bajaj/To be transferred/Antigravity/Projects/Gen AI SDK/kavach-live"
cp .env.example .env
# Ensure gcloud ADC is active for project your-gcp-project-id:
gcloud auth application-default login

.venv/bin/uvicorn backend.main:app --host 0.0.0.0 --port 8080 --reload
```

Open **http://localhost:8080** in Chrome/Edge (use headphones when testing live audio to prevent speaker-to-mic feedback loops).

> **Note:** Until you configure `DATABASE_URL` and `VERTEX_RAG_CORPUS`, the app starts cleanly with local SQLite fallback and the curated RBI/NPCI local policy corpus (`rag_docs/*.md`) so you can test immediately.

---

## 2. PostgreSQL Setup (Local or Google Cloud SQL)

### Option A: Local PostgreSQL (Homebrew on macOS)
```bash
brew install postgresql@16
brew services start postgresql@16
createdb kavachlive
```
Set in `.env`:
```env
DATABASE_URL=postgresql+psycopg://localhost:5432/kavachlive
```

### Option B: Google Cloud SQL for PostgreSQL (Recommended for Cloud Run)
```bash
gcloud services enable sqladmin.googleapis.com --project=your-gcp-project-id

gcloud sql instances create kavachlive-pg \
  --database-version=POSTGRES_16 \
  --edition=enterprise \
  --tier=db-f1-micro \
  --region=us-central1 \
  --project=your-gcp-project-id

gcloud sql databases create kavachlive --instance=kavachlive-pg --project=your-gcp-project-id
gcloud sql users set-password postgres --instance=kavachlive-pg --password="YOUR_STRONG_PASSWORD" --project=your-gcp-project-id
```
On Cloud Run, attach `--add-cloudsql-instances=your-gcp-project-id:us-central1:kavachlive-pg` and set:
```env
DATABASE_URL=postgresql+psycopg://postgres:YOUR_STRONG_PASSWORD@/kavachlive?host=/cloudsql/your-gcp-project-id:us-central1:kavachlive-pg
```

---

## 3. Complete Vertex AI RAG Engine Setup (RBI & NPCI Grounding)

> **Is it a hurdle before setup?** No — `backend/rag_service.py` automatically falls back to `rag_docs/*.md` if `VERTEX_RAG_CORPUS` is blank. Once you run the steps below, KavachLive automatically switches to **Vertex AI RAG Engine**.

1. **Enable Vertex AI & Cloud Storage APIs:**
   ```bash
   gcloud services enable aiplatform.googleapis.com storage.googleapis.com --project=your-gcp-project-id
   ```
2. **Run the automated corpus setup script:**
   ```bash
   .venv/bin/python scripts/setup_vertex_rag.py
   ```
   This creates `gs://your-gcp-project-id-kavachlive-rag`, uploads `rag_docs/*.md`, creates the Vertex AI RAG corpus, imports the chunked policy documents, and prints:
   ```env
   VERTEX_RAG_CORPUS=projects/your-gcp-project-id/locations/us-central1/ragCorpora/<CORPUS_ID>
   ```
3. **Copy that `VERTEX_RAG_CORPUS=...` line into `.env`** (and into Cloud Run env vars).
4. **Verify:** Restart the server and click **Emergency Responder** — the top strip will show `RAG Grounding: Vertex AI RAG Engine`.

---

## 4. Deploying to Google Cloud Run (Recommended Before Setting Up Twilio)

```bash
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com aiplatform.googleapis.com --project=your-gcp-project-id

gcloud run deploy kavachlive \
  --source . \
  --project=your-gcp-project-id \
  --region=us-central1 \
  --allow-unauthenticated \
  --timeout=3600 \
  --session-affinity \
  --set-env-vars="GOOGLE_CLOUD_PROJECT=your-gcp-project-id,GOOGLE_CLOUD_LOCATION=us-central1,USE_VERTEXAI=true,GEMINI_LIVE_MODEL=gemini-3.8-live"
```

*Note `--timeout=3600` keeps long WebSocket voice sessions alive on Cloud Run.*
Ensure the Cloud Run service account has **`roles/aiplatform.user`** (for Gemini Live API & Vertex AI RAG Engine):
```bash
PROJECT_NUM=$(gcloud projects describe your-gcp-project-id --format='value(projectNumber)')
gcloud projects add-iam-policy-binding your-gcp-project-id \
  --member="serviceAccount:${PROJECT_NUM}-compute@developer.gserviceaccount.com" \
  --role="roles/aiplatform.user"
```

---

## 5. Complete Twilio Setup (Entry Channel 2 — Live Phone Call)

1. Log into **Twilio Console** (`https://console.twilio.com/`).
2. Under **Phone Numbers → Manage → Buy a number**, claim your **Trial Phone Number** (e.g. `+1...`).
3. *(Trial Account Rule)* Under **Phone Numbers → Manage → Verified Caller IDs**, verify the mobile phone number(s) you will dial from during the demo!
4. Go to **Phone Numbers → Manage → Active Numbers → [Your Twilio Number] → Configure**:
   - Under **Voice Configuration → A call comes in**:
     - Select **Webhook**
     - URL: `https://<YOUR-CLOUD-RUN-URL>/twilio/voice`
     - HTTP Method: **`POST`**
   - Click **Save configuration**.
5. Set your Twilio number in Cloud Run / `.env`:
   ```env
   TWILIO_PHONE_NUMBER=+1XXXXXXXXXX
   ```
6. **How to Demo Channel 2:**
   - Open the KavachLive web UI (it displays your Twilio number on the initial screen).
   - Click **Watch Live Phone Call Monitor** (or stay on the initial screen—it auto-opens when a call arrives!).
   - Dial your Twilio number from your phone. Look up demo customers:
     - **If calling from an unregistered phone:** Say *"My registered mobile is 9876543210"* (Aarav Sharma), verify DOB `1994-08-15` & Demo PIN `4821`. KavachLive automatically logs your calling number in the Security Audit Log!

---

## 6. Gmail SMTP Setup (Real Chargeback PDF Email Delivery)

1. On your Gmail account, enable **2-Step Verification**.
2. Go to **Google Account → Security → App Passwords** and generate a 16-character App Password.
3. Set in `.env` / Cloud Run env vars:
   ```env
   SMTP_HOST=smtp.gmail.com
   SMTP_PORT=587
   SMTP_USER=your.gmail@gmail.com
   SMTP_APP_PASSWORD=xxxx xxxx xxxx xxxx
   DEFAULT_DISPUTE_EMAIL=your.test.inbox@gmail.com
   ```

---

## 7. Gemini Live API Best Practices Implemented

* **System Instruction Hierarchy:** `Persona → Conversational Rules → Guardrails` with `unmistakably` directives and prompt chaining (`get_next_prompt`).
* **Precise Tool Schemas:** Explicit `**Invocation Condition:**` preconditions + backend Python guardrail enforcement before freezing.
* **Audio Pipeline:** Vanilla JS `AudioWorklet` resampling `44.1/48kHz → 16kHz PCM` in **20ms chunks**; instant queue flush on barge-in.
* **Noisy Mode (Manual VAD):** Toggleable `AutomaticActivityDetection(disabled=True)` with `ActivityStart` / `ActivityEnd` Push-to-Talk.
* **Resilience & Cost Governance:** `SessionResumptionConfig(transparent=True)` with 1-based replay buffer & `go_away` handling, `ContextWindowCompressionConfig`, `custom_vocabulary` ASR biasing, and live `usage_metadata` INR cost metering.
