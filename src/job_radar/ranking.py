"""Hybrid deterministic ranking: BM25 lexical scoring + Skill/Role matching fused via RRF."""

from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from collections import Counter

from job_radar.schemas import CandidateProfile, JobListing, RankedJob

STOPWORDS = {
    "de", "da", "do", "das", "dos", "e", "em", "no", "na", "para", "por", "com", "sem",
    "the", "and", "for", "with", "from", "that", "this", "are", "you", "our", "your",
    "will", "have", "role", "job", "work", "team", "remote", "vaga", "vagas",
}

SYNONYM_GROUPS: list[set[str]] = [
    {"ai", "ia", "llm", "llms", "genai", "generative", "agent", "agents", "rag", "mcp"},
    {"estagio", "estagiario", "intern", "internship", "trainee"},
    {"junior", "jr", "entry", "associate"},
    {"python", "fastapi", "pytest", "pydantic", "django", "flask"},
    {"sql", "sqlite", "postgres", "postgresql", "mysql", "database"},
    {"docker", "container", "containers", "kubernetes", "k8s"},
    {"webhook", "webhooks", "rest", "api", "apis"},
    {"cloudflare", "workers", "serverless", "edge"},
]

SENIORITY_TERMS: dict[str, set[str]] = {
    "estagio": {"intern", "internship", "estagio", "estagiario", "trainee", "student"},
    "junior": {"junior", "jr", "entry", "associate", "graduate"},
    "pleno": {"mid", "pleno", "intermediate", "ii"},
    "senior": {"senior", "sr", "staff", "principal", "lead"},
}


def normalize_text(text: str) -> str:
    """Fold accents and lowercase text deterministically."""
    decomposed = unicodedata.normalize("NFD", text or "")
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return stripped.lower()


def tokenize(text: str) -> list[str]:
    """Tokenize text preserving technical tokens like c++, node.js, ci/cd."""
    norm = normalize_text(text)
    tokens = re.findall(r"[a-z0-9][a-z0-9.+#/-]*", norm)
    return [t for t in tokens if len(t) >= 2 and t not in STOPWORDS]


def expand_query_tokens(tokens: list[str]) -> list[str]:
    """Expand query tokens with controlled domain synonyms (weight stays lower than exact match)."""
    expanded = list(tokens)
    seen = set(tokens)
    for tok in tokens:
        for group in SYNONYM_GROUPS:
            if tok in group:
                for syn in sorted(group):
                    if syn not in seen:
                        expanded.append(syn)
                        seen.add(syn)
    return expanded


def deduplicate_jobs(jobs: list[JobListing]) -> list[JobListing]:
    """Remove duplicate job postings across providers using canonical title+company hash."""
    seen: set[str] = set()
    unique: list[JobListing] = []
    for job in jobs:
        key_raw = f"{normalize_text(job.title).strip()}|{normalize_text(job.company).strip()}"
        digest = hashlib.sha256(key_raw.encode("utf-8")).hexdigest()[:16]
        if digest not in seen:
            seen.add(digest)
            unique.append(job)
    return unique


