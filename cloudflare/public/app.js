const PRESETS = {
  "ai-intern": {
    keywords: "AI Engineer Python",
    targetRole: "Estágio em Engenharia de IA",
    skills: "python, sql, docker, pytest, fastapi, rag, mcp, llm, git",
    seniority: "qualquer",
  },
  "python-backend": {
    keywords: "Python Backend FastAPI",
    targetRole: "Desenvolvedor Backend Python",
    skills: "python, fastapi, postgresql, docker, pytest, rest, webhooks, git",
    seniority: "junior",
  },
  "data-sql": {
    keywords: "Data Engineer Python SQL",
    targetRole: "Engenharia de Dados e Automação",
    skills: "python, sql, sqlite, etl, pandas, api, docker, github actions",
    seniority: "qualquer",
  },
};

const form = document.getElementById("searchForm");
const submitBtn = document.getElementById("submitBtn");
const healthBadge = document.getElementById("healthBadge");
const telemetryBar = document.getElementById("telemetryBar");
const emptyState = document.getElementById("emptyState");
const errorBanner = document.getElementById("errorBanner");
const resultsList = document.getElementById("resultsList");

function esc(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

async function checkHealth() {
  try {
    const res = await fetch("/api/health");
    const data = await res.json();
    healthBadge.classList.add("ok");
    healthBadge.textContent = data.gemini_configured
      ? `Edge ativo · Gemini (${data.primary_model})`
      : "Edge ativo · Modo determinístico / chave opcional";
  } catch {
    healthBadge.textContent = "Edge indisponível";
  }
}

document.querySelectorAll(".preset-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    const p = PRESETS[btn.dataset.preset];
    if (!p) return;
    document.getElementById("keywords").value = p.keywords;
    document.getElementById("targetRole").value = p.targetRole;
    document.getElementById("skills").value = p.skills;
    document.getElementById("seniority").value = p.seniority;
  });
});

function renderResults(data) {
  emptyState.classList.add("hidden");
  telemetryBar.classList.remove("hidden");
  document.getElementById("mFetched").textContent = String(data.total_fetched);
  document.getElementById("mUnique").textContent = String(data.total_deduplicated);
  document.getElementById("mMode").textContent =
    data.analysis_mode === "gemini" ? `Gemini (${data.model_used})` : data.analysis_mode;
  document.getElementById("mLatency").textContent = `${data.latency_ms} ms`;

  const sourcePills = document.getElementById("sourcePills");
  sourcePills.innerHTML = (data.sources || [])
    .map(
      (s) =>
        `<span class="source-pill ${s.status === "ok" ? "ok" : "fail"}">${esc(s.source)}: ${
          s.status === "ok" ? `${s.fetched_count} (${s.latency_ms}ms)` : esc(s.status)
        }</span>`
    )
    .join("");

  if (!data.results || data.results.length === 0) {
    resultsList.innerHTML =
      '<div class="empty-state"><h2>Nenhuma vaga encontrada</h2><p>Tente palavras-chave mais amplas em inglês ou português (ex.: Python, AI, Backend, Data).</p></div>';
    return;
  }

  resultsList.innerHTML = data.results
    .map((item) => {
      const j = item.job;
      const a = item.analysis;
      const fitClass = a ? (a.fit_score >= 75 ? "fit-high" : a.fit_score >= 55 ? "fit-mid" : "fit-low") : "fit-mid";
      const fitLabel = a ? `Fit ${a.fit_score}%` : `RRF ${item.rrf_score.toFixed(4)}`;

      const aiHtml = a
        ? `
          <div class="ai-brief">
            <p>${esc(a.personalized_summary)}</p>
            <div class="chips">
              ${(a.matched_skills || []).map((s) => `<span class="chip chip-match">+ ${esc(s)}</span>`).join("")}
              ${(a.missing_skills || []).map((s) => `<span class="chip chip-gap">Estudar: ${esc(s)}</span>`).join("")}
            </div>
            <ul class="recs">
              ${(a.recommendations || []).map((r) => `<li>${esc(r)}</li>`).join("")}
            </ul>
          </div>
        `
        : "";

      return `
        <article class="job-card">
          <div class="job-top">
            <div>
              <h2 class="job-title">
                <a href="${esc(j.url)}" target="_blank" rel="noopener noreferrer">${esc(j.title)}</a>
              </h2>
              <div class="job-meta">
                <span><strong>${esc(j.company)}</strong></span>
                <span>${esc(j.location)}</span>
                <span>Fonte: ${esc(j.source)}</span>
                ${j.salary ? `<span>${esc(j.salary)}</span>` : ""}
              </div>
            </div>
            <div class="score-box">
              <span class="fit-score ${fitClass}">${esc(fitLabel)}</span>
              <span class="rank-sub">BM25 ${item.bm25_score.toFixed(2)} · RRF ${item.rrf_score.toFixed(4)}</span>
            </div>
          </div>
          ${aiHtml}
          <div class="card-footer">
            <span>Modelo: ${esc(a ? a.model_used : "ranking-híbrido")}</span>
            <a class="apply-link" href="${esc(j.url)}" target="_blank" rel="noopener noreferrer">Abrir vaga original</a>
          </div>
        </article>
      `;
    })
    .join("");
}

form.addEventListener("submit", async (evt) => {
  evt.preventDefault();
  errorBanner.classList.add("hidden");
  submitBtn.disabled = true;
  submitBtn.textContent = "Consultando APIs e ranqueando...";

  try {
    const headers = { "Content-Type": "application/json" };
    const customKey = document.getElementById("customGeminiKey").value.trim();
    if (customKey) headers["X-Gemini-Api-Key"] = customKey;

    const payload = {
      keywords: document.getElementById("keywords").value.trim(),
      limit: Number(document.getElementById("limit").value),
      useAi: document.getElementById("useAi").checked,
      aiTopN: 5,
      profile: {
        targetRole: document.getElementById("targetRole").value.trim(),
        skills: document
          .getElementById("skills")
          .value.split(",")
          .map((s) => s.trim())
          .filter(Boolean),
        seniority: document.getElementById("seniority").value,
        remoteOnly: document.getElementById("remoteOnly").checked,
      },
    };

    const res = await fetch("/api/search", {
      method: "POST",
      headers,
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `Falha HTTP ${res.status}`);
    renderResults(data);
  } catch (err) {
    errorBanner.textContent = `Não foi possível concluir a busca: ${err.message}. Tente novamente em alguns segundos.`;
    errorBanner.classList.remove("hidden");
  } finally {
    submitBtn.disabled = false;
    submitBtn.textContent = "Buscar e analisar vagas";
  }
});

checkHealth();
