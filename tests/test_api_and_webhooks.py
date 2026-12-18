"""FastAPI REST API and HMAC-SHA256 webhook contract tests."""

from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path

from fastapi.testclient import TestClient

from job_radar.api import create_app
from job_radar.schemas import JobListing, SourceTelemetry


def _fake_fetcher(keywords: str, correlation_id: str = "test"):
    return (
        [
            JobListing(
                id="remotive:77",
                source="remotive",
                title="AI Engineer Intern — Python & MCP",
                company="OpenLab",
                location="Remote",
                remote=True,
                url="https://example.com/jobs/77",
                tags=["python", "mcp", "sql"],
                description="Python, FastAPI, MCP connectors, pytest evals, and Docker.",
            )
        ],
        [SourceTelemetry(source="remotive", status="ok", fetched_count=1, latency_ms=15)],
    )


def _sign(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def test_search_and_history_endpoints(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    app = create_app(db_path=str(tmp_path / "api.db"), webhook_secret="top-secret", job_fetcher=_fake_fetcher)
    client = TestClient(app)

    h = client.get("/health")
    assert h.status_code == 200
    assert h.json()["status"] == "ok"

    res = client.post(
        "/api/search",
        json={
            "keywords": "AI Engineer Python",
            "profile": {"target_role": "AI Intern", "skills": ["python", "mcp", "sql"]},
            "limit": 5,
            "use_ai": True,
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["analysis_mode"] == "deterministic-fallback"
    assert len(body["results"]) == 1
    assert body["results"][0]["analysis"]["fit_score"] >= 50

    hist = client.get("/api/history")
    assert hist.status_code == 200
    assert len(hist.json()["runs"]) == 1


def test_webhook_hmac_validation_and_idempotency(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    secret = "whsec_test_12345"
    app = create_app(db_path=str(tmp_path / "wh.db"), webhook_secret=secret, job_fetcher=_fake_fetcher)
    client = TestClient(app)

    payload_bytes = json.dumps(
        {
            "event_type": "job_alert.trigger",
            "keywords": "python mcp",
            "profile": {"skills": ["python", "mcp"]},
            "limit": 3,
            "use_ai": True,
        }
    ).encode("utf-8")

    # 1. Invalid signature must return 401
    bad = client.post(
        "/webhooks/job-alert",
        content=payload_bytes,
        headers={"Content-Type": "application/json", "X-Signature-256": "sha256=invalid"},
    )
    assert bad.status_code == 401

    # 2. Valid signature processes once
    sig = _sign(payload_bytes, secret)
    headers = {
        "Content-Type": "application/json",
        "X-Signature-256": sig,
        "X-Idempotency-Key": "evt-001",
    }
    ok = client.post("/webhooks/job-alert", content=payload_bytes, headers=headers)
    assert ok.status_code == 200
    assert ok.json()["status"] == "processed"
    first_run_id = ok.json()["run_id"]

    # 3. Replay with same idempotency key returns duplicate without re-running
    dup = client.post("/webhooks/job-alert", content=payload_bytes, headers=headers)
    assert dup.status_code == 200
    assert dup.json()["status"] == "duplicate"
    assert dup.json()["run_id"] == first_run_id
