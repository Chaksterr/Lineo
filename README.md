<h1><img src="assets/lineo-logo.svg" alt="" width="44" align="top">&nbsp;&nbsp;&nbsp;Lineo</h1>

**Know where your data comes from, and what breaks if it changes.**

An AI copilot that understands how a company's data is connected. It turns a dbt project into a lineage knowledge graph, then answers questions in plain language.

![Status](https://img.shields.io/badge/status-prototype-64748B?style=flat-square)
![Tests](https://img.shields.io/badge/tests-29%20passing-16A34A?style=flat-square&logo=pytest&logoColor=white)
![MCP](https://img.shields.io/badge/MCP-6%20tools-14B8A6?style=flat-square&logo=modelcontextprotocol&logoColor=white)

![Python](https://img.shields.io/badge/Python-3.13-3776AB?style=flat-square&logo=python&logoColor=white)
![dbt](https://img.shields.io/badge/dbt-FF694B?style=flat-square)
![Neo4j](https://img.shields.io/badge/Neo4j-5-4581C3?style=flat-square&logo=neo4j&logoColor=white)
![DuckDB](https://img.shields.io/badge/DuckDB-FFF000?style=flat-square&logo=duckdb&logoColor=black)
![Azure OpenAI](https://img.shields.io/badge/Azure%20OpenAI-0078D4?style=flat-square)
![Docker](https://img.shields.io/badge/Docker-2496ED?style=flat-square&logo=docker&logoColor=white)

## Contents

- [Why Lineo](#why-lineo)
- [What it does](#what-it-does)
- [How it works](#how-it-works)
- [MCP tools](#mcp-tools)
- [Quickstart](#quickstart)
- [Tech stack](#tech-stack)
- [Results so far](#results-so-far)
- [Project structure](#project-structure)
- [Roadmap](#roadmap)
- [Security and privacy](#security-and-privacy)

## Why Lineo

<p align="center">
  <img src="assets/scenario.svg" alt="Hazem wants to drop a column, asks Lineo, and learns in seconds that two models would break" width="600">
</p>

**A Monday morning on the data team.** Hazem, an analytics engineer, wants to clean up `stg_payments.order_id`. The column is not in any final table, so it looks unused. Before Lineo, checking meant opening dozens of SQL files and asking colleagues on Slack. With Lineo, Hazem asks one question. In seconds, Lineo shows that `customers` and `orders` would break, because both use the column to **join** payments to orders. Hazem updates the two models first, and no dashboard goes down.

A data platform is hundreds of tables, each built from others. Simple questions become hard:

- *Where does the revenue number come from?*
- *If I change this column, what breaks?*
- *Which tables hold personal data (GDPR)?*
- *Why do two dashboards show a different revenue?*

The answer is in the **links between tables**, not in any single document. Classic RAG (text search plus an LLM) finds text that *looks like* the question and guesses. **Lineo follows the links.**

## What it does

| Capability | Example question | Status |
|---|---|---|
| **Table and column lineage, with transformations** | *How is `customer_lifetime_value` computed?* → `raw_payments.amount` → `/100` → `SUM` | ✅ |
| **Complete impact analysis**, joins and filters included | *What breaks if I drop `stg_payments.order_id`?* | ✅ |
| **PII discovery**, propagated through lineage | *Where is personal data?* → 6 columns, 4 of them undocumented | ✅ |
| **Stale documentation detection** | a documented column that no longer exists in the warehouse | ✅ |
| **AI-written catalog** (descriptions and tags, kept apart from human docs) | *What does this table mean?* | ✅ |
| **Semantic search** | *"revenue"* → `orders.amount`, with no shared word | ✅ |
| **Safe text-to-SQL** (read-only, never returns PII values) | *How many orders per status?* | ✅ |
| **Works in any MCP client** (Claude Desktop, Claude Code, Cursor, n8n) | ask in your own assistant | ✅ |
| Measured quality (RAGAS, GraphRAG vs classic RAG) | | 🚧 next |
| Agent, API, chat UI, Slack and GitHub automations | | 🗺️ planned |

## How it works

```mermaid
flowchart LR
    A["dbt project<br/>manifest · catalog · SQL"] --> B["1 · Map<br/>dbt + SQLGlot"]
    B --> C[("Neo4j<br/>lineage graph")]
    C --> D["2 · Enrich<br/>descriptions · PII · vectors"]
    D --> C
    C --> E["3 · GraphRAG<br/>vector search + graph walk"]
    C --> F["4 · MCP server<br/>6 read-only tools"]
    E --> G["Answer"]
    F --> H["Claude · Cursor · n8n · agent"]
```

1. **Map.** Lineo reads dbt's `manifest.json` and `catalog.json` and parses every model's compiled SQL with SQLGlot. It builds an exact graph: tables, columns, tests, primary and foreign keys, column-to-column flows **typed by transformation** (`direct`, `renamed`, `aggregated`, `derived`), and the columns used only to **join or filter**. No AI is involved, so the map is exact.
2. **Enrich.** A small LLM writes a description, tags and a PII flag for every table and column. It is fed facts from the graph (SQL, lineage, keys, tests), so it describes instead of guessing. Each text becomes a 512-dimension embedding in a Neo4j vector index.
3. **GraphRAG.** Hybrid entry points (semantic and exact names) → neighbor re-ranking → graph walk (origin, impact, joins, keys, PII) → a compact, factual context → a short answer that says *"I don't know"* when the graph doesn't support one.
4. **MCP.** The same knowledge is exposed as deterministic, tested tools that any MCP-compatible assistant can call.

**Design principle:** *the graph finds the facts, the LLM only phrases them.* That is why small, cheap models are enough.

## MCP tools

| Tool | Answers | Example output |
|---|---|---|
| `search_tables(query, k)` | *Where is revenue?* | `customer_lifetime_value`, `orders.amount` |
| `get_lineage(name, direction)` | *Where does X come from?* | full paths, each step's transformation and SQL |
| `impact_analysis(name)` | *What breaks if…?* | broken models, downstream columns, joins, failing tests |
| `explain_column(name)` | *What does X mean?* | human and AI descriptions, keys, tests, stale-doc warning |
| `find_pii(table?)` | *Where is personal data?* | PII columns, category, propagation, suspected copies |
| `run_sql(query, limit)` | *Give me the numbers* | read-only results; PII columns refused |

All tools are read-only (`read_only_hint`), return compact structured JSON, and send back errors the model can act on, such as *"`stg_order` does not exist. Did you mean `stg_orders`?"*.

## Quickstart

**Prerequisites:** [uv](https://docs.astral.sh/uv/), Docker, git, and an Azure OpenAI resource with a small chat model and an embedding model deployed. Azure is only needed for enrichment and semantic search.

```bash
git clone <this-repo> lineo && cd lineo
cp .env.example .env                       # Neo4j password + Azure endpoint, key, deployment names
uv sync                                    # Python 3.13 + dependencies
docker compose up -d                       # Neo4j → http://localhost:7474

# Demo dbt project (dbt-labs' jaffle_shop, DuckDB)
git clone --depth 1 https://github.com/dbt-labs/jaffle_shop_duckdb.git data/jaffle_shop
(cd data/jaffle_shop && uv run --project ../.. dbt build --profiles-dir . \
                     && uv run --project ../.. dbt docs generate --profiles-dir .)

uv run python -m ingestion.load --reset    # 1 · build the lineage graph
uv run python -m enrichment.run            # 2 · AI descriptions, PII, embeddings (cached)
uv run python -m graphrag.ask "What breaks if I drop stg_payments.order_id?"   # 3 · ask
uv run pytest                              # tests
```

### Use it from Claude Code, Claude Desktop or Cursor

```bash
claude mcp add lineo -- uv --directory /absolute/path/to/lineo run python -m mcp_server.server
```

For Claude Desktop, add this to `claude_desktop_config.json`, using absolute paths:

```json
{
  "mcpServers": {
    "lineo": {
      "command": "/absolute/path/to/uv",
      "args": ["--directory", "/absolute/path/to/lineo", "run", "python", "-m", "mcp_server.server"]
    }
  }
}
```

## Tech stack

| Layer | Tool | Why |
|---|---|---|
| Source of truth | **dbt** (`manifest.json`, `catalog.json`) | the industry standard; `ref()` gives table lineage for free |
| SQL understanding | **SQLGlot** | column lineage, transformation types, join and filter detection, SQL safety checks; 30+ dialects |
| Warehouse (demo) | **DuckDB** | local, serverless, read-only access for `run_sql` |
| Graph and vector store | **Neo4j 5** (Cypher, vector index) | multi-hop traversals, with graph and vectors in one place |
| LLM | **Azure OpenAI**: `gpt-4.1-mini` and `text-embedding-3-small` (512 dims) | small, cheap models; the graph does the hard work |
| Tool protocol | **MCP Python SDK 2** (`MCPServer`) | write tools once, use them from any assistant |
| Tooling | **uv**, **Docker Compose**, **pytest** | reproducible environment, 29 tests |
| Planned | **RAGAS**, **MLflow**, **LangGraph**, **FastAPI**, **n8n** | evaluation, experiment tracking, agent, API, automations |

## Results so far

On the demo project (8 tables, 39 columns):

| | |
|---|---|
| Graph | 8 tables · 39 columns · 20 tests · 31 typed column flows · 5 primary keys · 1 foreign key · 6 join dependencies |
| Findings | 1 stale documented column · 4 PII columns missing from the docs · 18 of 39 columns had no description |
| Cost | full enrichment ≈ 9k tokens; re-runs cost **0 calls** (content-hash cache); ~2 calls per question |
| GraphRAG vs classic RAG | impact question: classic RAG guesses ("probably…") and misses a model; GraphRAG lists both exactly |
| Safety | 15 SQL attacks tested and refused (writes, multiple statements, files, PII via `*`, alias or CTE) |

Measured evaluation with RAGAS (faithfulness, context precision and recall) is the next milestone. These are early manual checks, not a benchmark.

## Project structure

```
lineo/
├── ingestion/        dbt manifest + catalog + SQLGlot → Neo4j (tables, columns, keys, typed lineage)
├── enrichment/       LLM descriptions, tags, PII, embeddings, vector indexes (llm.py = only LLM client)
├── graphrag/         hybrid retrieval, graph walk, context building, answers (`ask` CLI)
├── mcp_server/       tools.py (logic) · sql_guard.py (safe SQL) · server.py (MCP layer)
├── tests/            pytest: SQL safety, lineage facts, MCP protocol
├── assets/           logo and scenario illustration (SVG; editable source in assets/src)
├── data/             demo dbt project, DuckDB file, LLM cache (not committed)
└── docker-compose.yml
```

## Roadmap

| # | Milestone | Status |
|---|---|---|
| 0 | Environment (uv, Docker, Neo4j, dbt) | ✅ |
| 1 | Lineage graph: tables, columns, keys, typed transformations, joins and filters | ✅ |
| 2 | AI enrichment: descriptions, tags, PII, embeddings | ✅ |
| 3 | GraphRAG retrieval and answers | ✅ |
| 4 | MCP server: 6 tools, SQL guard, tests | ✅ |
| 5 | **Evaluation:** RAGAS + exact metrics, GraphRAG vs classic RAG, MLflow | 🚧 next |
| 6 | Agent (single LangGraph agent with guardrails and a step budget) | 🗺️ |
| 7 | API (FastAPI) and automations (n8n: Slack bot, impact review on every dbt pull request) | 🗺️ |
| 8 | Scale test on a large open-source dbt project, plus adapters beyond dbt (raw SQL, OpenLineage) | 🗺️ |

## Security and privacy

- **No data values are sent to the LLM.** Only names, types, SQL and documentation are sent.
- **`run_sql` is guarded in code, not in the prompt.** It allows one read-only statement, no file or network functions, known tables only, and no PII columns (only `COUNT` is allowed on them). Results are capped and the database is opened read-only with external access disabled.
- **AI output is kept apart from human documentation.** `ai_description` never overwrites `description`.
- Secrets live in `.env`, which is never committed.


---

<p align="center"><sub>Lineo · prototype · license to be defined</sub></p>
