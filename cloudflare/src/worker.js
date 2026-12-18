/**
 * Job Radar AI — Cloudflare Worker (Edge API + Static Assets)
 * Multi-source public job aggregation + Hybrid BM25/RRF ranking + Gemini Interactions API analysis.
 */

const USER_AGENT = "JobRadarAI-Edge/1.0 (+https://github.com/MathiasBorges/job-radar-ai)";

const STOPWORDS = new Set([
  "de", "da", "do", "das", "dos", "e", "em", "no", "na", "para", "por", "com", "sem",
  "the", "and", "for", "with", "from", "that", "this", "are", "you", "our", "your",
  "will", "have", "role", "job", "work", "team", "remote", "vaga", "vagas",
]);

const SYNONYM_GROUPS = [
  ["ai", "ia", "llm", "llms", "genai", "generative", "agent", "agents", "rag", "mcp"],
  ["estagio", "estagiario", "intern", "internship", "trainee"],
  ["junior", "jr", "entry", "associate"],
  ["python", "fastapi", "pytest", "pydantic", "django", "flask"],
  ["sql", "sqlite", "postgres", "postgresql", "mysql", "database"],
  ["docker", "container", "containers", "kubernetes", "k8s"],
  ["webhook", "webhooks", "rest", "api", "apis"],
  ["cloudflare", "workers", "serverless", "edge"],
];

const SENIORITY_TERMS = {
  estagio: new Set(["intern", "internship", "estagio", "estagiario", "trainee", "student"]),
  junior: new Set(["junior", "jr", "entry", "associate", "graduate"]),
  pleno: new Set(["mid", "pleno", "intermediate", "ii"]),
  senior: new Set(["senior", "sr", "staff", "principal", "lead"]),
};

function jsonResponse(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
      "X-Content-Type-Options": "nosniff",
    },
  });
}

function normalizeText(input) {
  return String(input || "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase();
}

function stripHtml(raw, maxChars = 1800) {
  if (!raw) return "";
  return String(raw)
    .replace(/<[^>]+>/g, " ")
    .replace(/&nbsp;/gi, " ")
    .replace(/&amp;/gi, "&")
    .replace(/&lt;/gi, "<")
    .replace(/&gt;/gi, ">")
    .replace(/&quot;/gi, '"')
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, maxChars);
}

