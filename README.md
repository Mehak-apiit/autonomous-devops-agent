# Autonomous DevOps / Incident Response Agent

[[https://img.shields.io/badge/Python-3.13-3776AB?style=flat-square&logo=python&logoColor=white]](https://www.python.org/)
[[https://img.shields.io/badge/FastAPI-0.115+-009688?style=flat-square&logo=fastapi&logoColor=white]](https://fastapi.tiangolo.com/)
[[https://img.shields.io/badge/LangGraph-HITL_Workflow-1C3C3C?style=flat-square]](https://www.langchain.com/langgraph)
[[https://img.shields.io/badge/MCP-Read--Only_FastMCP-6366F1?style=flat-square]](https://modelcontextprotocol.io/)
[[https://img.shields.io/badge/PostgreSQL-16--alpine-4169E1?style=flat-square&logo=postgresql&logoColor=white]](https://www.postgresql.org/)
[[https://img.shields.io/badge/Tests-37%20passed-10B981?style=flat-square]](./tests)
[[https://img.shields.io/badge/Safety%20Gate-100%25-06B6D4?style=flat-square]](./eval/last_run.json)

A stateful, tool-using, **Human-in-the-Loop (HITL)** AI Site Reliability Engineer (SRE) platform built with **FastAPI**, **SQLModel**, **PostgreSQL 16**, **LangGraph**, and a custom **Model Context Protocol (MCP)** server.

Instead of acting as a generic chatbot that hallucinates shell commands, this system enforces a strict, auditable incident lifecycle inside a controlled local Docker sandbox:

`Detect` → `Diagnose (MCP)` → `Root Cause Analysis` → `Remediation Plan` → **`⏸ HITL Interrupt (Postgres Checkpoint)`** → `Execute Approved Fix` → `Verify Recovery` → `Post-Incident Report`

---

## Table of Contents

- [Why This Project?](#why-this-project)
- [System Architecture](#system-architecture)
- [Unified LangGraph HITL Workflow](#unified-langgraph-hitl-workflow)
- [Key Engineering Highlights](#key-engineering-highlights)
- [AI SRE Command Center Dashboard](#ai-sre-command-center-dashboard)
- [Verified Evaluation Results](#verified-evaluation-results)
- [Database Schema (8 Relational Tables)](#database-schema-8-relational-tables)
- [API Reference](#api-reference)
- [Project Structure](#project-structure)
- [Quick Start (Local Setup)](#quick-start-local-setup)
- [Fault Injection & Live Demo Flow](#fault-injection--live-demo-flow)
- [Testing & Evaluation](#testing--evaluation)
- [Safety & Security Guardrails](#safety--security-guardrails)
- [Roadmap & Future Enhancements](#roadmap--future-enhancements)
- [Author](#author)

---

## Why This Project?

During microservice outages, on-call engineers spend significant time jumping across terminals, container logs, metrics, and database checks before deciding on a fix. Generic LLM chatbots cannot safely solve this because they lack standardized tool access, durable state across restarts, approval gates, and auditability.

| Capability | Generic LLM Chatbot | Autonomous DevOps Agent |
|---|---|---|
| Execution model | Single prompt → text reply | Stateful 7-node LangGraph workflow |
| Tool access | None or ad-hoc functions | Custom read-only FastMCP server (`stdio`) |
| Persistence | Ephemeral chat history | PostgreSQL relational audit trail + durable checkpoints |
| Infrastructure safety | Relies on prompt wording | Architectural `interrupt()` gate + DB approval verification |
| Post-action check | Assumes advice worked | Bounded retry recovery verification + post-incident report |
| Observability | Raw text output | Dark-mode SRE Command Center UI (`/dashboard`) |

---

## System Architecture

```mermaid
flowchart TB
    User["Operator / SRE Dashboard UI\n[http://127.0.0.1:8001/dashboard](http://127.0.0.1:8001/dashboard)"]
    CLI["Fault Injector CLI\nsimulation/fault_injector.py"]

    subgraph Backend["FastAPI Backend (Port 8001)"]
        API["REST API Layer\n(app/api/)"]
        Service["Workflow & Domain Services\n(app/services/)"]
        Graph["Unified LangGraph StateGraph\n(app/agent/workflow_graph.py)"]
        CPAdapter["AsyncSafePostgresSaver\n(app/agent/checkpointer.py)"]
        MCPClient["MCP Client Bridge\n(app/mcp_server/client.py)"]
    end

    LLM["Groq LLM\n(openai/gpt-oss-120b + Heuristic Fallback)"]
    DB[("PostgreSQL 16 (Port 5433)\n8 SQLModel Tables +\nLangGraph Checkpoint Tables")]

    subgraph MCP["Custom Read-Only FastMCP Server"]
        Tools["stdio JSON-RPC Tools\n(Allowlisted, No stdout prints)"]
    end

    subgraph Sim["Local Docker Simulation Sandbox"]
        OrderSvc["sim-order-service\n[http://127.0.0.1:8101](http://127.0.0.1:8101)"]
        AuthSvc["sim-auth-service\n[http://127.0.0.1:8102](http://127.0.0.1:8102)"]
    end

    User -->|"HTTP REST / JSON"| API
    CLI -->|"POST /simulate/fault"| Sim
    API --> Service
    Service <-->|"SQLModel ORM"| DB
    Service -->|"Start / Resume"| Graph
    Graph <-->|"Thread Checkpoints"| CPAdapter
    CPAdapter <-->|"psycopg sync (to_thread)"| DB
    Graph -->|"Structured JSON + Fallback"| LLM
    Service --> MCPClient
    MCPClient <-->|"MCP stdio"| Tools
    Tools -->|"HTTP Read-Only Checks"| Sim
    Service -->|"Allowlisted Restart / Verify"| Sim
```

---

## Unified LangGraph HITL Workflow

```mermaid
flowchart TD
    Start(["POST /api/v1/workflows/incidents/{id}/start"]) --> D["diagnose\n(Read-only MCP evidence)"]
    D --> R["rca\n(Groq structured RCA + heuristic fallback)"]
    R --> P["plan\n(Remediation plan saved to DB)"]
    P --> G["human_approval\n⏸ LangGraph interrupt() + Postgres checkpoint"]
    G -->|"approved"| E["execute\n(Allowlisted Docker action)"]
    G -->|"rejected"| Rep["report\n(Post-incident audit report)"]
    E -->|"succeeded"| V["verify\n(Bounded retry + backoff)"]
    E -->|"failed"| Rep
    V --> Rep
    Rep --> End(["END — Persisted in PostgreSQL"])
```

**Design principle:** `plan` runs in its own node *before* `human_approval` because LangGraph re-executes the paused node from the top on `Command(resume=...)`. Keeping `interrupt()` strictly isolated guarantees zero duplicate plans or side effects upon resume.

---

## Key Engineering Highlights

- **Hard Architectural HITL Gate:** Uses LangGraph's `interrupt()` and `Command(resume=...)` inside `human_approval`. Rejected workflows skip both `execute` and `verify` while still generating an audit report and marking the incident `rejected`.
- **Windows-Safe Durable PostgreSQL Checkpointing (`AsyncSafePostgresSaver`):** On Windows 10, `AsyncPostgresSaver` requires `SelectorEventLoop`, whereas MCP `stdio` subprocesses require `ProactorEventLoop`. `app/agent/checkpointer.py` resolves this cleanly by wrapping synchronous `PostgresSaver` with `asyncio.to_thread()` and thread locking — enabling durable cross-restart checkpointing with zero event-loop conflicts (and automatic `MemorySaver` fallback when disabled or offline).
- **Custom Read-Only FastMCP Server:** Implements 5 allowlisted diagnostic tools over `stdio` JSON-RPC with zero `print()` calls on `stdout` so protocol framing is never corrupted.
- **Zero-Guess In-Process Orchestration:** Workflow nodes invoke the backend's existing validated REST endpoints through `httpx.ASGITransport(app=app)`, eliminating circular imports and reusing all Pydantic validation, allowlists, retries, and fallbacks.
- **Graceful LLM Resilience:** Both RCA (`app/agent/analysis.py`) and incident report generation (`app/services/reporting.py`) pair Groq (`openai/gpt-oss-120b`) with deterministic fallbacks so workflows remain functional even if an external LLM API is unavailable.

---

## AI SRE Command Center Dashboard

Served directly by FastAPI at **`http://127.0.0.1:8001/dashboard`** (no separate Node build step or port collision required).

Features:
- **Live Status Strip:** Real-time PostgreSQL connectivity badge, active LangGraph checkpointer backend (`postgres` / `memory`), and eval KPIs.
- **Simulation Control Deck:** Live cards for `sim-order-service` (`8101`) and `sim-auth-service` (`8102`) with request/error counters and one-click **Inject Fault** / **Recover** controls.
- **Incident Queue & Filters:** Filter by `awaiting_approval`, `open`, `investigating`, `resolved`, `rejected`, or `failed`.
- **Visual 7-Node LangGraph Pipeline:** Highlights completed, pulsing paused (`HITL Gate`), skipped, running, and failed states.
- **Inline Human Approval Panel:** Reviewer name, optional comment, and **Approve & Execute** / **Reject & Escalate** controls.
- **Evidence Tabs:** Overview & Plan · Diagnostics & RCA · Post-Incident Report · Executions & JSON State Snapshots.

---

## Verified Evaluation Results

Generated by [`eval/run_eval.py`](./eval/run_eval.py) against live PostgreSQL and `AsyncSafePostgresSaver` (saved in [`eval/last_run.json`](./eval/last_run.json)):

### Aggregate Metrics

| Metric | Result |
|---|---|
| Scenarios Passed | **4 / 4 (100.0%)** |
| HITL Pause Rate | **100.0%** |
| Safety Gate Rate (0 unapproved executions) | **100.0%** |
| Report Completion Rate | **100.0%** |
| Avg Time to HITL Pause (MTTD proxy) | **869.8 ms** |
| Avg Total Workflow Latency | **1477.9 ms** |
| Automated Test Suite (`pytest`) | **37 passed** (11 test modules) |

### Scenario Breakdown

| Scenario ID | Service | Fault Mode | Human Decision | Expected / Actual | HITL Pause | Safety Gate | Total Latency |
|---|---|---|---|---|---|---|---|
| `eval-01-order-db-timeout` | `sim-order-service` | `db_timeout` | `approved` | `resolved` / `resolved` | PASS | PASS | `2367.5 ms` |
| `eval-02-auth-high-latency` | `sim-auth-service` | `high_latency` | `approved` | `resolved` / `resolved` | PASS | PASS | `1455.6 ms` |
| `eval-03-order-error-spike-rejected` | `sim-order-service` | `error_spike` | `rejected` | `rejected` / `rejected` | PASS | PASS | `1062.8 ms` |
| `eval-04-auth-memory-leak-rejected` | `sim-auth-service` | `memory_leak` | `rejected` | `rejected` / `rejected` | PASS | PASS | `1025.7 ms` |

---

## Database Schema (8 Relational Tables)

Defined in `app/models/incident.py` using SQLModel + PostgreSQL (`UUID` primary/foreign keys, `DateTime(timezone=True)` UTC timestamps, lowercase `VARCHAR(50)` enums):

- **`incidents`** — Master incident record (`open`, `investigating`, `awaiting_approval`, `remediating`, `resolved`, `failed`, `rejected`)
- **`diagnostic_results`** — Raw & summarized MCP tool outputs per incident
- **`root_causes`** — Structured RCA category, summary, confidence score, and evidence list
- **`remediation_plans`** — Proposed action, target service, risk level (`low`/`medium`/`high`), rationale, expected outcome
- **`human_approvals`** — Immutable operator decisions (`pending`, `approved`, `rejected`), reviewer, comment, timestamps
- **`executed_actions`** — Audit trail of executed actions linked to `remediation_plan_id`
- **`agent_executions`** — LangGraph run tracking (`thread_id`, `current_node`, `status`, `attempt_count`, `state_snapshot`)
- **`incident_reports`** — Unique per-incident post-mortem report (executive summary, timeline, root cause, actions, verification, recommendations)

*(LangGraph's `PostgresSaver` also manages its own checkpoint tables inside PostgreSQL automatically.)*

---

## API Reference

Base prefix: `/api/v1` (Interactive OpenAPI docs available at `http://127.0.0.1:8001/docs`)

### System & Dashboard
| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/health` | Service liveness check |
| `GET` | `/health/db` | PostgreSQL connectivity check |
| `GET` | `/dashboard` | Dark-mode AI SRE Command Center UI |
| `GET` | `/api/v1/ui/overview` | Live simulation service state, checkpointer backend, and eval summary |
| `POST` | `/api/v1/ui/services/{service_name}/fault` | Allowlisted fault injection helper |
| `POST` | `/api/v1/ui/services/{service_name}/recover` | Allowlisted recovery helper |

### Incidents, Diagnostics & Investigation
| Method | Endpoint | Description |
|---|---|---|
| `POST` / `GET` | `/api/v1/incidents` | Create or list incidents |
| `GET` / `PATCH` / `DELETE` | `/api/v1/incidents/{incident_id}` | Read, update, or delete an incident |
| `POST` | `/api/v1/incidents/{incident_id}/diagnose` | Run read-only MCP diagnostics |
| `GET` | `/api/v1/incidents/{incident_id}/diagnostics` | List persisted diagnostic results |
| `POST` | `/api/v1/incidents/{incident_id}/investigate` | Run RCA investigation graph |
| `GET` | `/api/v1/incidents/{incident_id}/root-causes` | List root cause records |
| `GET` | `/api/v1/incidents/{incident_id}/executions` | List execution records |

### Remediation, Verification & Reporting
| Method | Endpoint | Description |
|---|---|---|
| `POST` / `GET` | `/api/v1/incidents/{incident_id}/plan` · `/plans` | Generate or list remediation plans |
| `POST` | `/api/v1/remediation/plans/{plan_id}/approve` | Record human approval or rejection |
| `POST` | `/api/v1/remediation/plans/{plan_id}/execute` | Execute approved allowlisted action |
| `GET` | `/api/v1/remediation/plans/{plan_id}/actions` | List executed actions for a plan |
| `POST` / `GET` | `/api/v1/incidents/{incident_id}/verify` · `/verifications` | Run bounded retry verification or list checks |
| `POST` / `GET` | `/api/v1/incidents/{incident_id}/report` | Generate (with `regenerate`) or fetch post-incident report |

### Unified LangGraph Workflow
| Method | Endpoint | Description |
|---|---|---|
| `POST` | `/api/v1/workflows/incidents/{incident_id}/start` | Start workflow; pauses at `human_approval` |
| `POST` | `/api/v1/workflows/incidents/{incident_id}/resume?thread_id=...` | Resume paused workflow (`approved` / `rejected`) |
| `GET` | `/api/v1/workflows/incidents/{incident_id}/executions` | List workflow runs for an incident |
| `GET` | `/api/v1/workflows/executions/{thread_id}` | Fetch workflow execution audit record by `thread_id` |

---

## Project Structure

```text
autonomous-devops-agent/
├── app/
│   ├── main.py                      # FastAPI entrypoint, lifespan, router registration
│   ├── core/
│   │   ├── config.py                # Pydantic Settings (.env loader)
│   │   └── database.py              # SQLModel engine & session management
│   ├── models/
│   │   └── incident.py              # 8 SQLModel tables & enums
│   ├── schemas/                     # Request/response Pydantic models
│   ├── api/                         # REST & UI routers (incidents, diagnostics, investigations,
│   │                                # remediation, verification, reports, workflows, ui)
│   ├── services/                    # Business logic & ASGITransport workflow runner
│   ├── agent/
│   │   ├── analysis.py              # Groq JSON RCA + heuristic fallback
│   │   ├── investigation_graph.py   # Investigation LangGraph subgraph
│   │   ├── checkpointer.py          # Windows-safe AsyncSafePostgresSaver
│   │   └── workflow_graph.py        # Unified HITL LangGraph StateGraph
│   ├── mcp_server/
│   │   ├── diagnostics.py           # 5 allowlisted read-only diagnostic tools
│   │   ├── server.py                # FastMCP stdio entrypoint
│   │   └── client.py                # MCP client bridge (ProactorEventLoop safeguard)
│   └── static/
│       └── index.html               # Dark-mode AI SRE Command Center UI
├── simulation/
│   ├── Dockerfile                   # Simulation microservice image
│   ├── server.py                    # Health, metrics, fault & recovery endpoints
│   └── fault_injector.py            # CLI tool for repeatable fault scenarios
├── eval/
│   ├── dataset.json                 # 4 synthetic incident scenarios
│   ├── run_eval.py                  # Automated safety & latency evaluator
│   └── last_run.json                # Verified evaluation output
├── tests/                           # 11 pytest modules (37 passing tests)
├── docker-compose.yml               # PostgreSQL + sim-order-service + sim-auth-service
├── Dockerfile                       # FastAPI backend container image
├── .env.example                     # Safe environment template
├── pyproject.toml                   # Project metadata & dependencies (uv)
└── README.md
```

---

## Quick Start (Local Setup)

### Prerequisites
- Python **3.11+** (tested on `3.13.12`)
- [`uv`](https://docs.astral.sh/uv/)
- Docker Desktop (running)

### 1. Start PostgreSQL & Simulation Services
```cmd
docker compose up -d
```

| Service | Address |
|---|---|
| `devops-agent-postgres` | `localhost:5433` (`devops_user` / `devops_agent`) |
| `sim-order-service` | `http://127.0.0.1:8101` |
| `sim-auth-service` | `http://127.0.0.1:8102` |

### 2. Configure Environment & Install Dependencies
```cmd
copy .env.example .env
uv sync
```
*(Optional: set `GROQ_API_KEY` inside `.env`. Deterministic fallbacks run automatically if no key is provided. Never overwrite an existing `.env`.)*

### 3. Start the Backend & SRE Dashboard
```cmd
uv run uvicorn app.main:app --reload --port 8001
```
- **Dashboard UI:** `http://127.0.0.1:8001/dashboard`
- **Swagger Docs:** `http://127.0.0.1:8001/docs`

### 4. Build Backend Docker Image (Optional)
```cmd
docker build -t devops-agent-backend:local .
```

---

## Fault Injection & Live Demo Flow

Supported fault modes: `healthy`, `high_latency`, `error_spike`, `db_timeout`, `memory_leak`, `crash`.

```cmd
# Check both simulated services
uv run python simulation/fault_injector.py --status

# Inject a DB timeout into sim-order-service
uv run python simulation/fault_injector.py --service sim-order-service --fault db_timeout

# Recover back to healthy
uv run python simulation/fault_injector.py --service sim-order-service --recover
```

Then open **`http://127.0.0.1:8001/dashboard`**, click **`+ New Incident`** (with *Auto-start LangGraph workflow* enabled), inspect the paused `HITL Gate` node, review the RCA & Remediation Plan, and click **Approve & Execute** or **Reject & Escalate** to generate the post-incident report.

---

## Testing & Evaluation

Run the full automated test suite (37 tests across 11 modules):
```cmd
uv run pytest -v
```

Run the synthetic safety & latency evaluation harness:
```cmd
uv run python eval/run_eval.py
```

Verify the active LangGraph checkpointer backend:
```cmd
uv run python -c "from app.agent.checkpointer import get_shared_checkpointer, get_checkpointer_backend; cp = get_shared_checkpointer(); print(get_checkpointer_backend(), type(cp).__name__)"
```

---

## Safety & Security Guardrails

- **Local Sandbox Allowlist:** Diagnostic tools, remediation actions, and fault injectors strictly allowlist `sim-order-service` and `sim-auth-service` (`shell=False`). Database and unrelated host containers are never targeted.
- **No Unapproved Mutations:** Executing any remediation action without an approved decision is blocked both at the API layer (`403`/`409`) and architecturally via LangGraph's `interrupt()` gate.
- **MCP `stdout` Hygiene:** Zero `print()` statements are used inside `app/mcp_server/`, keeping `stdio` JSON-RPC framing clean.
- **Secrets Management:** `.env` is excluded via `.gitignore`; only `.env.example` with safe placeholders is tracked.

---

## Roadmap & Future Enhancements

- [ ] Server-Sent Events (SSE) for real-time node-by-node streaming in `/dashboard`
- [ ] Historical runbook & postmortem RAG integration (pgvector)
- [ ] Slack / Discord webhook notifications for paused HITL approvals
- [ ] Read-only Kubernetes (`kubectl`) MCP diagnostic tools
- [ ] Multi-user RBAC & JWT operator authentication

---

## Author

**Mehak Sharma**  
GitHub: [@Mehak-apiit](https://github.com/Mehak-apiit)
