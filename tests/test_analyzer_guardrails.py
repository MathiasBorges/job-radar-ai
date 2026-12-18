"""Contract tests and deterministic anti-hallucination guardrails for Gemini job analyzer."""

from __future__ import annotations

import json
from types import SimpleNamespace

from job_radar.analyzer import analyze_ranked_jobs, validate_and_ground_analysis
from job_radar.schemas import CandidateProfile, JobListing, RankedJob


def _make_ranked() -> RankedJob:
    job = JobListing(
        id="remotive:42",
        source="remotive",
        title="AI Engineering Intern",
        company="SynthLabs",
        location="Remote",
        remote=True,
        url="https://example.com/jobs/42",
        tags=["python", "mcp", "pytest"],
        description="Work with Python, MCP servers, REST APIs, webhooks, SQL, and Docker.",
    )
    return RankedJob(job=job, bm25_score=6.4, skill_score=0.85, rrf_score=0.032, matched_keywords=["python", "mcp"])


def test_guardrail_clamps_out_of_range_score_and_strips_hallucinated_skills() -> None:
    ranked = _make_ranked()
    profile = CandidateProfile(skills=["python", "sql"])
    raw_llm = {
        "job_id": "remotive:42",
        "fit_score": 145,
        "personalized_summary": "Excelente vaga para atuar com Python e servidores MCP.",
        "matched_skills": ["python", "COBOL_INVENTADO", "mcp"],
        "missing_skills": ["docker"],
        "recommendations": ["Destaque projetos MCP com pytest."],
    }

    validated = validate_and_ground_analysis(raw_llm, ranked, profile, model_used="gemini-4-hydrogen")
    assert validated.fit_score == 100
    assert validated.verdict == "alta_aderencia"
    assert "COBOL_INVENTADO" not in validated.matched_skills
    assert "python" in validated.matched_skills
    assert "mcp" in validated.matched_skills
    assert any("limitado" in n for n in validated.guardrail_notes)
    assert any("COBOL_INVENTADO" in n for n in validated.guardrail_notes)


def test_analyze_with_mocked_gemini_interactions_client() -> None:
    ranked = _make_ranked()
    profile = CandidateProfile(skills=["python", "mcp", "sql"])

    fake_payload = {
        "evaluations": [
            {
                "job_id": "remotive:42",
                "fit_score": 88,
                "personalized_summary": "Forte aderência técnica em Python, MCP e SQL para estágio remoto.",
                "matched_skills": ["python", "mcp", "sql"],
                "missing_skills": ["docker"],
                "recommendations": ["Envie o repositório público do servidor MCP com CI verde."],
            }
        ]
    }

    class FakeInteractions:
        def create(self, **kwargs):
            assert kwargs["model"] == "gemini-4-hydrogen"
            assert kwargs["response_format"]["mime_type"] == "application/json"
            return SimpleNamespace(output_text=json.dumps(fake_payload))

    fake_client = SimpleNamespace(interactions=FakeInteractions())
    enriched, mode = analyze_ranked_jobs([ranked], profile, genai_client=fake_client)
    assert mode == "gemini"
    assert enriched[0].analysis is not None
    assert enriched[0].analysis.fit_score == 88
    assert enriched[0].analysis.model_used == "gemini-4-hydrogen"


def test_analyze_falls_back_deterministically_on_gemini_failure() -> None:
    ranked = _make_ranked()
    profile = CandidateProfile(skills=["python", "mcp"])

    class FailingInteractions:
        def create(self, **kwargs):
            raise RuntimeError("Upstream 503 unavailable")

    fake_client = SimpleNamespace(interactions=FailingInteractions())
    enriched, mode = analyze_ranked_jobs([ranked], profile, genai_client=fake_client)
    assert mode == "deterministic-fallback"
    assert enriched[0].analysis is not None
    assert 0 <= enriched[0].analysis.fit_score <= 100
    assert enriched[0].analysis.model_used == "deterministic-fallback"
