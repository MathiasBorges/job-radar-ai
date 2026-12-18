"""Pydantic v2 data contracts for Job Radar AI."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field, field_validator


class JobListing(BaseModel):
    """Normalized job record aggregated from an open public job API."""

    id: str = Field(min_length=1, description="Identificador canônico da vaga na fonte")
    source: Literal["remotive", "jobicy", "arbeitnow", "custom"]
    title: str = Field(min_length=2)
    company: str = Field(min_length=1)
    location: str = Field(default="Remoto")
    remote: bool = Field(default=True)
    url: str = Field(min_length=8)
    published_at: str = Field(default="")
    tags: list[str] = Field(default_factory=list)
    salary: str = Field(default="")
    description: str = Field(default="")

    @field_validator("tags", mode="before")
    @classmethod
    def _clean_tags(cls, value: object) -> list[str]:
        if not value:
            return []
        if isinstance(value, str):
            return [t.strip() for t in value.split(",") if t.strip()]
        return [str(t).strip() for t in value if str(t).strip()]


class CandidateProfile(BaseModel):
    """Candidate skills and career preferences used for personalized AI analysis."""

    target_role: str = Field(default="Estágio em Engenharia de IA")
    skills: list[str] = Field(default_factory=list)
    seniority: Literal["estagio", "junior", "pleno", "senior", "qualquer"] = "qualquer"
    remote_only: bool = True
    notes: str = Field(default="", max_length=600)

    @field_validator("skills", mode="before")
    @classmethod
    def _normalize_skills(cls, value: object) -> list[str]:
        if isinstance(value, str):
            return [s.strip() for s in value.split(",") if s.strip()]
        if isinstance(value, list):
            return [str(s).strip() for s in value if str(s).strip()]
        return []


class SearchRequest(BaseModel):
    """Input payload for job search and ranking."""

    keywords: str = Field(min_length=2, max_length=160)
    profile: CandidateProfile = Field(default_factory=CandidateProfile)
    limit: int = Field(default=10, ge=1, le=50)
    use_ai: bool = Field(default=True)
    ai_top_n: int = Field(default=5, ge=1, le=15)


class JobAIAnalysis(BaseModel):
    """Structured AI (or deterministic fallback) evaluation for a single job listing."""

    fit_score: int = Field(ge=0, le=100, description="Aderência auditada de 0 a 100")
    verdict: Literal["alta_aderencia", "boa_aderencia", "aderencia_parcial", "baixa_aderencia"]
    personalized_summary: str = Field(min_length=10, max_length=500)
    matched_skills: list[str] = Field(default_factory=list)
    missing_skills: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)
    model_used: str = Field(default="deterministic-fallback")
    guardrail_notes: list[str] = Field(default_factory=list)


class RankedJob(BaseModel):
    """Job enriched with hybrid BM25+RRF retrieval score and optional AI analysis."""

    job: JobListing
    bm25_score: float = Field(ge=0.0)
    skill_score: float = Field(ge=0.0, le=1.0)
    rrf_score: float = Field(ge=0.0)
    matched_keywords: list[str] = Field(default_factory=list)
    analysis: JobAIAnalysis | None = None


class SourceTelemetry(BaseModel):
    """Execution status of a single upstream job API."""

    source: str
    status: Literal["ok", "timeout", "error"]
    fetched_count: int = 0
    latency_ms: int = 0
    error: str | None = None


class SearchResponse(BaseModel):
    """Full search response with ranked jobs, provider telemetry, and audit metadata."""

    run_id: str
    correlation_id: str
    keywords: str
    total_fetched: int
    total_deduplicated: int
    analysis_mode: Literal["gemini", "deterministic-fallback", "ranking-only"]
    sources: list[SourceTelemetry]
    results: list[RankedJob]
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class WebhookAlertPayload(BaseModel):
    """Inbound webhook payload for automated scheduled job alerts."""

    event_type: Literal["job_alert.trigger", "profile.updated"] = "job_alert.trigger"
    keywords: str = Field(min_length=2, max_length=160)
    profile: CandidateProfile = Field(default_factory=CandidateProfile)
    limit: int = Field(default=5, ge=1, le=20)
    use_ai: bool = True
    callback_label: str = Field(default="default-schedule", max_length=80)
