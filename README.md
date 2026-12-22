<div align="center">

<img src="docs/assets/brand/wosol-logo.jpg" alt="Wosol AI Logo" width="220" />

# Wosol AI | وصول — Sovereign Enterprise AI Platform

**Secure, source-grounded internal document intelligence for organizations — with pre-retrieval ACL isolation, real-time numeric guardrails, human-in-the-loop approvals, and tamper-evident hash-chained auditing.**

<p>
  <a href="README.md"><strong>English</strong></a>
  &nbsp;·&nbsp;
  <a href="README.ar.md">العربية</a>
</p>

<p>
  <a href="https://github.com/ahmedzogly/Wosol-ai-platform/actions/workflows/ci.yml">
    <img src="https://github.com/ahmedzogly/Wosol-ai-platform/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI" />
  </a>
  <a href="LICENSE">
    <img src="https://img.shields.io/badge/License-Source--Available_Evaluation-0EA5E9?style=flat-square" alt="License" />
  </a>
  <img src="https://img.shields.io/badge/Air--Gapped-Ready-10B981?style=flat-square&logo=shield&logoColor=white" alt="Air-Gapped Ready" />
  <img src="https://img.shields.io/badge/ACL-Pre--Retrieval_Enforced-0284C7?style=flat-square&logo=lock&logoColor=white" alt="Pre-Retrieval ACL" />
  <img src="https://img.shields.io/badge/Audit-SHA--256_Hash_Chain-6366F1?style=flat-square&logo=checkmarx&logoColor=white" alt="Hash-Chained Audit" />
  <img src="https://img.shields.io/badge/UI-Arabic_%26_English_(RTL%2FLTR)-14B8A6?style=flat-square" alt="Bilingual RTL/LTR" />
</p>

<p>
  <img src="https://img.shields.io/badge/Python-3.12-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.12" />
  <img src="https://img.shields.io/badge/FastAPI-009688?style=for-the-badge&logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/PostgreSQL_16-pgvector-4169E1?style=for-the-badge&logo=postgresql&logoColor=white" alt="PostgreSQL 16 + pgvector" />
  <img src="https://img.shields.io/badge/Redis-7-DC382D?style=for-the-badge&logo=redis&logoColor=white" alt="Redis 7" />
  <img src="https://img.shields.io/badge/TypeScript-3178C6?style=for-the-badge&logo=typescript&logoColor=white" alt="TypeScript" />
  <img src="https://img.shields.io/badge/Vite-646CFF?style=for-the-badge&logo=vite&logoColor=white" alt="Vite" />
  <img src="https://img.shields.io/badge/Docker-Compose-2496ED?style=for-the-badge&logo=docker&logoColor=white" alt="Docker Compose" />
  <img src="https://img.shields.io/badge/Nginx-TLS_1.3-009639?style=for-the-badge&logo=nginx&logoColor=white" alt="Nginx TLS 1.3" />
  <img src="https://img.shields.io/badge/Keycloak-OIDC-4D4D4D?style=for-the-badge&logo=keycloak&logoColor=white" alt="Keycloak OIDC" />
</p>

<br />

<img src="docs/assets/brand/wosol-hero-banner.jpg" alt="Wosol AI Architecture and Guardrails Banner" width="100%" />

<br />

<p>
  <a href="#key-capabilities">Capabilities</a>
  &nbsp;·&nbsp;
  <a href="#product-screenshots">Screenshots</a>
  &nbsp;·&nbsp;
  <a href="#architecture--deployment-profiles">Architecture</a>
  &nbsp;·&nbsp;
  <a href="#repository-structure">Structure</a>
  &nbsp;·&nbsp;
  <a href="#quickstart--verification">Quickstart</a>
  &nbsp;·&nbsp;
  <a href="#operations--security-documentation">Docs</a>
</p>

</div>

---

**Wosol AI (وصول)** is a sovereign enterprise AI platform that enables teams and departments to query internal documents and data safely, receiving cited answers backed by strict tenant and department isolation, deterministic numeric verification, human approval workflows for sensitive actions, and a tamper-evident audit ledger.

All model traffic flows through an `OpenAI-Compatible` gateway with zero vendor lock-in — supporting sovereign external providers or fully self-hosted local inference (`vLLM`).

---

## Key Capabilities

