"""Gemini Interactions API analyzer with deterministic post-generation guardrails."""

from __future__ import annotations

import json
import os
import re
from typing import Any

from pydantic import BaseModel, Field

from job_radar.logging_utils import get_logger, log_event
from job_radar.ranking import normalize_text
from job_radar.schemas import CandidateProfile, JobAIAnalysis, RankedJob

logger = get_logger("job_radar.analyzer")

DEFAULT_MODEL = "gemini-4-hydrogen"
DEFAULT_FALLBACK_MODEL = "gemini-3.5-flash-lite"

SYSTEM_PROMPT = """Você é um especialista sênior em Engenharia de IA e Recrutamento Técnico.
Sua tarefa é avaliar vagas reais coletadas na web frente ao perfil de um candidato.

REGRAS INVIOLÁVEIS:
1. Baseie-se EXCLUSIVAMENTE na descrição da vaga e no perfil do candidato fornecidos.
2. NUNCA invente salários, benefícios, tecnologias ou requisitos que não constem na vaga.
3. Em matched_skills, liste apenas tecnologias presentes tanto no perfil quanto na vaga.
4. Em missing_skills, liste requisitos importantes da vaga ausentes no perfil do candidato.
5. Escreva personalized_summary e recommendations em português do Brasil claro, técnico e objetivo.
6. Retorne JSON estritamente conforme o schema fornecido.
"""


class _BatchItem(BaseModel):
    job_id: str
    fit_score: int = Field(ge=0, le=100)
    personalized_summary: str
    matched_skills: list[str] = Field(default_factory=list)
    missing_skills: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)


class _BatchResponse(BaseModel):
    evaluations: list[_BatchItem]


def _score_to_verdict(score: int) -> str:
    if score >= 80:
        return "alta_aderencia"
    if score >= 60:
        return "boa_aderencia"
    if score >= 40:
        return "aderencia_parcial"
    return "baixa_aderencia"


def validate_and_ground_analysis(
    raw: dict[str, Any],
    ranked_job: RankedJob,
    profile: CandidateProfile,
    model_used: str,
) -> JobAIAnalysis:
    """Deterministic post-LLM guardrail: clamp scores and verify skill grounding."""
    notes: list[str] = []
    job = ranked_job.job
    job_corpus = normalize_text(f"{job.title} {' '.join(job.tags)} {job.description}")
    profile_corpus = normalize_text(f"{profile.target_role} {' '.join(profile.skills)} {profile.notes}")

    raw_score = raw.get("fit_score", 50)
    try:
        score = int(round(float(raw_score)))
    except (TypeError, ValueError):
        score = 50
        notes.append("fit_score inválido ajustado para 50")

    if score < 0 or score > 100:
        notes.append(f"fit_score {score} limitado ao intervalo [0, 100]")
        score = max(0, min(100, score))

    # Ground matched_skills against actual job text
    verified_matched: list[str] = []
    for skill in raw.get("matched_skills", []):
        s_clean = str(skill).strip()
        s_norm = normalize_text(s_clean)
        if not s_norm:
            continue
        if s_norm in job_corpus or s_norm in profile_corpus:
            if s_clean not in verified_matched:
                verified_matched.append(s_clean)
        else:
            notes.append(f"skill não comprovada removida: {s_clean}")

    verified_missing = [str(s).strip() for s in raw.get("missing_skills", []) if str(s).strip()][:6]
    recs = [str(r).strip() for r in raw.get("recommendations", []) if str(r).strip()][:4]
    if not recs:
        recs = ["Destaque projetos públicos no GitHub que comprovem experiência prática com os requisitos da vaga."]

    summary = str(raw.get("personalized_summary") or "").strip()
    if len(summary) < 10:
        summary = f"Vaga de {job.title} na {job.company} ({job.location}) com aderência estimada de {score}%."
        notes.append("resumo vazio preenchido deterministicamente")
    summary = summary[:495]

    return JobAIAnalysis(
        fit_score=score,
        verdict=_score_to_verdict(score),  # type: ignore[arg-type]
        personalized_summary=summary,
        matched_skills=verified_matched[:8],
        missing_skills=verified_missing,
        recommendations=recs,
        model_used=model_used,
        guardrail_notes=notes,
    )


