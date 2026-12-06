"""Vercel serverless entrypoint for the FastAPI ResolveAI app."""

import os

os.environ.setdefault("DB_PATH", "/tmp/resolveai_complaints.db")
os.environ.setdefault("INBOX_DIR", "/tmp/resolveai_inbox")
os.environ.setdefault("REPORTS_DIR", "/tmp/resolveai_reports")

from backend.app import app  # noqa: E402,F401
