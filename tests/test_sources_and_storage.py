"""Resilience tests for public job sources (timeouts/errors) and SQLite persistence."""

from __future__ import annotations

from pathlib import Path

import httpx

from job_radar.schemas import CandidateProfile, JobListing, RankedJob, SearchResponse, SourceTelemetry
from job_radar.sources import fetch_public_jobs
from job_radar.storage import JobRadarStorage


def test_fetch_public_jobs_isolates_timeouts_and_http_errors() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if "remotive" in host:
            return httpx.Response(
                200,
                json={
                    "jobs": [
                        {
                            "id": 101,
                            "title": "Python AI Intern",
                            "company_name": "AlphaAI",
                            "candidate_required_location": "Worldwide",
                            "url": "https://remotive.com/jobs/101",
                            "tags": ["python", "ai"],
                            "description": "<p>Build <b>Python</b> agents and SQL pipelines.</p>",
                        }
                    ]
                },
            )
        if "jobicy" in host:
            raise httpx.ReadTimeout("simulated timeout")
        return httpx.Response(503, text="service unavailable")

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as client:
        jobs, telemetry = fetch_public_jobs("python ai", client=client, correlation_id="test-cid")

    assert len(jobs) == 1
    assert jobs[0].source == "remotive"
    assert "<b>" not in jobs[0].description
    by_source = {t.source: t.status for t in telemetry}
    assert by_source == {"remotive": "ok", "jobicy": "timeout", "arbeitnow": "error"}


def test_sqlite_storage_persists_runs_and_idempotency(tmp_path: Path) -> None:
    db = JobRadarStorage(tmp_path / "radar.db")
    job = JobListing(
        id="remotive:101",
        source="remotive",
        title="Python AI Intern",
        company="AlphaAI",
        url="https://remotive.com/jobs/101",
    )
    resp = SearchResponse(
        run_id="run_test01",
        correlation_id="cid_01",
        keywords="python ai",
        total_fetched=1,
        total_deduplicated=1,
        analysis_mode="deterministic-fallback",
        sources=[SourceTelemetry(source="remotive", status="ok", fetched_count=1, latency_ms=12)],
        results=[RankedJob(job=job, bm25_score=3.2, skill_score=0.8, rrf_score=0.03)],
    )
    db.save_search_run(resp)
    db.record_webhook_delivery("idem-key-1", "job_alert.trigger", resp.run_id)

    runs = db.list_recent_runs(limit=5)
    assert len(runs) == 1
    assert runs[0]["run_id"] == "run_test01"

    delivery = db.get_webhook_delivery("idem-key-1")
    assert delivery is not None
    assert delivery["run_id"] == "run_test01"
