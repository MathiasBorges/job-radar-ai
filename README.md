# Job Radar AI — Busca Inteligente de Vagas na Web com BM25+RRF, Gemini API e Cloudflare Workers

![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![Cloudflare Workers](https://img.shields.io/badge/Deploy-Cloudflare%20Workers-F38020?logo=cloudflare&logoColor=white)
![Gemini Interactions API](https://img.shields.io/badge/AI-Gemini%204%20Hydrogen-4285F4?logo=google&logoColor=white)
![CI](https://github.com/MathiasBorges/job-radar-ai/actions/workflows/ci.yml/badge.svg)

> **Deploy ao vivo (sem hibernação — Cloudflare Workers + Static Assets):** [https://job-radar-ai.mathiasbm377.workers.dev](https://job-radar-ai.mathiasbm377.workers.dev)

---

## 1. O que é este projeto?

O **Job Radar AI** é uma plataforma e automação completa para **descoberta, ranqueamento híbrido e análise personalizada de vagas de tecnologia na web por palavras-chave**.

Diferente de agregadores genéricos que apenas listam links sem contexto, o sistema executa um pipeline auditável em duas camadas:
1. **Coleta multi-fonte + Ranqueamento Híbrido Determinístico (BM25 + RRF):** consulta simultaneamente APIs públicas oficiais de vagas (**Remotive**, **Jobicy** e **Arbeitnow**), normaliza os dados, remove duplicatas entre portais e combina pontuação léxica **BM25** (com expansão controlada de sinônimos PT/EN) com cobertura de habilidades do candidato via **Reciprocal Rank Fusion (RRF)**.
2. **Análise Personalizada com Gemini API + Travas Determinísticas:** envia apenas as vagas mais relevantes para a **Gemini Interactions API** (`gemini-4-hydrogen` com fallback automático para `gemini-3.5-flash-lite`) solicitando saída JSON estrita por schema — e valida deterministicamente o resultado pós-LLM para impedir notas fora de `[0, 100]` ou habilidades inventadas que não existam na vaga nem no perfil do candidato.

---

## 2. Qual problema ele resolve?

- **Dispersão de vagas em múltiplos portais:** evita abrir dezenas de abas para filtrar oportunidades remotas de Engenharia de IA, Python e Dados.
- **Ruído em buscas por palavra-chave simples:** a fusão **BM25 + RRF** + expansão bilíngue (ex.: buscar `"estágio ia"` encontra `"AI Engineer Intern"`) prioriza vagas realmente aderentes ao perfil.
- **Alucinação em recomendações por IA:** travas determinísticas pós-geração garantem que a IA nunca invente requisitos ou habilidades ausentes nos dados reais da vaga, além de oferecer **fallback determinístico offline** quando `GEMINI_API_KEY` não está configurada ou quando há indisponibilidade temporária.
- **Indisponibilidade de servidores gratuitos:** a interface web e a API Edge rodam na **Cloudflare Workers**, com resposta imediata e zero hibernação (*cold sleep*).

---

## 3. Destaques de Engenharia

- **Busca híbrida auditável (BM25 + RRF):** transparência total de `bm25_score`, `skill_score`, `rrf_score` e termos casados por vaga.
- **Uso crítico de IA (Guardrails determinísticos):** validação de saída via **Pydantic v2** + checagem de aterramento (*grounding*) de `matched_skills` contra o corpus da vaga/perfil + notas de auditoria em `guardrail_notes`.
- **Resiliência de rede:** isolamento de falhas e timeouts por provedor (se uma API pública falhar ou der timeout, as demais continuam respondendo e a telemetria registra exatamente o status de cada fonte).
- **Webhooks seguros e idempotentes:** endpoint `POST /webhooks/job-alert` com verificação em tempo constante de assinatura **HMAC-SHA256** (`X-Signature-256`) e controle de idempotência (`X-Idempotency-Key`) persistido em **SQLite**.
- **Observabilidade:** **logs estruturados em JSON** (`timestamp`, `correlation_id`, `event`, `latency_ms`, `source`).
- **Evals determinísticos de regressão em `pytest`:** testes automatizados validando `Recall@2`, expansão de sinônimos, bloqueio de alucinação, fallback offline, timeouts e segurança de webhook — rodando 100% offline no GitHub Actions CI.

---

## 4. Arquitetura do Sistema

```mermaid
flowchart LR
    U[Usuário / Recrutador] --> UI[Cloudflare Static Assets<br/>Interface Web]
    UI -->|POST /api/search| W[Cloudflare Worker<br/>Edge API]
    CLI[Python CLI / FastAPI / Webhook HMAC] --> S[SQLite<br/>Histórico & Idempotência]

    W --> P1[Remotive Public API]
    W --> P2[Jobicy Public API]
    W --> P3[Arbeitnow Public API]
    CLI --> P1
    CLI --> P2
    CLI --> P3

    P1 & P2 & P3 --> D[Deduplicação +<br/>Busca Híbrida BM25 + RRF]
    D --> G{GEMINI_API_KEY<br/>configurada?}
    G -->|Sim| LLM[Gemini Interactions API<br/>gemini-4-hydrogen / 3.5-flash-lite]
    G -->|Não / Erro| FB[Analisador Determinístico<br/>Fallback Offline]
    LLM --> GR[Travas Determinísticas<br/>Pydantic + Grounding de Skills]
    FB --> GR
    GR --> LOG[Logs Estruturados JSON<br/>& Resposta Auditável]
```

---

## 5. Stack Tecnológica

| Camada | Tecnologias |
| :--- | :--- |
| **Edge Web & API (Produção)** | Cloudflare Workers, Static Assets, JavaScript ES Modules, HTML5/CSS3 |
| **Backend, CLI & Automação** | Python 3.11+, FastAPI, Uvicorn, Pydantic v2, `httpx`, `python-dotenv` |
| **Inteligência Artificial** | Google Gemini Interactions API (`google-genai` >= 3.8, `gemini-4-hydrogen`, `gemini-3.5-flash-lite`) + Fallback determinístico |
| **Busca & Ranqueamento** | BM25 (Okapi), Reciprocal Rank Fusion (RRF), expansão de sinônimos e deduplicação SHA-256 |
| **Banco de Dados** | SQLite (tabelas `search_runs`, `jobs_catalog`, `run_results`, `webhook_deliveries`) |
| **Testes, CI & Container** | `pytest`, FastAPI `TestClient`, `httpx.MockTransport`, Docker, GitHub Actions |

---

## 6. Estrutura de Pastas

```text
job-radar-ai/
├── .github/workflows/ci.yml        # Pipeline CI executando pytest em push/PR
├── cloudflare/                     # Aplicação Edge publicada na Cloudflare
│   ├── public/
│   │   ├── index.html              # Interface interativa de busca e análise
│   │   ├── styles.css              # Design system responsivo
│   │   └── app.js                  # Integração com /api/search e telemetria
│   ├── src/worker.js               # Worker: coleta paralela, BM25+RRF, Gemini API e guardrails
│   ├── package.json
│   └── wrangler.jsonc              # Configuração Cloudflare Workers + Assets
├── src/job_radar/                  # Pacote Python principal
│   ├── schemas.py                  # Contratos Pydantic v2
│   ├── sources.py                  # Coletores resilientes (Remotive, Jobicy, Arbeitnow)
│   ├── ranking.py                  # BM25 + Skill Scoring + RRF + deduplicação
│   ├── analyzer.py                 # Gemini Interactions API + travas anti-alucinação + fallback
│   ├── storage.py                  # Camada SQLite (execuções, vagas e idempotência)
│   ├── api.py                      # API REST FastAPI + receptor de Webhook HMAC-SHA256
│   ├── cli.py                      # Automação em linha de comando
│   └── logging_utils.py            # Logger estruturado em JSON
├── tests/                          # Testes unitários, contrato, falhas e evals de regressão
│   ├── test_ranking_evals.py
│   ├── test_analyzer_guardrails.py
│   ├── test_sources_and_storage.py
│   └── test_api_and_webhooks.py
├── Dockerfile                      # Container reproduzível (usuário não-root + healthcheck)
├── pyproject.toml
├── requirements.txt
└── .env.example
```

---

## 7. Como Executar Localmente (Passo a Passo)

### Pré-requisitos
- **Python 3.11+**
- **Node.js 20+** *(opcional — apenas se quiser rodar/publicar o Cloudflare Worker localmente)*
- **Docker** *(opcional — para execução containerizada)*

### 7.1 Clonagem e Ambiente Virtual

**Windows (PowerShell):**
```powershell
git clone https://github.com/MathiasBorges/job-radar-ai.git
cd job-radar-ai
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pip install -e . --no-deps
Copy-Item .env.example .env
```

**Linux / macOS (Bash/Zsh):**
```bash
git clone https://github.com/MathiasBorges/job-radar-ai.git
cd job-radar-ai
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install -e . --no-deps
cp .env.example .env
```

### 7.2 Configuração do `.env`
Edite o arquivo `.env` criado a partir do `.env.example`:
- `GEMINI_API_KEY`: opcional. Com chave válida do Google AI Studio, o sistema usa `gemini-4-hydrogen` (com fallback para `gemini-3.5-flash-lite`). Sem chave, roda automaticamente em modo `deterministic-fallback`.
- `WEBHOOK_SECRET`: segredo aleatório usado para assinar/validar requisições no endpoint `/webhooks/job-alert`.

### 7.3 Executar via CLI (Automação direta)
```bash
python -m job_radar search "AI Engineer Python" --role "Estágio Engenharia de IA" --skills "python,sql,docker,mcp,rag,pytest" --limit 8 --export out/vagas.json
```

### 7.4 Executar API REST + Receptor de Webhooks (FastAPI)
```bash
uvicorn job_radar.api:app --reload --port 8000
```
- Healthcheck: `http://127.0.0.1:8000/health`
- Documentação Swagger/OpenAPI: `http://127.0.0.1:8000/docs`

### 7.5 Executar via Docker
```bash
docker build -t job-radar-ai .
docker run --rm -p 8000:8000 --env-file .env job-radar-ai
```

### 7.6 Deploy na Cloudflare Workers (com Gemini API Secret)
```bash
cd cloudflare
npx wrangler secret put GEMINI_API_KEY
npx wrangler deploy
```

---

## 8. Como Rodar os Testes e Evals de Regressão

Todos os testes rodam **100% offline** (usando `httpx.MockTransport`, cliente Gemini mockado e SQLite temporário), sem consumir créditos de API:

```bash
pytest -v
```

Saída esperada:
```text
tests/test_analyzer_guardrails.py::test_guardrail_clamps_out_of_range_score_and_strips_hallucinated_skills PASSED
tests/test_analyzer_guardrails.py::test_analyze_with_mocked_gemini_interactions_client PASSED
tests/test_analyzer_guardrails.py::test_analyze_falls_back_deterministically_on_gemini_failure PASSED
tests/test_api_and_webhooks.py::test_search_and_history_endpoints PASSED
tests/test_api_and_webhooks.py::test_webhook_hmac_validation_and_idempotency PASSED
tests/test_ranking_evals.py::test_deduplicate_jobs_removes_cross_source_duplicates PASSED
tests/test_ranking_evals.py::test_eval_hybrid_ranking_recall_at_2_for_ai_intern_profile PASSED
tests/test_ranking_evals.py::test_eval_synonym_expansion_matches_portuguese_query_to_english_listing PASSED
tests/test_sources_and_storage.py::test_fetch_public_jobs_isolates_timeouts_and_http_errors PASSED
tests/test_sources_and_storage.py::test_sqlite_storage_persists_runs_and_idempotency PASSED
```

---

## 9. Exemplos Práticos de Uso

### Requisição REST (`POST /api/search`)
```json
{
  "keywords": "AI Engineer Python",
  "limit": 5,
  "use_ai": true,
  "profile": {
    "target_role": "Estágio em Engenharia de IA",
    "skills": ["python", "mcp", "rag", "pytest", "sql", "docker"],
    "seniority": "estagio",
    "remote_only": true
  }
}
```

### Payload de Webhook Assinado (`POST /webhooks/job-alert`)
Cabeçalhos obrigatórios:
- `X-Signature-256: sha256=<hmac_hex_do_corpo>`
- `X-Idempotency-Key: alert-2026-12-18-001`

```json
{
  "event_type": "job_alert.trigger",
  "keywords": "Python LLM RAG",
  "limit": 5,
  "use_ai": true,
  "callback_label": "daily-digest",
  "profile": {
    "target_role": "Engenharia de IA",
    "skills": ["python", "fastapi", "sqlite", "docker"]
  }
}
```

### Exemplo de Log Estruturado em JSON
```json
{"timestamp":"2026-12-18T15:30:00.128412+00:00","level":"INFO","logger":"job_radar.api","message":"search_completed","event":"search_completed","correlation_id":"wh_alert-20","run_id":"run_84f1e20c9a12","keywords":"Python LLM RAG","total_fetched":84,"returned":5,"analysis_mode":"gemini","latency_ms":1420}
```

---

## 10. Segurança e Privacidade de Dados

- O projeto consome exclusivamente **APIs públicas abertas de vagas** (Remotive, Jobicy e Arbeitnow) e **fixtures sintéticas** na suíte de testes.
- Nenhuma credencial, token ou chave de API é versionada no repositório. Em produção na Cloudflare, `GEMINI_API_KEY` é armazenada exclusivamente como **Cloudflare Worker Secret** (e chaves opcionais enviadas pelo usuário na interface trafegam apenas em cabeçalho efêmero HTTPS, sem persistência).