| Area | What Wosol AI Delivers |
| :--- | :--- |
| **Multilingual Hybrid RAG & Local OCR** | Combines dense vector search (`pgvector`, `768` dimensions) with lexical search and Arabic normalization across Arabic and English queries. Ingests `PDF`, `DOCX`, `XLSX`, `XLS`, `CSV`, `TSV`, `TXT`, and `MD` with page/section attribution, local OCR (`Tesseract ara+eng` on CPU by default or `PaddleOCR` on GPU), and optional reranking. |
| **Strict Isolation & Document Governance** | Enforces `Pre-Retrieval ACL` inside PostgreSQL queries by tenant, department, and role before any chunk reaches a model. Supports effective dates, document lifecycle actions (reindex, archive, delete), and full content isolation for the `auditor` role. |
| **Numeric Integrity & Deterministic Agents** | `NumberGateStream` and `NumericVerifier` validate numbers live during `SSE` streaming and block ungrounded figures. Includes a deterministic calculator, tenant-isolated read-only `SQL` tool, `PII` redaction, and a zero-cost `DOC_INVENTORY` path supporting Arabic, English, and colloquial inventory queries. |
| **Governance, Auditing & Budgets** | Atomic Human-in-the-Loop (`HITL`) approval workflow synchronized via `Redis Pub/Sub`, cryptographic `Hash Chain` audit logging verified via `GET /v1/audit/verify`, atomic `TTL` budget reservations, shared tenant rate limiting, per-task model routing, `AES-256-GCM` provider-key encryption, `SSRF` protection, `KEK` rotation, and configurable `CHAT_TIMEOUT_S` with pre-token `HTTP 429` retry. |
| **Bilingual UI, Admin & Offline Export** | Responsive Arabic/English (`RTL/LTR`) workspace with Dark and Light themes, persistent chat history, live `SSE` streaming, approved sources drawer, document management, Admin Dashboard (providers, routing, budget gauges, audit verification), and offline `PDF` (`WeasyPrint` with Arabic shaping) and `Excel` (`.xlsx`) exports. |

---

## Product Screenshots

### Core Workspace & Cross-Lingual Verification

| Cross-Lingual Grounded Q&A (Dark Mode) | Grounded Arabic Q&A & Structured Summary |
| :---: | :---: |
| <img src="docs/assets/screenshots/01-workspace-crosslingual-dark.jpg" alt="Cross-lingual English to Arabic grounded Q&A workspace" width="100%" /><br /><sub>English query answered in cited Arabic with verified sources and HITL sidebar</sub> | <img src="docs/assets/screenshots/03-grounded-arabic-qa-dark.jpg" alt="Grounded Arabic Q&A with structured summary" width="100%" /><br /><sub>Numerically verified streaming response with model, cost, and citation chips</sub> |

### Numeric Honesty, Auto-OCR & Role Isolation

| Numeric Honesty — Refuses to Guess | Document Upload & Auto-OCR Quality Alerts |
| :---: | :---: |
| <img src="docs/assets/screenshots/06-numeric-honesty-dark.jpg" alt="Refuses to invent missing overall metrics" width="100%" /><br /><sub>Explicitly distinguishes available sector figures from missing headline metrics</sub> | <img src="docs/assets/screenshots/04-chat-ocr-upload-dark.jpg" alt="Chat and auto-OCR PDF upload warning" width="100%" /><br /><sub>Detects damaged Arabic PDF text layers and automatically re-reads via local OCR</sub> |

### Admin Dashboard (Light Mode) & Lifecycle Controls

| Admin Dashboard, Budget & Providers (Light Mode) | Document Lifecycle, Verified Sources & HITL |
| :---: | :---: |
| <img src="docs/assets/screenshots/08-admin-dashboard-light.png" alt="Admin dashboard and AI providers in light mode" width="100%" /><br /><sub>Monthly budget meter, KPI cards, and sovereignty-tiered AI provider management</sub> | <img src="docs/assets/screenshots/07-documents-and-sources-dark.png" alt="Document lifecycle controls and verified sources" width="100%" /><br /><sub>Reindex, archive, and delete controls with ACL-tagged source cards</sub> |

<details>
<summary><strong>More Screenshots (Role Picker &amp; Document Upload Form)</strong></summary>
<br />

| RBAC Role Picker (Local Demo Mode) | Document Upload &amp; Conversation History |
| :---: | :---: |
| <img src="docs/assets/screenshots/02-rbac-role-picker-dark.jpg" alt="RBAC role picker dropdown" width="100%" /><br /><sub>Department-scoped roles: HR, Finance, Legal, Tenant Admin, and Auditor</sub> | <img src="docs/assets/screenshots/05-document-upload-dark.jpg" alt="Document upload form with department ACL tags" width="100%" /><br /><sub>Mandatory department ACL selection, effective date, and persistent chat history</sub> |