def rank_jobs_hybrid(
    jobs: list[JobListing],
    keywords: str,
    profile: CandidateProfile,
    *,
    limit: int = 10,
    rrf_k: int = 60,
) -> list[RankedJob]:
    """Rank jobs using Reciprocal Rank Fusion (RRF) over BM25 lexical rank and profile skill rank."""
    filtered = [j for j in jobs if (not profile.remote_only or j.remote)]
    if not filtered:
        filtered = list(jobs)
    if not filtered:
        return []

    raw_query_tokens = tokenize(keywords)
    expanded_query_tokens = expand_query_tokens(raw_query_tokens)

    # Build weighted document representations (title & tags boosted 3x)
    doc_tokens: list[list[str]] = []
    doc_freq: Counter[str] = Counter()
    for job in filtered:
        title_toks = tokenize(job.title)
        tag_toks = tokenize(" ".join(job.tags))
        desc_toks = tokenize(job.description)
        combined = (title_toks * 3) + (tag_toks * 2) + desc_toks
        doc_tokens.append(combined)
        for unique_tok in set(combined):
            doc_freq[unique_tok] += 1

    n_docs = len(filtered)
    avg_dl = sum(len(d) for d in doc_tokens) / max(n_docs, 1)
    k1 = 1.5
    b = 0.75

    bm25_scores: list[float] = []
    skill_scores: list[float] = []
    matched_kw_lists: list[list[str]] = []

    profile_skills = [normalize_text(s) for s in profile.skills if s.strip()]
    role_tokens = set(tokenize(profile.target_role))

    for idx, job in enumerate(filtered):
        tf = Counter(doc_tokens[idx])
        dl = len(doc_tokens[idx]) or 1
        score = 0.0
        matched_here: list[str] = []

        for qtok in expanded_query_tokens:
            freq = tf.get(qtok, 0)
            if freq > 0:
                df = doc_freq.get(qtok, 1)
                idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
                denom = freq + k1 * (1.0 - b + b * (dl / max(avg_dl, 1.0)))
                weight = 1.0 if qtok in raw_query_tokens else 0.45
                score += weight * idf * ((freq * (k1 + 1.0)) / denom)
                if qtok in raw_query_tokens and qtok not in matched_here:
                    matched_here.append(qtok)

        bm25_scores.append(round(score, 4))

        # Second ranker: explicit candidate skill coverage + role/seniority alignment
        full_norm = normalize_text(f"{job.title} {' '.join(job.tags)} {job.description}")
        if profile_skills:
            hits = [s for s in profile_skills if re.search(rf"(?<![a-z0-9]){re.escape(s)}(?![a-z0-9])", full_norm)]
            skill_ratio = len(hits) / len(profile_skills)
        else:
            hits = []
            skill_ratio = 0.5 if matched_here else 0.1

        title_set = set(tokenize(job.title))
        role_bonus = 0.15 if (role_tokens and role_tokens.intersection(title_set)) else 0.0
        seniority_bonus = 0.0
        if profile.seniority != "qualquer":
            wanted = SENIORITY_TERMS.get(profile.seniority, set())
            if wanted.intersection(title_set):
                seniority_bonus = 0.15

        combined_skill = min(1.0, round(skill_ratio * 0.75 + role_bonus + seniority_bonus, 4))
        skill_scores.append(combined_skill)
        for h in hits:
            if h not in matched_here:
                matched_here.append(h)
        matched_kw_lists.append(matched_here)

    # Compute ranks (1-based) for RRF
    bm25_order = sorted(range(n_docs), key=lambda i: (-bm25_scores[i], -skill_scores[i], filtered[i].id))
    skill_order = sorted(range(n_docs), key=lambda i: (-skill_scores[i], -bm25_scores[i], filtered[i].id))

    bm25_rank = {idx: rank + 1 for rank, idx in enumerate(bm25_order)}
    skill_rank = {idx: rank + 1 for rank, idx in enumerate(skill_order)}

    ranked: list[RankedJob] = []
    for idx, job in enumerate(filtered):
        rrf = (1.0 / (rrf_k + bm25_rank[idx])) + (1.0 / (rrf_k + skill_rank[idx]))
        # Small tie-breaker when bm25 > 0 so truly irrelevant zero-match jobs sink
        if bm25_scores[idx] == 0.0 and skill_scores[idx] <= 0.15:
            rrf *= 0.25
        ranked.append(
            RankedJob(
                job=job,
                bm25_score=bm25_scores[idx],
                skill_score=skill_scores[idx],
                rrf_score=round(rrf, 6),
                matched_keywords=matched_kw_lists[idx],
            )
        )

    ranked.sort(key=lambda r: (-r.rrf_score, -r.bm25_score, -r.skill_score, r.job.id))
    return ranked[:limit]
