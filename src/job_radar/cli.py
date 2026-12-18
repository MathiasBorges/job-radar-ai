"""CLI entrypoint for scheduled or interactive job searches."""

from __future__ import annotations

import argparse
import json
import uuid
from pathlib import Path

from dotenv import load_dotenv

from job_radar.analyzer import analyze_ranked_jobs
from job_radar.ranking import deduplicate_jobs, rank_jobs_hybrid
from job_radar.schemas import CandidateProfile, SearchResponse
from job_radar.sources import fetch_public_jobs
from job_radar.storage import JobRadarStorage


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(prog="job-radar", description="Busca inteligente de vagas com BM25+RRF e Gemini AI.")
    sub = parser.add_subparsers(dest="command", required=True)

    search_p = sub.add_parser("search", help="Buscar e ranquear vagas por palavras-chave")
    search_p.add_argument("keywords", help="Palavras-chave da busca (ex.: 'AI Engineer Python')")
    search_p.add_argument("--role", default="Engenharia de IA", help="Cargo alvo do candidato")
    search_p.add_argument("--skills", default="python,sql,docker,llm,rag,mcp", help="Lista separada por vírgula")
    search_p.add_argument("--seniority", default="qualquer", choices=["estagio", "junior", "pleno", "senior", "qualquer"])
    search_p.add_argument("--limit", type=int, default=8)
    search_p.add_argument("--no-ai", action="store_true", help="Desativar etapa de análise IA")
    search_p.add_argument("--db", default="./data/job_radar.db")
    search_p.add_argument("--export", default="", help="Salvar resultado completo em JSON")

    args = parser.parse_args(argv)
    if args.command == "search":
        profile = CandidateProfile(
            target_role=args.role,
            skills=[s.strip() for s in args.skills.split(",") if s.strip()],
            seniority=args.seniority,
        )
        cid = uuid.uuid4().hex[:10]
        raw_jobs, telemetry = fetch_public_jobs(args.keywords, correlation_id=cid)
        unique = deduplicate_jobs(raw_jobs)
        ranked = rank_jobs_hybrid(unique, args.keywords, profile, limit=args.limit)
        mode = "ranking-only"
        if not args.no_ai and ranked:
            ranked, mode = analyze_ranked_jobs(ranked, profile, top_n=min(5, len(ranked)), correlation_id=cid)

        resp = SearchResponse(
            run_id=f"cli_{uuid.uuid4().hex[:10]}",
            correlation_id=cid,
            keywords=args.keywords,
            total_fetched=len(raw_jobs),
            total_deduplicated=len(unique),
            analysis_mode=mode,  # type: ignore[arg-type]
            sources=telemetry,
            results=ranked,
        )
        JobRadarStorage(args.db).save_search_run(resp)

        print(f"\n[Job Radar AI] {len(resp.results)} vagas selecionadas (modo: {resp.analysis_mode})\n")
        for idx, item in enumerate(resp.results, start=1):
            fit = f" | Fit IA: {item.analysis.fit_score}%" if item.analysis else ""
            print(f"{idx}. {item.job.title} — {item.job.company} [{item.job.source}]{fit}")
            print(f"   RRF={item.rrf_score:.4f} | BM25={item.bm25_score:.2f} | URL: {item.job.url}")
            if item.analysis:
                print(f"   Resumo: {item.analysis.personalized_summary}")
                print(f"   Recomendação: {item.analysis.recommendations[0]}")
            print()

        if args.export:
            out_path = Path(args.export)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(resp.model_dump_json(indent=2), encoding="utf-8")
            print(f"JSON exportado para: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
