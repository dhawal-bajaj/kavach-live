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

    # 2. Switch RAG Engine to Serverless mode (avoids Spanner allowlist restriction in us-central1)
    headers = get_headers()
    v1beta1_base = f"https://{LOCATION}-aiplatform.googleapis.com/v1beta1/projects/{PROJECT_ID}/locations/{LOCATION}"
    base_url = f"https://{LOCATION}-aiplatform.googleapis.com/v1/projects/{PROJECT_ID}/locations/{LOCATION}"
    with httpx.Client(timeout=30.0) as client:
        mode_resp = client.patch(
            f"{v1beta1_base}/ragEngineConfig",
            headers=headers,
            json={"ragManagedDbConfig": {"serverless": {}}},
        )
        if mode_resp.is_error:
            print("Failed to switch RAG Engine to Serverless mode:", mode_resp.status_code, mode_resp.text)
            mode_resp.raise_for_status()
        mode_body = mode_resp.json()
        if "name" in mode_body and not mode_body.get("done", True):
            op_mode = mode_body["name"]
            print("Switching RAG Engine to Serverless mode:", op_mode)
            for _ in range(30):
                op = client.get(f"https://{LOCATION}-aiplatform.googleapis.com/v1beta1/{op_mode}", headers=headers)
                op.raise_for_status()
                if op.json().get("done"):
                    break
                time.sleep(2)
        else:
            print("RAG Engine Serverless mode active.")

        # 3. Create Vertex AI RAG Corpus
        resp = client.post(
            f"{base_url}/ragCorpora",
            headers=headers,
            json={
                "displayName": "kavachlive-rbi-npci-1930-corpus",
                "description": "RBI Zero Liability, NPCI UDIR/URCS Chargeback, and I4C 1930 CFCFRMS SOPs",
            },
        )
        if resp.is_error:
            print("Create ragCorpus error:", resp.status_code, resp.text)
            resp.raise_for_status()
        op_name = resp.json()["name"]
        print("Creating corpus operation:", op_name)

        corpus_name = None
        for _ in range(45):
            op = client.get(f"https://{LOCATION}-aiplatform.googleapis.com/v1/{op_name}", headers=headers)
            op.raise_for_status()
            body = op.json()
            if body.get("done"):
                if "error" in body:
                    print("Corpus creation failed:", body["error"])
                    sys.exit(1)
                corpus_name = body["response"]["name"]
                break
            time.sleep(2)

        if not corpus_name:
            print("Timed out waiting for corpus creation; check Cloud Console Vertex AI RAG Engine.")
            sys.exit(1)

        print("Created corpus:", corpus_name)

        # 4. Import files into RAG Corpus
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
        if imp.is_error:
            print("Import ragFiles error:", imp.status_code, imp.text)
            imp.raise_for_status()
        print("Import started:", imp.json().get("name"))
        print("\nAdd this to your .env file:")
        print(f"VERTEX_RAG_CORPUS={corpus_name}")


if __name__ == "__main__":
    main()