function tokenize(text) {
  const norm = normalizeText(text);
  const matches = norm.match(/[a-z0-9][a-z0-9.+#/-]*/g) || [];
  return matches.filter((t) => t.length >= 2 && !STOPWORDS.has(t));
}

function expandTokens(tokens) {
  const out = [...tokens];
  const seen = new Set(tokens);
  for (const tok of tokens) {
    for (const group of SYNONYM_GROUPS) {
      if (group.includes(tok)) {
        for (const syn of group) {
          if (!seen.has(syn)) {
            seen.add(syn);
            out.push(syn);
          }
        }
      }
    }
  }
  return out;
}

function hasWholeToken(corpus, term) {
  const escaped = term.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return new RegExp(`(?<![a-z0-9])${escaped}(?![a-z0-9])`).test(corpus);
}

async function fetchSource(name, url, normalizer) {
  const started = Date.now();
  try {
    const res = await fetch(url, {
      headers: { "User-Agent": USER_AGENT, Accept: "application/json" },
      signal: AbortSignal.timeout(7000),
    });
    if (!res.ok) {
      return {
        jobs: [],
        telemetry: { source: name, status: "error", fetched_count: 0, latency_ms: Date.now() - started, error: `HTTP ${res.status}` },
      };
    }
    const payload = await res.json();
    const jobs = normalizer(payload);
    return {
      jobs,
      telemetry: { source: name, status: "ok", fetched_count: jobs.length, latency_ms: Date.now() - started },
    };
  } catch (err) {
    const isTimeout = err?.name === "TimeoutError" || err?.name === "AbortError";
    return {
      jobs: [],
      telemetry: {
        source: name,
        status: isTimeout ? "timeout" : "error",
        fetched_count: 0,
        latency_ms: Date.now() - started,
        error: String(err?.message || err),
      },
    };
  }
}

function normalizeRemotive(payload) {
  return (payload?.jobs || [])
    .filter((i) => i?.title && i?.url)
    .map((i) => ({
      id: `remotive:${i.id ?? i.url}`,
      source: "remotive",
      title: String(i.title).trim(),
      company: String(i.company_name || "Empresa não informada").trim(),
      location: String(i.candidate_required_location || "Remoto").trim(),
      remote: true,
      url: String(i.url).trim(),
      published_at: String(i.publication_date || ""),
      tags: Array.isArray(i.tags) ? i.tags.slice(0, 8) : i.category ? [String(i.category)] : [],
      salary: String(i.salary || "").trim(),
      description: stripHtml(i.description),
    }));
}

function normalizeJobicy(payload) {
  return (payload?.jobs || [])
    .filter((i) => i?.jobTitle && i?.url)
    .map((i) => {
      const tags = [];
      for (const f of ["jobIndustry", "jobType"]) {
        if (Array.isArray(i[f])) tags.push(...i[f].map(String));
        else if (i[f]) tags.push(String(i[f]));
      }
      if (i.jobLevel) tags.push(String(i.jobLevel));
      const salary =
        i.annualSalaryMin || i.annualSalaryMax
          ? `${i.salaryCurrency || "USD"} ${i.annualSalaryMin || ""}-${i.annualSalaryMax || ""}`.replace(/-$/, "")
          : "";
      return {
        id: `jobicy:${i.id ?? i.url}`,
        source: "jobicy",
        title: String(i.jobTitle).trim(),
        company: String(i.companyName || "Empresa não informada").trim(),
        location: String(i.jobGeo || "Remoto").trim(),
        remote: true,
        url: String(i.url).trim(),
        published_at: String(i.pubDate || ""),
        tags: tags.slice(0, 8),
        salary,
        description: stripHtml(i.jobDescription || i.jobExcerpt),
      };
    });
}

function normalizeArbeitnow(payload) {
  return (payload?.data || [])
    .filter((i) => i?.title && i?.url)
    .map((i) => ({
      id: `arbeitnow:${i.slug ?? i.url}`,
      source: "arbeitnow",
      title: String(i.title).trim(),
      company: String(i.company_name || "Empresa não informada").trim(),
      location: String(i.location || (i.remote ? "Remoto" : "Presencial/Híbrido")).trim(),
      remote: Boolean(i.remote),
      url: String(i.url).trim(),
      published_at: i.created_at ? new Date(Number(i.created_at) * 1000).toISOString() : "",
      tags: Array.isArray(i.tags) ? i.tags.slice(0, 8) : [],
      salary: "",
      description: stripHtml(i.description),
    }));
}

function deduplicateJobs(jobs) {
  const seen = new Set();
  const unique = [];
  for (const j of jobs) {
    const key = `${normalizeText(j.title).trim()}|${normalizeText(j.company).trim()}`;
    if (!seen.has(key)) {
      seen.add(key);
      unique.push(j);
    }
  }
  return unique;
}

function rankHybrid(jobs, keywords, profile, limit = 12) {
  let pool = profile.remoteOnly ? jobs.filter((j) => j.remote) : jobs;
  if (pool.length === 0) pool = jobs;
  if (pool.length === 0) return [];

  const rawQ = tokenize(keywords);
  const expQ = expandTokens(rawQ);
  const rawQSet = new Set(rawQ);

  const docTokens = [];
  const df = new Map();
  for (const job of pool) {
    const t = tokenize(job.title);
    const g = tokenize((job.tags || []).join(" "));
    const d = tokenize(job.description);
    const all = [...t, ...t, ...t, ...g, ...g, ...d];
    docTokens.push(all);
    for (const u of new Set(all)) df.set(u, (df.get(u) || 0) + 1);
  }

  const N = pool.length;
  const avgDl = docTokens.reduce((s, a) => s + a.length, 0) / Math.max(N, 1);
  const k1 = 1.5;
  const b = 0.75;
  const rrfK = 60;

  const profileSkills = (profile.skills || []).map((s) => normalizeText(s).trim()).filter(Boolean);
  const roleTokens = new Set(tokenize(profile.targetRole || ""));

  const bm25Scores = [];
  const skillScores = [];
  const matchedLists = [];

  for (let i = 0; i < N; i++) {
    const tf = new Map();
    for (const tok of docTokens[i]) tf.set(tok, (tf.get(tok) || 0) + 1);
    const dl = docTokens[i].length || 1;
    let score = 0;
    const matched = [];

    for (const qtok of expQ) {
      const freq = tf.get(qtok) || 0;
      if (freq > 0) {
        const docF = df.get(qtok) || 1;
        const idf = Math.log(1 + (N - docF + 0.5) / (docF + 0.5));
        const denom = freq + k1 * (1 - b + (b * dl) / Math.max(avgDl, 1));
        const weight = rawQSet.has(qtok) ? 1.0 : 0.45;
        score += weight * idf * ((freq * (k1 + 1)) / denom);
        if (rawQSet.has(qtok) && !matched.includes(qtok)) matched.push(qtok);
      }
    }
    bm25Scores.push(Number(score.toFixed(4)));

    const job = pool[i];
    const fullNorm = normalizeText(`${job.title} ${(job.tags || []).join(" ")} ${job.description}`);
    let skillRatio = matched.length > 0 ? 0.5 : 0.1;
    const hits = [];
    if (profileSkills.length > 0) {
      for (const s of profileSkills) {
        if (hasWholeToken(fullNorm, s)) hits.push(s);
      }
      skillRatio = hits.length / profileSkills.length;
    }

    const titleSet = new Set(tokenize(job.title));
    const roleBonus = [...roleTokens].some((rt) => titleSet.has(rt)) ? 0.15 : 0;
    let seniorityBonus = 0;
    if (profile.seniority && profile.seniority !== "qualquer") {
      const wanted = SENIORITY_TERMS[profile.seniority];
      if (wanted && [...wanted].some((w) => titleSet.has(w))) seniorityBonus = 0.15;
    }

    const combined = Math.min(1, Number((skillRatio * 0.75 + roleBonus + seniorityBonus).toFixed(4)));
    skillScores.push(combined);
    for (const h of hits) if (!matched.includes(h)) matched.push(h);
    matchedLists.push(matched);
  }

  const indices = Array.from({ length: N }, (_, i) => i);
  const bm25Order = [...indices].sort((a, c) => bm25Scores[c] - bm25Scores[a] || skillScores[c] - skillScores[a]);
  const skillOrder = [...indices].sort((a, c) => skillScores[c] - skillScores[a] || bm25Scores[c] - bm25Scores[a]);
  const bm25Rank = new Map(bm25Order.map((idx, pos) => [idx, pos + 1]));
  const skillRank = new Map(skillOrder.map((idx, pos) => [idx, pos + 1]));

  const ranked = indices.map((idx) => {
    let rrf = 1 / (rrfK + bm25Rank.get(idx)) + 1 / (rrfK + skillRank.get(idx));
    if (bm25Scores[idx] === 0 && skillScores[idx] <= 0.15) rrf *= 0.25;
    return {
      job: pool[idx],
      bm25_score: bm25Scores[idx],
      skill_score: skillScores[idx],
      rrf_score: Number(rrf.toFixed(6)),
      matched_keywords: matchedLists[idx],
      analysis: null,
    };
  });

  ranked.sort((a, c) => c.rrf_score - a.rrf_score || c.bm25_score - a.bm25_score);
  return ranked.slice(0, limit);
}

function scoreToVerdict(score) {
  if (score >= 80) return "alta_aderencia";
  if (score >= 60) return "boa_aderencia";
  if (score >= 40) return "aderencia_parcial";
  return "baixa_aderencia";
}

function groundAnalysis(raw, item, profile, modelUsed) {
  const notes = [];
  const job = item.job;
  const jobCorpus = normalizeText(`${job.title} ${(job.tags || []).join(" ")} ${job.description}`);
  const profCorpus = normalizeText(`${profile.targetRole} ${(profile.skills || []).join(" ")} ${profile.notes || ""}`);

  let score = Math.round(Number(raw?.fit_score ?? 50));
  if (!Number.isFinite(score)) {
    score = 50;
    notes.push("fit_score normalizado para 50");
  }
  if (score < 0 || score > 100) {
    notes.push(`fit_score ${score} limitado a [0, 100]`);
    score = Math.max(0, Math.min(100, score));
  }

  const matched = [];
  for (const s of raw?.matched_skills || []) {
    const clean = String(s || "").trim();
    const norm = normalizeText(clean);
    if (!norm) continue;
    if (jobCorpus.includes(norm) || profCorpus.includes(norm)) {
      if (!matched.includes(clean)) matched.push(clean);
    } else {
      notes.push(`skill não comprovada filtrada: ${clean}`);
    }
  }

  const missing = (raw?.missing_skills || []).map((s) => String(s || "").trim()).filter(Boolean).slice(0, 6);
  const recs = (raw?.recommendations || []).map((s) => String(s || "").trim()).filter(Boolean).slice(0, 4);
  if (recs.length === 0) {
    recs.push("Evidencie projetos públicos no GitHub alinhados às tecnologias principais desta vaga.");
  }
  let summary = String(raw?.personalized_summary || "").trim();
  if (summary.length < 10) {
    summary = `Vaga de ${job.title} na ${job.company} (${job.location}) com aderência estimada de ${score}%.`;
  }

  return {
    fit_score: score,
    verdict: scoreToVerdict(score),
    personalized_summary: summary.slice(0, 495),
    matched_skills: matched.slice(0, 8),
    missing_skills: missing,
    recommendations: recs,
    model_used: modelUsed,
    guardrail_notes: notes,
  };
}

function deterministicFallback(item, profile) {
  const job = item.job;
  const corpus = normalizeText(`${job.title} ${(job.tags || []).join(" ")} ${job.description}`);
  const matched = (profile.skills || []).filter((s) => {
    const norm = normalizeText(s).trim();
    return norm && hasWholeToken(corpus, norm);
  });

  const common = ["python", "sql", "docker", "fastapi", "pytest", "rag", "mcp", "llm", "typescript", "aws", "gcp", "cloudflare", "kubernetes"];
  const profSet = new Set((profile.skills || []).map((s) => normalizeText(s).trim()));
  const missing = common.filter((t) => !profSet.has(t) && hasWholeToken(corpus, t)).slice(0, 5);

  const score = Math.max(
    18,
    Math.min(97, Math.min(45, Math.round(item.bm25_score * 8)) + Math.round(item.skill_score * 50) + (job.remote ? 5 : 0))
  );
  const matchedLabel = matched.length ? matched.slice(0, 4).join(", ") : "palavras-chave da busca";
  return groundAnalysis(
    {
      fit_score: score,
      personalized_summary: `${job.title} na ${job.company} (${job.location}). Principal aderência em ${matchedLabel}, ranqueada via busca híbrida BM25 + RRF.`,
      matched_skills: matched,
      missing_skills: missing,
      recommendations: [
        `Destaque experiências e repositórios práticos envolvendo ${matchedLabel} no topo do currículo.`,
        missing.length
          ? `Reforce familiaridade ou mencione projetos paralelos com ${missing.slice(0, 3).join(", ")}.`
          : "Anexe links diretos para demos ao vivo e testes automatizados (CI) ao enviar a candidatura.",
      ],
    },
    item,
    profile,
    "deterministic-fallback"
  );
}

async function analyzeWithGemini(rankedItems, profile, env, headerKey) {
  const apiKey = (headerKey || env.GEMINI_API_KEY || "").trim();
  if (!apiKey || rankedItems.length === 0) {
    for (const item of rankedItems) item.analysis = deterministicFallback(item, profile);
    return { mode: "deterministic-fallback", model: "deterministic-fallback" };
  }

  const schema = {
    type: "object",
    properties: {
      evaluations: {
        type: "array",
        items: {
          type: "object",
          properties: {
            job_id: { type: "string" },
            fit_score: { type: "integer" },
            personalized_summary: { type: "string" },
            matched_skills: { type: "array", items: { type: "string" } },
            missing_skills: { type: "array", items: { type: "string" } },
            recommendations: { type: "array", items: { type: "string" } },
          },
          required: ["job_id", "fit_score", "personalized_summary", "matched_skills", "missing_skills", "recommendations"],
        },
      },
    },
    required: ["evaluations"],
  };

  const payloadForPrompt = {
    candidate_profile: profile,
    jobs: rankedItems.map((r) => ({
      job_id: r.job.id,
      title: r.job.title,
      company: r.job.company,
      location: r.job.location,
      tags: r.job.tags,
      bm25_score: r.bm25_score,
      description_excerpt: r.job.description.slice(0, 1100),
    })),
  };

  const systemInstruction =
    "Você é um engenheiro sênior de IA avaliando vagas reais para um candidato. " +
    "Baseie-se EXCLUSIVAMENTE nos dados fornecidos. Nunca invente requisitos ou salários. " +
    "Escreva personalized_summary e recommendations em português do Brasil claro e prático.";

  const models = [env.GEMINI_MODEL || "gemini-4-hydrogen", env.GEMINI_FALLBACK_MODEL || "gemini-3.5-flash-lite"];

  for (const model of models) {
    try {
      const resp = await fetch("https://generativelanguage.googleapis.com/v1/interactions", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "x-goog-api-key": apiKey,
          "Api-Revision": "2026-05-20",
        },
        body: JSON.stringify({
          model,
          system_instruction: systemInstruction,
          input: `Avalie cada vaga abaixo para o perfil do candidato e devolva JSON válido:\n${JSON.stringify(payloadForPrompt)}`,
          response_format: {
            type: "text",
            mime_type: "application/json",
            schema,
          },
          store: false,
        }),
        signal: AbortSignal.timeout(20000),
      });

      if (!resp.ok) continue;
      const data = await resp.json();
      let rawText = data?.output_text || "";
      if (!rawText && Array.isArray(data?.steps)) {
        const lastModel = [...data.steps].reverse().find((s) => s.type === "model_output");
        rawText = (lastModel?.content || []).filter((c) => c.type === "text").map((c) => c.text).join("");
      }
      const parsed = JSON.parse(rawText);
      const byId = new Map((parsed?.evaluations || []).map((e) => [e.job_id, e]));

      for (const item of rankedItems) {
        const ev = byId.get(item.job.id);
        item.analysis = ev ? groundAnalysis(ev, item, profile, model) : deterministicFallback(item, profile);
      }
      return { mode: "gemini", model };
    } catch {
      // Try next fallback model
    }
  }

  for (const item of rankedItems) item.analysis = deterministicFallback(item, profile);
  return { mode: "deterministic-fallback", model: "deterministic-fallback" };
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    if (url.pathname === "/api/health") {
      return jsonResponse({
        status: "ok",
        service: "job-radar-ai-edge",
        gemini_configured: Boolean(env.GEMINI_API_KEY),
        primary_model: env.GEMINI_MODEL || "gemini-4-hydrogen",
        timestamp: new Date().toISOString(),
      });
    }

    if (url.pathname === "/api/search" && request.method === "POST") {
      const started = Date.now();
      let body;
      try {
        body = await request.json();
      } catch {
        return jsonResponse({ error: "Payload JSON inválido." }, 400);
      }

      const keywords = String(body?.keywords || "").trim();
      if (keywords.length < 2) {
        return jsonResponse({ error: "Informe pelo menos 2 caracteres em keywords." }, 400);
      }

      const profile = {
        targetRole: String(body?.profile?.targetRole || "Engenharia de IA").trim(),
        skills: Array.isArray(body?.profile?.skills)
          ? body.profile.skills.map((s) => String(s).trim()).filter(Boolean)
          : String(body?.profile?.skills || "")
              .split(",")
              .map((s) => s.trim())
              .filter(Boolean),
        seniority: String(body?.profile?.seniority || "qualquer"),
        remoteOnly: body?.profile?.remoteOnly !== false,
        notes: String(body?.profile?.notes || "").slice(0, 500),
      };

      const limit = Math.max(1, Math.min(25, Number(body?.limit || 10)));
      const useAi = body?.useAi !== false;
      const aiTopN = Math.max(1, Math.min(8, Number(body?.aiTopN || 5)));

      const primaryTag = (keywords.replace(/[^a-zA-Z0-9+-]+/g, " ").trim().split(/\s+/)[0] || "python").toLowerCase();

      const [remotiveRes, jobicyRes, arbeitnowRes] = await Promise.all([
        fetchSource(
          "remotive",
          `https://remotive.com/api/remote-jobs?search=${encodeURIComponent(keywords)}&limit=30`,
          normalizeRemotive
        ),
        fetchSource(
          "jobicy",
          `https://jobicy.com/api/v2/remote-jobs?count=25&tag=${encodeURIComponent(primaryTag)}`,
          normalizeJobicy
        ),
        fetchSource("arbeitnow", "https://www.arbeitnow.com/api/job-board-api", normalizeArbeitnow),
      ]);

      const rawJobs = [...remotiveRes.jobs, ...jobicyRes.jobs, ...arbeitnowRes.jobs];
      const uniqueJobs = deduplicateJobs(rawJobs);
      const ranked = rankHybrid(uniqueJobs, keywords, profile, limit);

      let analysisMode = "ranking-only";
      let modelUsed = "none";
      if (useAi && ranked.length > 0) {
        const headerKey = request.headers.get("X-Gemini-Api-Key") || "";
        const aiOut = await analyzeWithGemini(ranked.slice(0, aiTopN), profile, env, headerKey);
        analysisMode = aiOut.mode;
        modelUsed = aiOut.model;
      }

      return jsonResponse({
        keywords,
        total_fetched: rawJobs.length,
        total_deduplicated: uniqueJobs.length,
        analysis_mode: analysisMode,
        model_used: modelUsed,
        latency_ms: Date.now() - started,
        sources: [remotiveRes.telemetry, jobicyRes.telemetry, arbeitnowRes.telemetry],
        results: ranked,
        created_at: new Date().toISOString(),
      });
    }

    if (env.ASSETS) {
      return env.ASSETS.fetch(request);
    }
    return new Response("Not Found", { status: 404 });
  },
};
