"""Deterministic regression evals and unit tests for hybrid BM25 + RRF job ranking."""

from __future__ import annotations

from job_radar.ranking import deduplicate_jobs, rank_jobs_hybrid
from job_radar.schemas import CandidateProfile, JobListing


def _sample_jobs() -> list[JobListing]:
    return [
        JobListing(
            id="remotive:1",
            source="remotive",
            title="AI Engineer Intern (Python, MCP, RAG)",
            company="NovaLabs",
            location="Worldwide",
            remote=True,
            url="https://example.com/jobs/1",
            tags=["python", "ai", "rag", "mcp", "sql"],
            description="Build Python MCP servers, hybrid BM25 RAG pipelines, pytest evals, FastAPI webhooks, and Docker services.",
        ),
        JobListing(
            id="jobicy:2",
            source="jobicy",
            title="Python Backend & LLM Engineer",
            company="CloudCraft",
            location="Remote - Americas",
            remote=True,
            url="https://example.com/jobs/2",
            tags=["python", "fastapi", "docker", "llm"],
            description="Integrate LLM APIs with Pydantic validation, REST webhooks, and SQLite/PostgreSQL storage.",
        ),
        JobListing(
            id="arbeitnow:3",
            source="arbeitnow",
            title="Senior Frontend React Designer",
            company="PixelStudio",
            location="Berlin",
            remote=False,
            url="https://example.com/jobs/3",
            tags=["react", "figma", "css"],
            description="Design marketing landing pages and CSS animations.",
        ),
        JobListing(
            id="remotive:4",
            source="remotive",
            title="Data Automation Analyst (SQL & Python)",
            company="MetricsCo",
            location="Remote",
            remote=True,
            url="https://example.com/jobs/4",
            tags=["sql", "python", "etl"],
            description="Write SQL queries, Python scripts, and scheduled data pipelines.",
        ),
    ]


def test_deduplicate_jobs_removes_cross_source_duplicates() -> None:
    j1 = _sample_jobs()[0]
    j1_dup = j1.model_copy(update={"id": "jobicy:999", "source": "jobicy", "title": "  AI Engineer Intern (Python, MCP, RAG) "})
    unique = deduplicate_jobs([j1, j1_dup, _sample_jobs()[1]])
    assert len(unique) == 2
    assert unique[0].id == "remotive:1"


def test_eval_hybrid_ranking_recall_at_2_for_ai_intern_profile() -> None:
    """Regression eval: AI/Python/MCP jobs must occupy top-2 positions (Recall@2 == 1.0)."""
    profile = CandidateProfile(
        target_role="AI Engineer Intern",
        skills=["python", "mcp", "rag", "pytest", "sql", "docker"],
        seniority="estagio",
        remote_only=True,
    )
    ranked = rank_jobs_hybrid(_sample_jobs(), "AI Engineer Python MCP", profile, limit=3)
    top2_ids = {r.job.id for r in ranked[:2]}
    assert ranked[0].job.id == "remotive:1"
    assert top2_ids == {"remotive:1", "jobicy:2"}
    assert ranked[0].bm25_score > ranked[-1].bm25_score
    assert ranked[0].rrf_score >= ranked[1].rrf_score


def test_eval_synonym_expansion_matches_portuguese_query_to_english_listing() -> None:
    """Regression eval: Portuguese query 'estagio ia' must retrieve English 'AI Engineer Intern'."""
    profile = CandidateProfile(target_role="Estágio IA", skills=["python", "rag"], seniority="estagio")
    ranked = rank_jobs_hybrid(_sample_jobs(), "estagio ia python", profile, limit=3)
    assert ranked[0].job.id == "remotive:1"
    assert ranked[0].bm25_score > 0
