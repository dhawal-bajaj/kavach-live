"""One-shot helper script to create a Vertex AI RAG Engine Corpus and import rag_docs/*.md.

Uses Google Cloud Storage + Vertex AI RAG Engine REST API with your active gcloud ADC credentials.
Run after enabling aiplatform.googleapis.com and storage.googleapis.com in project your-gcp-project-id.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import google.auth
import google.auth.transport.requests
import httpx
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

PROJECT_ID = os.getenv("GOOGLE_CLOUD_PROJECT", "your-gcp-project-id")
LOCATION = os.getenv("GOOGLE_CLOUD_LOCATION", "us-central1")
BUCKET_NAME = f"{PROJECT_ID}-kavachlive-rag"
RAG_DOCS_DIR = BASE_DIR / "rag_docs"


def run(cmd: list[str]) -> str:
    print("+", " ".join(cmd))
    res = subprocess.run(cmd, check=True, text=True, capture_output=True)
    return res.stdout.strip()


def get_headers() -> dict[str, str]:
    creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    creds.refresh(google.auth.transport.requests.Request())
    return {"Authorization": f"Bearer {creds.token}", "Content-Type": "application/json"}


def main() -> None:
    # 1. Create GCS bucket if missing and upload policy docs
    try:
        run(["gcloud", "storage", "buckets", "describe", f"gs://{BUCKET_NAME}", f"--project={PROJECT_ID}"])
    except subprocess.CalledProcessError:
        run(["gcloud", "storage", "buckets", "create", f"gs://{BUCKET_NAME}", f"--project={PROJECT_ID}", f"--location={LOCATION}"])

    gcs_uris: list[str] = []
    for doc in sorted(RAG_DOCS_DIR.glob("*.md")):
        dest = f"gs://{BUCKET_NAME}/policies/{doc.name}"
        run(["gcloud", "storage", "cp", str(doc), dest, f"--project={PROJECT_ID}"])
        gcs_uris.append(dest)

    # 2. Create Vertex AI RAG Corpus
    headers = get_headers()
    base_url = f"https://{LOCATION}-aiplatform.googleapis.com/v1/projects/{PROJECT_ID}/locations/{LOCATION}"
    with httpx.Client(timeout=30.0) as client:
        resp = client.post(
            f"{base_url}/ragCorpora",
            headers=headers,
            json={
                "displayName": "kavachlive-rbi-npci-1930-corpus",
                "description": "RBI Zero Liability, NPCI UDIR/URCS Chargeback, and I4C 1930 CFCFRMS SOPs",
            },
        )
        resp.raise_for_status()
        op_name = resp.json()["name"]
        print("Creating corpus operation:", op_name)

        corpus_name = None
        for _ in range(30):
            op = client.get(f"https://{LOCATION}-aiplatform.googleapis.com/v1/{op_name}", headers=headers)
            op.raise_for_status()
            body = op.json()
            if body.get("done"):
                corpus_name = body["response"]["name"]
                break
            time.sleep(2)

        if not corpus_name:
            print("Timed out waiting for corpus creation; check Cloud Console Vertex AI RAG Engine.")
            sys.exit(1)

        print("Created corpus:", corpus_name)

        # 3. Import files into RAG Corpus
        imp = client.post(
            f"https://{LOCATION}-aiplatform.googleapis.com/v1/{corpus_name}/ragFiles:import",
            headers=headers,
            json={
                "importRagFilesConfig": {
                    "gcsSource": {"uris": gcs_uris},
                    "ragFileTransformationConfig": {
                        "ragFileChunkingConfig": {
                            "fixedLengthChunking": {"chunkSize": 512, "chunkOverlap": 100}
                        }
                    },
                }
            },
        )
        imp.raise_for_status()
        print("Import started:", imp.json().get("name"))
        print("\nAdd this to your .env file:")
        print(f"VERTEX_RAG_CORPUS={corpus_name}")


if __name__ == "__main__":
    main()
