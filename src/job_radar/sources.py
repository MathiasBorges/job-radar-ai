"""Resilient collectors for open public job board JSON APIs (no scraping, no private data)."""

from __future__ import annotations

import html
import re
import time
from typing import Any

import httpx

from job_radar.logging_utils import get_logger, log_event
from job_radar.schemas import JobListing, SourceTelemetry

logger = get_logger("job_radar.sources")

USER_AGENT = "JobRadarAI/1.0 (+https://github.com/MathiasBorges/job-radar-ai)"
HTML_TAG_RE = re.compile(r"<[^>]+>")
WHITESPACE_RE = re.compile(r"\s+")


def strip_html(raw: str | None, max_chars: int = 2400) -> str:
    """Strip HTML tags and normalize whitespace safely."""
    if not raw:
        return ""
    unescaped = html.unescape(raw)
    cleaned = HTML_TAG_RE.sub(" ", unescaped)
    cleaned = WHITESPACE_RE.sub(" ", cleaned).strip()
    return cleaned[:max_chars]


def _normalize_remotive(payload: dict[str, Any]) -> list[JobListing]:
    jobs: list[JobListing] = []
    for item in payload.get("jobs", []):
        url = str(item.get("url") or "").strip()
        title = str(item.get("title") or "").strip()
        if not url or not title:
            continue
        jobs.append(
            JobListing(
                id=f"remotive:{item.get('id', url)}",
                source="remotive",
                title=title,
                company=str(item.get("company_name") or "Empresa não informada").strip(),
                location=str(item.get("candidate_required_location") or "Remoto").strip(),
                remote=True,
                url=url,
                published_at=str(item.get("publication_date") or ""),
                tags=item.get("tags") or ([item["category"]] if item.get("category") else []),
                salary=str(item.get("salary") or "").strip(),
                description=strip_html(item.get("description")),
            )
        )
    return jobs


def _normalize_jobicy(payload: dict[str, Any]) -> list[JobListing]:
    jobs: list[JobListing] = []
    for item in payload.get("jobs", []):
        url = str(item.get("url") or "").strip()
        title = str(item.get("jobTitle") or "").strip()
        if not url or not title:
            continue
        tags: list[str] = []
        for field in ("jobIndustry", "jobType"):
            val = item.get(field)
            if isinstance(val, list):
                tags.extend(str(v) for v in val if v)
            elif val:
                tags.append(str(val))
        if item.get("jobLevel"):
            tags.append(str(item["jobLevel"]))
        salary = ""
        if item.get("annualSalaryMin") or item.get("annualSalaryMax"):
            cur = item.get("salaryCurrency") or "USD"
            salary = f"{cur} {item.get('annualSalaryMin', '')}-{item.get('annualSalaryMax', '')}".strip("-")
        jobs.append(
            JobListing(
                id=f"jobicy:{item.get('id', url)}",
                source="jobicy",
                title=title,
                company=str(item.get("companyName") or "Empresa não informada").strip(),
                location=str(item.get("jobGeo") or "Remoto").strip(),
                remote=True,
                url=url,
                published_at=str(item.get("pubDate") or ""),
                tags=tags,
                salary=salary,
                description=strip_html(item.get("jobDescription") or item.get("jobExcerpt")),
            )
        )
    return jobs


def _normalize_arbeitnow(payload: dict[str, Any]) -> list[JobListing]:
    jobs: list[JobListing] = []
    for item in payload.get("data", []):
        url = str(item.get("url") or "").strip()
        title = str(item.get("title") or "").strip()
        if not url or not title:
            continue
        jobs.append(
            JobListing(
                id=f"arbeitnow:{item.get('slug', url)}",
                source="arbeitnow",
                title=title,
                company=str(item.get("company_name") or "Empresa não informada").strip(),
                location=str(item.get("location") or ("Remoto" if item.get("remote") else "Presencial/Híbrido")).strip(),
                remote=bool(item.get("remote", False)),
                url=url,
                published_at=str(item.get("created_at") or ""),
                tags=item.get("tags") or [],
                salary="",
                description=strip_html(item.get("description")),
            )
        )
    return jobs


def fetch_public_jobs(
    keywords: str,
    *,
    timeout_sec: float = 8.0,
    client: httpx.Client | None = None,
    correlation_id: str = "local",
) -> tuple[list[JobListing], list[SourceTelemetry]]:
    """Query public job JSON APIs with isolated error/timeout handling per source."""
    primary_tag = re.sub(r"[^a-zA-Z0-9+-]+", " ", keywords).strip().split()
    jobicy_tag = primary_tag[0].lower() if primary_tag else "python"

    endpoints = [
        (
            "remotive",
            "https://remotive.com/api/remote-jobs",
            {"search": keywords, "limit": 30},
            _normalize_remotive,
        ),
        (
            "jobicy",
            "https://jobicy.com/api/v2/remote-jobs",
            {"count": 25, "tag": jobicy_tag},
            _normalize_jobicy,
        ),
        (
            "arbeitnow",
            "https://www.arbeitnow.com/api/job-board-api",
            {},
            _normalize_arbeitnow,
        ),
    ]

    all_jobs: list[JobListing] = []
    telemetry: list[SourceTelemetry] = []
    owns_client = client is None
    http = client or httpx.Client(timeout=timeout_sec, headers={"User-Agent": USER_AGENT}, follow_redirects=True)

    try:
        for source_name, url, params, normalizer in endpoints:
            started = time.perf_counter()
            try:
                resp = http.get(url, params=params)
                resp.raise_for_status()
                parsed = normalizer(resp.json())
                elapsed_ms = int((time.perf_counter() - started) * 1000)
                all_jobs.extend(parsed)
                telemetry.append(
                    SourceTelemetry(
                        source=source_name,
                        status="ok",
                        fetched_count=len(parsed),
                        latency_ms=elapsed_ms,
                    )
                )
                log_event(
                    logger,
                    "source_fetched",
                    correlation_id=correlation_id,
                    source=source_name,
                    fetched_count=len(parsed),
                    latency_ms=elapsed_ms,
                )
            except httpx.TimeoutException as exc:
                elapsed_ms = int((time.perf_counter() - started) * 1000)
                telemetry.append(
                    SourceTelemetry(
                        source=source_name,
                        status="timeout",
                        fetched_count=0,
                        latency_ms=elapsed_ms,
                        error=str(exc),
                    )
                )
                log_event(
                    logger,
                    "source_timeout",
                    level=30,
                    correlation_id=correlation_id,
                    source=source_name,
                    latency_ms=elapsed_ms,
                )
            except Exception as exc:
                elapsed_ms = int((time.perf_counter() - started) * 1000)
                telemetry.append(
                    SourceTelemetry(
                        source=source_name,
                        status="error",
                        fetched_count=0,
                        latency_ms=elapsed_ms,
                        error=f"{type(exc).__name__}: {exc}",
                    )
                )
                log_event(
                    logger,
                    "source_error",
                    level=30,
                    correlation_id=correlation_id,
                    source=source_name,
                    error=type(exc).__name__,
                    latency_ms=elapsed_ms,
                )
    finally:
        if owns_client:
            http.close()

    return all_jobs, telemetry
