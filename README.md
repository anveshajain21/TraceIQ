# TraceIQ
### Evidence-Based AI Agent for Technical Incident Investigation

TraceIQ is an AI-powered technical incident investigation project designed to help engineers investigate application failures, identify potential root causes, collect supporting evidence, and validate proposed fixes.

Instead of relying on a single AI-generated guess, TraceIQ is being developed around **evidence-driven reasoning, competing hypotheses, contradiction analysis, and confidence-aware diagnosis**.

The goal is to make technical incident investigation more systematic, explainable, and reproducible.

> **Project status:** Active development — foundation, sample incident environment, and controlled investigation tools implemented. Autonomous investigation orchestration is under development.

---

## Why TraceIQ?

Technical incidents often involve multiple possible causes. An HTTP 500 error, for example, might originate from invalid request data, database constraints, application configuration, or an upstream dependency.

A useful investigation system should do more than suggest the most likely explanation. It should:

- Generate competing root-cause hypotheses.
- Gather evidence from relevant technical sources.
- Distinguish supporting evidence from contradictory evidence.
- Revise hypotheses when new evidence disproves an assumption.
- Avoid inventing a root cause when evidence is insufficient.
- Validate proposed fixes before recommending them.

TraceIQ is designed to explore this investigation workflow using a local LLM and controlled diagnostic tools.

## Core Capabilities

### Implemented

- **Sample incident environment:** A local application with reproducible API and database failures.
- **Log analysis:** Inspect application logs for errors and relevant events.
- **API inspection:** Examine endpoint behavior and HTTP responses.
- **SQL inspection:** Investigate database state and relational constraints through controlled queries.
- **Configuration inspection:** Identify missing or incorrect application settings.
- **Validation tools:** Support controlled validation of proposed fixes.
- **Structured data handling:** Use Pydantic for data validation.
- **Automated tests:** Regression and component tests for the implemented foundation.

### Under development

- LLM-driven competing root-cause hypothesis generation.
- Autonomous investigation planning and tool selection.
- Evidence-based hypothesis scoring and revision.
- Contradiction detection and self-correction.
- Confidence-calibrated root-cause reports.
- INCONCLUSIVE outcomes when evidence is insufficient.
- Automated fix validation and engineering escalation reports.

## Architecture

The project uses a modular Python architecture with a local Ollama runtime.

```text
TraceIQ/
│
├── agent/
│   ├── evidence.py
│   ├── hypotheses.py
│   ├── investigator.py
│   ├── llm_client.py
│   ├── prompts.py
│   └── state.py
│
├── tools/
│   ├── api_inspector.py
│   ├── base.py
│   ├── config_inspector.py
│   ├── log_analyzer.py
│   ├── sql_inspector.py
│   └── validator.py
│
├── sample_app/
│   ├── app.py
│   ├── database.py
│   ├── generate_logs.py
│   ├── runtime_config.py
│   └── sample_data/
│
├── database/
├── evaluations/
├── reports/
├── tests/
├── config.py
├── requirements.txt
└── .env.example
```

### Technology Stack

| Technology | Purpose |
|---|---|
| Python 3.12 | Core development |
| Ollama | Local LLM runtime |
| Llama 3.1 | Local language model |
| Pydantic | Structured data validation |
| SQLite | Sample application database |
| Requests | HTTP inspection |
| Pytest | Automated testing |
| Streamlit | Dashboard dependency |

## Sample Incident Scenarios

TraceIQ includes seven public incident scenarios designed to represent different application failure patterns.

| ID | Incident | Investigation focus |
|---|---|---|
| INC-001 | HTTP 500 on malformed quantity | Request validation |
| INC-002 | HTTP 401 authentication failure | Authentication |
| INC-003 | HTTP 409 database conflict | SQL constraints |
| INC-004 | API request timeout | Latency and timeouts |
| INC-005 | HTTP 503 billing preview failure | Application configuration |
| INC-006 | Misleading database persistence error | Contradiction analysis |
| INC-007 | Vague dashboard slowdown report | Insufficient evidence |

Two scenarios are particularly important:

- **INC-006:** Tests whether an investigation can reject a misleading database-outage hypothesis when database health checks and SQL evidence contradict it.
- **INC-007:** Tests whether the system can recognize insufficient evidence instead of fabricating a diagnosis.

Private evaluation ground truth is kept separate from the public incident dataset.

## Getting Started

### Prerequisites

- Python 3.12
- Git
- Ollama
- Llama 3.1 model

### 1. Clone the repository

```bash
git clone https://github.com/anveshajain21/TraceIQ.git
cd TraceIQ
```

### 2. Create a virtual environment

**Windows PowerShell:**

```powershell
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
```

### 3. Install dependencies

```powershell
python -m pip install -r requirements.txt
```

### 4. Configure Ollama

Install Ollama, then download the model:

```powershell
ollama pull llama3.1
```

Start the Ollama service if it is not already running:

```powershell
ollama serve
```

The default local endpoint is:

```text
http://127.0.0.1:11434
```

### 5. Run the sample application

From the project root:

```powershell
python -m sample_app.app
```

The local sample application is available at:

```text
http://127.0.0.1:8000
```

### 6. Run the tests

```powershell
python -m pytest -q
```

## Testing

The current foundation has **34 passing automated tests**.

The tests cover the implemented foundation, sample application, diagnostic tools, configuration inspection, API behavior, SQL inspection, and validation.

Run the complete test suite with:

```powershell
python -m pytest -v
```

## Engineering Principles

TraceIQ is being developed with the following principles:

- **Evidence before conclusions:** Root-cause claims should be supported by observable evidence.
- **Contradiction-aware reasoning:** Conflicting evidence should trigger hypothesis revision.
- **Controlled tool access:** Investigations should use explicitly defined diagnostic tools rather than unrestricted system access.
- **Uncertainty awareness:** Insufficient evidence should produce an INCONCLUSIVE outcome.
- **Reproducibility:** Sample incidents and automated tests should make behavior verifiable.
- **Local-first development:** The LLM runtime can operate locally through Ollama without requiring a paid inference API.

## Roadmap

- [x] Development environment and project foundation
- [x] Reproducible sample incident environment
- [x] Controlled investigation tools
- [ ] LLM-powered investigation orchestration
- [ ] Competing hypothesis generation and evaluation
- [ ] Evidence-based self-correction
- [ ] Confidence-aware root-cause reports
- [ ] INCONCLUSIVE handling
- [ ] Fix validation and escalation reporting
- [ ] End-to-end evaluation across all sample incidents

## Current Limitations

TraceIQ is an active development project, not yet a production-ready autonomous incident management system.

The complete investigation workflow, end-to-end autonomous diagnosis, and evaluation of agent accuracy are still under development.

## Author

Developed as an independent AI engineering project exploring evidence-grounded LLM applications, technical troubleshooting, and autonomous investigation workflows.

---

**TraceIQ — Moving from error messages to evidence-backed explanations.**
