"""FastAPI REST API and HMAC-verified Webhook receiver for Job Radar AI."""

from __future__ import annotations

import hashlib
import hmac
import os
import time
import uuid
from typing import Callable

from fastapi import FastAPI, Header, HTTPException, Request

from job_radar.analyzer import analyze_ranked_jobs
from job_radar.logging_utils import get_logger, log_event
from job_radar.ranking import deduplicate_jobs, rank_jobs_hybrid
from job_radar.schemas import JobListing, SearchRequest, SearchResponse, SourceTelemetry, WebhookAlertPayload
from job_radar.sources import fetch_public_jobs
from job_radar.storage import JobRadarStorage

logger = get_logger("job_radar.api")


def verify_hmac_signature(raw_body: bytes, signature_header: str | None, secret: str) -> bool:
    """Validate GitHub/Stripe-style sha256=<hex> HMAC signature in constant time."""
    if not signature_header or not secret:
        return False
    provided = signature_header.removeprefix("sha256=").strip()
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(provided, expected)


def create_app(
    *,
    db_path: str | None = None,
    webhook_secret: str | None = None,
    job_fetcher: Callable[..., tuple[list[JobListing], list[SourceTelemetry]]] | None = None,
) -> FastAPI:
    """Application factory enabling clean dependency injection for pytest."""
    resolved_db = db_path or os.getenv("JOB_RADAR_DB_PATH", "./data/job_radar.db")
    storage = JobRadarStorage(resolved_db)
    fetcher = job_fetcher or fetch_public_jobs

    app = FastAPI(
        title="Job Radar AI API",
        version="1.0.0",
        description="Busca multi-fonte de vagas na web com BM25+RRF, Gemini AI e Webhooks HMAC.",
    )

    def _execute_search(req: SearchRequest, correlation_id: str) -> SearchResponse:
        started = time.perf_counter()
        raw_jobs, telemetry = fetcher(req.keywords, correlation_id=correlation_id)
        unique_jobs = deduplicate_jobs(raw_jobs)
        ranked = rank_jobs_hybrid(unique_jobs, req.keywords, req.profile, limit=req.limit)

        analysis_mode = "ranking-only"
        if req.use_ai and ranked:
            ranked, analysis_mode = analyze_ranked_jobs(
                ranked,
                req.profile,
                top_n=req.ai_top_n,
                correlation_id=correlation_id,
            )

        response = SearchResponse(
            run_id=f"run_{uuid.uuid4().hex[:12]}",
            correlation_id=correlation_id,
            keywords=req.keywords,
            total_fetched=len(raw_jobs),
            total_deduplicated=len(unique_jobs),
            analysis_mode=analysis_mode,  # type: ignore[arg-type]
            sources=telemetry,
            results=ranked,
        )
        storage.save_search_run(response)
        log_event(
            logger,
            "search_completed",
            correlation_id=correlation_id,
            run_id=response.run_id,
            keywords=req.keywords,
            total_fetched=response.total_fetched,
            returned=len(response.results),
            analysis_mode=analysis_mode,
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
        return response

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "service": "job-radar-ai", "version": "1.0.0"}

    @app.post("/api/search", response_model=SearchResponse)
    def search_jobs(payload: SearchRequest, x_correlation_id: str | None = Header(default=None)) -> SearchResponse:
        cid = x_correlation_id or uuid.uuid4().hex[:10]
        return _execute_search(payload, cid)

    @app.get("/api/history")
    def get_history(limit: int = 10) -> dict[str, object]:
        return {"runs": storage.list_recent_runs(limit=max(1, min(limit, 50)))}

    @app.post("/webhooks/job-alert")
    async def job_alert_webhook(
        request: Request,
        x_signature_256: str | None = Header(default=None),
        x_idempotency_key: str | None = Header(default=None),
    ) -> dict[str, object]:
        secret = webhook_secret if webhook_secret is not None else os.getenv("WEBHOOK_SECRET", "")
        raw_body = await request.body()

        if not verify_hmac_signature(raw_body, x_signature_256, secret):
            log_event(logger, "webhook_rejected_signature", level=30)
            raise HTTPException(status_code=401, detail="Assinatura HMAC-SHA256 inválida ou ausente.")

        idem_key = (x_idempotency_key or hashlib.sha256(raw_body).hexdigest()[:24]).strip()
        existing = storage.get_webhook_delivery(idem_key)
        if existing:
            log_event(logger, "webhook_duplicate_ignored", idempotency_key=idem_key, run_id=existing["run_id"])
            return {"status": "duplicate", "idempotency_key": idem_key, "run_id": existing["run_id"]}

        payload = WebhookAlertPayload.model_validate_json(raw_body)
        search_req = SearchRequest(
            keywords=payload.keywords,
            profile=payload.profile,
            limit=payload.limit,
            use_ai=payload.use_ai,
        )
        result = _execute_search(search_req, correlation_id=f"wh_{idem_key[:8]}")
        storage.record_webhook_delivery(idem_key, payload.event_type, result.run_id)
        return {
            "status": "processed",
            "idempotency_key": idem_key,
            "run_id": result.run_id,
            "analysis_mode": result.analysis_mode,
            "matched_jobs": len(result.results),
        }

    return app


app = create_app()