</details>

---

## Architecture & Deployment Profiles

Wosol AI runs on `FastAPI`, `PostgreSQL 16` (`pgvector`), `Redis 7`, and a `TypeScript + Vite` frontend inside a closed Docker internal network (`internal: true`) with zero external egress by default.

| Profile (`--profile`) | Services | Networks | Use Case |
| :--- | :--- | :--- | :--- |
| `sovereign-lite` | `postgres`, `redis`, `api`, `frontend` | `internal` | Lightweight CPU-only deployment (`4` services) |
| `enterprise-full` | `postgres`, `redis`, `keycloak`, `langfuse`, `api`, `frontend`, `nginx` | `internal` for all + `edge` strictly for `nginx` | Full enterprise deployment with `TLS 1.3`, `OIDC`, and `Langfuse` tracing (`7` services) |
| `gpu-local` | `postgres`, `redis`, `api`, `frontend`, `vllm`, `ocr-local`, `reranker-local` | `internal` | Fully local GPU-isolated inference, OCR, and reranking (`7` services) |

### Compose Files
- [`docker-compose.yml`](docker-compose.yml): Base definition for all three profiles and the isolated internal network.
- [`docker-compose.egress.yml`](docker-compose.egress.yml): Opt-in overlay for `restricted` / `egypt_sovereign` deployments using a firewall-managed external network (`EGRESS_NETWORK_NAME`).
- [`docker-compose.local.yml`](docker-compose.local.yml): Local overlay publishing `api` and `frontend` ports strictly on loopback (`127.0.0.1:8420` and `127.0.0.1:8080`).

---

## Repository Structure

```text
sovereign-ai-platform/
├── backend/
│   ├── app.py                 # FastAPI app, SSE streaming, conversations, export, RBAC
│   ├── pg_state.py            # PostgreSQL repository wiring and migrations
│   ├── security_boot.py       # Fail-fast startup security guard and secret scrubbing
│   ├── agents/                # Deterministic planner, DOC_INVENTORY, PII, HITL, PDF/Excel export
│   ├── audit/                 # Hash-chain audit engine
│   ├── auth/                  # OIDC/JWT validation and explicit demo auth mode
│   ├── common/                # Redis client, Pub/Sub state sync, shared tenant rate limiter
│   ├── db/                    # Audit, Budget, HITL, Conversations, and Providers repositories
│   ├── gateway/               # OpenAI-compatible gateway, AES-256-GCM, SSRF, timeouts, retry
│   ├── rag/                   # Arabic normalization, Pre-Retrieval ACL, OCR, chunker, reranker, pgvector
│   ├── verification/          # NumberGateStream and NumericVerifier
│   └── tests/                 # Unit, security, integration, and E2E test suites
├── frontend/                  # TypeScript + Vite UI (RTL/LTR, Dark/Light themes, Admin Dashboard)
├── contracts/                 # Frozen reference contracts (openapi.yaml, db_schema.sql)
├── infra/
│   ├── .env.example           # Safe environment variable template (infra/.env is gitignored)
│   ├── keycloak/              # Realm configs (realm-prod.json default, realm-dev.json dev only)
│   ├── migrations/            # Idempotent sequential migrations 001..010
│   ├── nginx/nginx.conf       # TLS 1.3 edge gateway, security headers, rate limits
│   └── postgres/              # Enterprise database initialization scripts
├── security/                  # Sovereignty controls (GUARDRAILS.md, zero_egress.py)
├── scripts/                   # Validation & ops tools (validate_compose, check_repo_hygiene, rotate_kek, gen_dev_certs, build_release_archive)
└── docs/                      # Operations guides, security references, brand assets & screenshots
```

---

## Quickstart & Verification

> **`infra/.env` is the single Compose environment file and is excluded from Git.** Always start by copying [`infra/.env.example`](infra/.env.example) and populating values locally.

### 1) Prepare Environment & Validate Structure
```bash
cp infra/.env.example infra/.env
chmod 600 infra/.env   # Set passwords and PROVIDER_KEY_ENC_KEY locally

# Optional: generate self-signed TLS certs for local enterprise-full testing
sh scripts/gen_dev_certs.sh

# Validate Compose topology and repository hygiene
python scripts/validate_compose.py
python scripts/check_repo_hygiene.py
```