def build_deterministic_analysis(ranked_job: RankedJob, profile: CandidateProfile) -> JobAIAnalysis:
    """Offline deterministic analysis when GEMINI_API_KEY is absent or upstream AI fails."""
    job = ranked_job.job
    corpus = normalize_text(f"{job.title} {' '.join(job.tags)} {job.description}")
    matched: list[str] = []
    missing: list[str] = []

    for skill in profile.skills:
        s_norm = normalize_text(skill)
        if s_norm and re.search(rf"(?<![a-z0-9]){re.escape(s_norm)}(?![a-z0-9])", corpus):
            matched.append(skill)

    common_tech = [
        "python", "sql", "docker", "fastapi", "pytest", "rag", "mcp",
        "llm", "typescript", "aws", "gcp", "cloudflare", "kubernetes", "git",
    ]
    profile_norm_set = {normalize_text(s) for s in profile.skills}
    for tech in common_tech:
        if tech not in profile_norm_set and re.search(rf"(?<![a-z0-9]){re.escape(tech)}(?![a-z0-9])", corpus):
            missing.append(tech)

    bm25_component = min(45, int(ranked_job.bm25_score * 8))
    skill_component = int(ranked_job.skill_score * 50)
    remote_bonus = 5 if (profile.remote_only and job.remote) else 0
    score = max(15, min(98, bm25_component + skill_component + remote_bonus))

    matched_str = ", ".join(matched[:4]) if matched else "termos-chave da busca"
    summary = (
        f"Vaga de {job.title} na {job.company} ({job.location}). "
        f"Alinhamento principal em {matched_str} (BM25={ranked_job.bm25_score:.2f}, RRF={ranked_job.rrf_score:.4f})."
    )
    recs = [
        f"Adapte o topo do currículo destacando evidências práticas em {matched_str}.",
        (
            f"Estude ou mencione familiaridade com {', '.join(missing[:3])} para cobrir requisitos da descrição."
            if missing
            else "Inclua links diretos para repositórios públicos com testes automatizados e documentação técnica."
        ),
    ]
    return validate_and_ground_analysis(
        {
            "fit_score": score,
            "personalized_summary": summary,
            "matched_skills": matched,
            "missing_skills": missing[:5],
            "recommendations": recs,
        },
        ranked_job,
        profile,
        model_used="deterministic-fallback",
    )


def analyze_ranked_jobs(
    ranked_jobs: list[RankedJob],
    profile: CandidateProfile,
    *,
    top_n: int = 5,
    api_key: str | None = None,
    model: str | None = None,
    fallback_model: str | None = None,
    genai_client: Any | None = None,
    correlation_id: str = "local",
) -> tuple[list[RankedJob], str]:
    """Enrich top-N ranked jobs with Gemini Interactions API or deterministic fallback."""
    if not ranked_jobs:
        return [], "ranking-only"

    targets = ranked_jobs[:top_n]
    resolved_key = api_key or os.getenv("GEMINI_API_KEY", "").strip()
    primary_model = model or os.getenv("GEMINI_MODEL", DEFAULT_MODEL)
    secondary_model = fallback_model or os.getenv("GEMINI_FALLBACK_MODEL", DEFAULT_FALLBACK_MODEL)

    if not resolved_key and genai_client is None:
        for item in targets:
            item.analysis = build_deterministic_analysis(item, profile)
        return ranked_jobs, "deterministic-fallback"

    client = genai_client
    if client is None:
        from google import genai  # lazy import so offline tests don't require SDK at import time

        client = genai.Client(api_key=resolved_key)

    payload_for_prompt = {
        "candidate_profile": profile.model_dump(),
        "jobs": [
            {
                "job_id": r.job.id,
                "title": r.job.title,
                "company": r.job.company,
                "location": r.job.location,
                "tags": r.job.tags[:10],
                "bm25_score": r.bm25_score,
                "description_excerpt": r.job.description[:1200],
            }
            for r in targets
        ],
    }

    prompt = (
        "Analise as vagas abaixo para o candidato e retorne uma avaliação personalizada para cada job_id.\n\n"
        + json.dumps(payload_for_prompt, ensure_ascii=False)
    )

    models_to_try = [primary_model]
    if secondary_model and secondary_model != primary_model:
        models_to_try.append(secondary_model)

    for candidate_model in models_to_try:
        try:
            interaction = client.interactions.create(
                model=candidate_model,
                system_instruction=SYSTEM_PROMPT,
                input=prompt,
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": _BatchResponse.model_json_schema(),
                },
                store=False,
            )
            raw_text = getattr(interaction, "output_text", None) or ""
            parsed = json.loads(raw_text)
            evals_by_id = {e["job_id"]: e for e in parsed.get("evaluations", []) if "job_id" in e}

            for item in targets:
                raw_eval = evals_by_id.get(item.job.id)
                if raw_eval:
                    item.analysis = validate_and_ground_analysis(raw_eval, item, profile, candidate_model)
                else:
                    item.analysis = build_deterministic_analysis(item, profile)

            log_event(
                logger,
                "gemini_analysis_completed",
                correlation_id=correlation_id,
                model=candidate_model,
                analyzed_count=len(targets),
            )
            return ranked_jobs, "gemini"
        except Exception as exc:
            log_event(
                logger,
                "gemini_analysis_failed",
                level=30,
                correlation_id=correlation_id,
                model=candidate_model,
                error=f"{type(exc).__name__}: {exc}",
            )

    for item in targets:
        item.analysis = build_deterministic_analysis(item, profile)
    return ranked_jobs, "deterministic-fallback"
