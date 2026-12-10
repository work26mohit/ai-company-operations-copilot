# AI Company Operations Copilot – Agentic AI Platform

> **Project Status: Phase 0 Complete (Repository Audit & Architecture Planning)**  
> No application source code, database migrations, or Docker configurations have been implemented yet. All features, commands, and workflows marked **[Planned]** below will be built incrementally across Phases 1–10.

**Developer:** Mohit Marwal  
**Repository:** https://github.com/work26mohit/ai-company-operations-copilot  
**Planned Live Domain:** https://smartcopilot-ai.duckdns.org  

---

## 1. Project Overview

**AI Company Operations Copilot** is a production-oriented Agentic AI platform designed to combine enterprise knowledge retrieval, controlled operational tool execution, human-in-the-loop (HITL) approvals, and structured multi-step research on a unified, auditable architecture.

Whereas a traditional RAG system answers questions from static documents, this platform focuses on **practical Agentic AI engineering**:
- Typed, stateful **LangGraph** orchestration with conditional routing and persistent checkpoints.
- Multi-provider LLM gateway via **LiteLLM** (`langchain-litellm`) with cost-conscious routing (Gemini & Groq primary; OpenAI & AWS Bedrock optional).
- Controlled **tool calling** with Pydantic schema validation, RBAC enforcement, and human approval checkpoints before sensitive mutations.
- **Hybrid retrieval** combining dense vector search (FAISS), sparse lexical search (BM25), Reciprocal Rank Fusion (RRF), and optional reranking.
- End-to-end **security guardrails**, **Ragas** evaluation, **Langfuse** tracing, and **CloudWatch** logging.

---

## 2. Planned Features

| Capability | Description | Target Phase | Status |
|---|---|---|---|
| **Authentication & RBAC** | JWT access tokens, rotating DB-backed refresh tokens, Argon2id hashing (`pwdlib`), role-based access (`admin`, `operator`, `viewer`), user isolation | Phase 1 | Planned |
| **Document Ingestion & Hybrid Retrieval** | Validated document upload, chunking, local FAISS index + BM25 index + Reciprocal Rank Fusion (RRF) + optional reranking | Phase 2 | Planned |
| **LiteLLM & LangGraph Foundation** | Multi-provider LLM gateway with retries/fallbacks and typed `StateGraph` supervisor/router workflow | Phase 3 | Planned |
| **Knowledge Assistant** | Citation-grounded Q&A over internal company docs treating retrieved chunks as untrusted data | Phase 4 | Planned |
| **Operations Agent** | Controlled, schema-validated tool execution via explicit allowlisted tool registry | Phase 5 | Planned |
| **Persistent State & Human Approvals** | PostgreSQL-backed LangGraph checkpointing (`AsyncPostgresSaver`) and `interrupt()`-driven approval workflows | Phase 6 | Planned |
| **Research Agent** | Multi-step research planner/synthesizer producing persisted structured reports | Phase 7 | Planned |
| **AI Security & Guardrails** | Prompt injection defenses, PII redaction, Redis rate limiting, and comprehensive audit logs | Phase 8 | Planned |
| **Evaluation & Observability** | Ragas evaluation pipelines, Langfuse trace/score tracking, and CloudWatch log integration | Phase 9 | Planned |
| **Containerization & AWS Deployment** | Docker Compose stack, Nginx HTTPS reverse proxy (`smartcopilot-ai.duckdns.org`), EC2 deployment | Phase 10 | Planned |

---

## 3. Planned Architecture

The system follows a **modular monolith** architecture—a single FastAPI backend service paired with PostgreSQL, Redis, local FAISS/BM25 indexes, and a React + TypeScript SPA served behind Nginx.

```mermaid
flowchart LR
    User["User Browser"] -->|"HTTPS"| Nginx["Nginx Reverse Proxy [Planned]"]
    Nginx -->|"Static SPA"| Frontend["React + Vite + TS Frontend [Planned]"]
    Nginx -->|"/api/*"| FastAPI["FastAPI Backend [Planned]"]

    FastAPI --> Auth["JWT / RBAC / Security"]
    FastAPI --> LG["LangGraph Orchestrator"]
    FastAPI --> Ingestion["Document Ingestion Pipeline"]

    LG --> KA["Knowledge Assistant"]
    LG --> OA["Operations Agent"]
    LG --> RA["Research Agent"]

    KA --> Retrieval["Hybrid Retrieval (FAISS + BM25 + RRF)"]
    OA --> Tools["Controlled Tool Registry + HITL Interrupts"]
    RA --> Retrieval
    RA --> Tools

    LG -->|"langchain-litellm"| LiteLLM["LiteLLM Gateway (Gemini / Groq / Bedrock)"]
    FastAPI --> PG[("PostgreSQL + LangGraph Checkpoints")]
    FastAPI --> Redis[("Redis Cache / Rate Limiter")]
    Retrieval --> Storage[("Local Volume: FAISS + BM25")]
    LG --> Obs["Langfuse + CloudWatch"]
```