### 2) Launch the Platform
```bash
# sovereign-lite (CPU-only, isolated inside internal network)
docker compose --env-file infra/.env --profile sovereign-lite up -d --build

# sovereign-lite with local loopback ports (127.0.0.1:8420 and 127.0.0.1:8080)
docker compose --env-file infra/.env \
  -f docker-compose.yml -f docker-compose.local.yml \
  --profile sovereign-lite up -d --build

# enterprise-full (Keycloak + Langfuse + Nginx TLS 1.3)
DEPLOYMENT_PROFILE=enterprise-full APP_ENV=production \
  docker compose --env-file infra/.env --profile enterprise-full up -d --build

# Restricted egress (requires an external firewall-governed network on TCP/443)
EGRESS_MODE=restricted docker compose --env-file infra/.env \
  -f docker-compose.yml -f docker-compose.egress.yml \
  --profile enterprise-full up -d --build

# gpu-local (requires local model weights inside ./models)
docker compose --env-file infra/.env --profile gpu-local up -d
```

> **Local Demo vs. Production Separation:**
> - **Local Demo Mode (development only):** Uses `DEMO_AUTH_ENABLED=true` with explicit `x-demo-user` request headers.
> - **Production Deployment:** Requires `APP_ENV=production`, `DEMO_AUTH_ENABLED=false`, and `OIDC` authentication backed by `KEYCLOAK_REALM_FILE=realm-prod.json`.

### 3) Verify Live Health
When running locally with `-f docker-compose.local.yml` (`127.0.0.1:8420` and `127.0.0.1:8080`):
```bash
# API health check
curl -sf http://127.0.0.1:8420/healthz

# Frontend availability
curl -sfI http://127.0.0.1:8080/

# Audit hash-chain integrity (x-demo-user in local demo mode, or a valid Bearer token in production)
curl -sf -H "x-demo-user: auditor" http://127.0.0.1:8420/v1/audit/verify
```

### 4) Build Frontend & Run Isolated Offline Tests
```bash
# Typecheck and build frontend
cd frontend && npm ci && npm run build

# Build the API image first before running the isolated Docker pytest suite
docker compose --env-file infra/.env --profile sovereign-lite build api

# Run offline tests with zero network access
docker run --rm --network none -v "$(pwd):/workspace" -w /workspace \
  -e PYTHONPATH=/workspace sovereign-ai-api \
  python -m pytest -m "not live" \
    --ignore=backend/tests/integration \
    --ignore=backend/tests/e2e/test_api_flows.py \
    --ignore=backend/tests/e2e/test_v1_endpoints.py \
    --ignore=backend/tests/agents/test_state_reload_unit.py \
    -k "not test_api_validation_error_and_401_do_not_echo_secret and not test_app_startup_ok_in_development"
```

---

## Operations & Security Documentation

- [`docs/PRODUCTION_OPERATIONS_GUIDE.md`](docs/PRODUCTION_OPERATIONS_GUIDE.md) — Production operations, migrations, backups, and troubleshooting.
- [`docs/SECRETS_AND_KEK_ROTATION.md`](docs/SECRETS_AND_KEK_ROTATION.md) — Secrets management and `KEK` rotation via `scripts/rotate_kek.py`.
- [`docs/EGRESS_ALLOWLIST.md`](docs/EGRESS_ALLOWLIST.md) — Egress modes (`air_gapped` / `restricted` / `egypt_sovereign`) and host allowlisting.
- [`docs/EDGE_NGINX_TLS.md`](docs/EDGE_NGINX_TLS.md) — `TLS 1.3` termination and security headers at the Nginx edge.
- [`docs/LOCAL_RUNBOOK.md`](docs/LOCAL_RUNBOOK.md) — Local development with or without Docker.
- [`security/GUARDRAILS.md`](security/GUARDRAILS.md) — Sovereignty, `SSRF`, `ACL`, `PII`, `HITL`, and audit ledger guarantees.
- [`contracts/openapi.yaml`](contracts/openapi.yaml) & [`contracts/db_schema.sql`](contracts/db_schema.sql) — Frozen API and database reference contracts.

---

## License

Licensed under the **Wosol AI Platform — Source-Available Evaluation License** — see [`LICENSE`](LICENSE) for full terms regarding personal evaluation, review, and commercial licensing.
