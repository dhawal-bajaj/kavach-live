"""Centralized configuration for KavachLive."""

from pathlib import Path
import os
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

GOOGLE_CLOUD_PROJECT = os.getenv("GOOGLE_CLOUD_PROJECT", "your-gcp-project-id")
GOOGLE_CLOUD_LOCATION = os.getenv("GOOGLE_CLOUD_LOCATION", "us-central1")
USE_VERTEXAI = os.getenv("USE_VERTEXAI", "true").lower() in ("1", "true", "yes")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_LIVE_MODEL = os.getenv("GEMINI_LIVE_MODEL", "gemini-3.8-live")

VERTEX_RAG_CORPUS = os.getenv("VERTEX_RAG_CORPUS", "").strip()
RAG_DOCS_DIR = BASE_DIR / "rag_docs"

RAW_DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
if RAW_DATABASE_URL:
    if RAW_DATABASE_URL.startswith("postgres://"):
        DATABASE_URL = RAW_DATABASE_URL.replace("postgres://", "postgresql+psycopg://", 1)
    elif RAW_DATABASE_URL.startswith("postgresql://"):
        DATABASE_URL = RAW_DATABASE_URL.replace("postgresql://", "postgresql+psycopg://", 1)
    else:
        DATABASE_URL = RAW_DATABASE_URL
    DB_MODE = "PostgreSQL"
else:
    DATABASE_URL = f"sqlite:///{BASE_DIR / 'kavachlive_local.db'}"
    DB_MODE = "Local SQLite Fallback (set DATABASE_URL for PostgreSQL)"

TWILIO_PHONE_NUMBER = os.getenv("TWILIO_PHONE_NUMBER", "+1-XXX-XXX-XXXX")
TWILIO_ACCOUNT_SID = os.getenv("TWILIO_ACCOUNT_SID", "")
TWILIO_AUTH_TOKEN = os.getenv("TWILIO_AUTH_TOKEN", "")

SMTP_HOST = os.getenv("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "").strip()
SMTP_APP_PASSWORD = os.getenv("SMTP_APP_PASSWORD", "").strip()
DEFAULT_DISPUTE_EMAIL = os.getenv("DEFAULT_DISPUTE_EMAIL", "").strip()

PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "http://localhost:8080").rstrip("/")
PORT = int(os.getenv("PORT", "8080"))

PACKETS_DIR = BASE_DIR / "generated_packets"
PACKETS_DIR.mkdir(parents=True, exist_ok=True)
FRONTEND_DIR = BASE_DIR / "frontend"