For detailed component interactions, sync/async boundaries, database design, and folder layout, see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

---

## 4. Planned Technology Stack

- **Backend:** Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2.x (`psycopg` v3), Alembic, PostgreSQL, Redis
- **Agent Orchestration:** LangGraph, `langgraph-checkpoint-postgres`, LangChain Core, `langchain-litellm`
- **LLM Gateway & Providers:** LiteLLM, Google Gemini (primary), Groq (fast/fallback), Amazon Bedrock & OpenAI (optional)
- **Retrieval:** FAISS (`faiss-cpu`), `rank-bm25`, Reciprocal Rank Fusion (RRF), optional reranker
- **Frontend:** React, Vite, TypeScript, Tailwind CSS v4, React Router, Axios
- **Security:** `pwdlib[argon2]`, PyJWT, Pydantic validation, RBAC, prompt-injection & PII guardrails, human approval checkpoints, audit logs
- **Evaluation & Observability:** Ragas (evaluation), Langfuse (LLM tracing & experiment scoring), AWS CloudWatch (infra/app logs)
- **Testing & Tooling:** `pytest`, `httpx`, `ruff`, `mypy`, Vitest, React Testing Library
- **Infrastructure:** Docker, Docker Compose, Nginx, AWS EC2, Let's Encrypt HTTPS, optional AWS S3

---

## 5. Prerequisites (Verified Against Current Environment)

- **Python:** 3.12+ (audited locally: `3.12.6`)
- **Node.js & npm:** Node 22+ & npm 10+ (audited locally: `v22.12.0`, `10.9.0`)
- **Git:** 2.46+ (audited locally: `2.46.0.windows.1`)
- **Docker & Docker Compose:** Docker Desktop / Engine with Compose v2+ (audited locally: Docker `29.10.1`, Compose `v5.8.1`; daemon must be running)
- **PostgreSQL & Redis:** Provided via Docker Compose in development (not installed natively on the audited local machine)

---

## 6. Planned Setup & Workflows

> **Note:** The commands below reflect the planned setup starting in **Phase 1**. None of these files (`backend/`, `frontend/`, `docker-compose.yml`, `alembic.ini`) exist yet in Phase 0.

- **Environment Setup:** Copy [`.env.example`](.env.example) to `.env` (never commit `.env`) and supply provider keys per [docs/ENVIRONMENT_VARIABLES.md](docs/ENVIRONMENT_VARIABLES.md).
- **Local Development & Dependencies:** See [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md).
- **Docker Setup:** Planned multi-service `docker-compose.yml` (`backend`, `frontend`, `postgres`, `redis`, `nginx`).
- **Database Migrations:** Planned Alembic migrations (`alembic upgrade head`) starting in Phase 1.
- **Testing:** Planned `pytest` backend suite and Vitest frontend suite starting in Phase 1.
- **API Documentation:** Planned FastAPI OpenAPI/Swagger UI at `/docs` (disabled or protected in production) and `docs/API.md` starting in Phase 1.
- **Deployment & Security:** Planned single-EC2 Docker Compose + Nginx + Certbot HTTPS deployment (`smartcopilot-ai.duckdns.org`) detailed in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

---

## 7. Planning Documentation Index

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — System architecture, sync/async flows, folder structure, preliminary DB schema, and AWS deployment plan.
- [docs/PROJECT_PLAN.md](docs/PROJECT_PLAN.md) — Phase 0–10 roadmap, scope, dependencies, testing, acceptance criteria, and phase-ordering refinements.
- [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) — Environment audit, pinned dependency plan, compatibility notes, and planned developer workflows.
- [docs/ENVIRONMENT_VARIABLES.md](docs/ENVIRONMENT_VARIABLES.md) — Environment variable reference, mandatory vs. optional providers, and secret handling rules.
- [docs/DECISIONS.md](docs/DECISIONS.md) — Architecture Decision Records (ADRs) explaining key engineering trade-offs.
- [`.env.example`](.env.example) — Placeholder-only environment variable template.
