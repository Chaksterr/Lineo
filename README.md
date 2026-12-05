<h1><img src="assets/lineo-logo.svg" alt="" width="44" align="top">&nbsp;&nbsp;&nbsp;Lineo</h1>

**Know what breaks, before it breaks.**

Lineo turns a dbt project into a lineage graph, then answers questions about your data in plain language, with a diagram.

[![CI](https://github.com/Chaksterr/lineo/actions/workflows/ci.yml/badge.svg)](https://github.com/Chaksterr/lineo/actions/workflows/ci.yml)
![Status](https://img.shields.io/badge/status-prototype-64748B?style=flat-square)
![Tests](https://img.shields.io/badge/tests-74%20passing-16A34A?style=flat-square&logo=pytest&logoColor=white)
![MCP](https://img.shields.io/badge/MCP-6%20tools-14B8A6?style=flat-square&logo=modelcontextprotocol&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.13-3776AB?style=flat-square&logo=python&logoColor=white)
![dbt](https://img.shields.io/badge/dbt-FF694B?style=flat-square)
![Neo4j](https://img.shields.io/badge/Neo4j-5-4581C3?style=flat-square&logo=neo4j&logoColor=white)

<p align="center">
  <img src="assets/screenshots/impact.png" alt="Lineo web copilot: asked what breaks if stg_payments.order_id is dropped, it answers in plain words and opens a diagram with the 7 models, KPIs and dashboards that break, in red" width="900">
  <br>
  <sub><i>What breaks if I drop <code>stg_payments.order_id</code>?</i> A short answer, the technical details, and a diagram of everything that breaks.</sub>
</p>

**[Why](#why-lineo)** · **[What it does](#what-it-does)** · **[How it works](#how-it-works)** · **[Results](#results)** · **[Security](#security-and-privacy)** · **[Development](#development)** · **[Quickstart](#quickstart)**

## Why Lineo

<p align="center">
  <img src="assets/scenario.svg" alt="Hazem wants to drop a column, asks Lineo, and learns in seconds that two models would break" width="560">
</p>

Hazem, an analytics engineer, wants to drop `stg_payments.order_id`. It is in no final table, so it looks unused. Lineo shows in seconds that `customers` and `orders` would break, because both use it to **join** payments to orders.

On a real data platform, *"where does this number come from?"* or *"what breaks if I change this?"* means opening dozens of SQL files. The answer is in the **links between tables**, not in any single document. Classic RAG finds text that *looks like* the question and guesses. **Lineo follows the links.**

## What it does

| You ask | Lineo tells you |
|---|---|
| *What breaks if I drop `stg_payments.order_id`?* | every table, KPI and dashboard that would break, joins included |
| *How is `customer_lifetime_value` computed?* | each step, from the raw table to the final column: `amount` → `/100` → `SUM` |
| *Which columns contain personal data?* | the PII columns, where they flow, and which ones are not documented |
| *What does the `orders` table mean?* | a short description, what one row is, its keys and tests |
| *Where is "revenue"?* | `orders.amount`, even when no name contains the word |
| *How many orders per status?* | the numbers, with a read-only query that never shows personal values |

Use it in two ways:

- **In the browser**: a web copilot with diagrams, where you can import any dbt project.
- **In your own assistant**: an MCP server for any client (OpenCode, Cursor, VS Code, Codex, Claude…).

<table>
  <tr>
    <td width="50%"><img src="assets/screenshots/origin.png" alt="Origin question in dark mode: customer_lifetime_value comes from raw_payments, divided by 100 in stg_payments, then summed in customers"></td>
    <td width="50%"><img src="assets/screenshots/pii.png" alt="PII question: 6 personal-data columns in 3 tables, with where they flow and whether they are documented"></td>
  </tr>
  <tr>
    <td align="center"><sub><b>Origin</b> (dark mode): each step of the computation</sub></td>
    <td align="center"><sub><b>Personal data</b>: where it flows, what is undocumented</sub></td>
  </tr>
</table>

## How it works

```mermaid
flowchart LR
    A["dbt project<br/>manifest · catalog · SQL"] --> B["1 · Map<br/>dbt + SQLGlot"]
    B --> C[("Neo4j<br/>lineage graph")]
    C --> D["2 · Enrich<br/>descriptions · PII · vectors"]
    D --> C
    C --> E["3 · GraphRAG<br/>vector search + graph walk"]
    C --> F["4 · MCP server<br/>6 read-only tools"]
    E --> G["Web copilot<br/>answer + diagram"]
    F --> H["Any MCP client"]
```

1. **Map.** Lineo reads dbt's files and parses every model's SQL with SQLGlot. It builds an exact graph: tables, columns, keys, tests, column-to-column flows typed by transformation (`renamed`, `aggregated`, `derived`…), and the columns used to join or filter. No AI here.
2. **Enrich.** A small LLM writes a description, tags and a PII flag for each table and column, using facts from the graph. Each text gets an embedding for search by meaning.
3. **Answer.** Find the right elements (by name or meaning), walk the graph, and give the LLM only those facts. If the graph has no answer, Lineo says *"I don't know"*.

**The graph finds the facts, the LLM only phrases them.** That is why small, cheap models are enough.

## Results

34 questions on the demo project, written from the dbt SQL. All three systems use the same LLM and prompt; only the retrieval changes.

| | Classic RAG, human docs | Classic RAG, AI docs | **Lineo (GraphRAG)** |
|---|---|---|---|
| Right tables found | 0.41 | 0.56 | **0.97** |
| Right names in the answer | 0.47 | 0.54 | **0.96** |
| Faithfulness (RAGAS) | 0.67 | 0.77 | **0.93** |
| PII values leaked | 0 | 0 | 0 |

On the demo, Lineo also found 1 stale documented column and 4 PII columns missing from the docs. Full enrichment costs about 9k tokens, and re-runs cost nothing.

<details>
<summary>Full evaluation and method</summary>

Questions: 8 origin, 10 impact, 9 definition, 4 PII, and 3 out-of-scope questions whose right answer is "I don't know". Same `k = 3` for all systems.

- **Classic RAG, human docs**: vector search over `schema.yml` only (what you have without Lineo)
- **Classic RAG, AI docs**: vector search over the AI-enriched docs
- **Lineo**: hybrid search + graph walk

| Metric | Classic RAG, human docs | Classic RAG, AI docs | **Lineo** |
|---|---|---|---|
| Right tables found (exact) | 0.41 | 0.56 | **0.97** |
| Right names in the answer (exact) | 0.47 | 0.54 | **0.96** |
| Correct "I don't know" on out-of-scope | 1.00 | 1.00 | 1.00 |
| PII values leaked | 0 | 0 | 0 |
| Context recall (RAGAS) | 0.50 | 0.75 | **0.95** |
| Context precision (RAGAS) | 0.63 | 0.81 | **0.89** |
| Faithfulness (RAGAS) | 0.67 | 0.77 | **0.93** |
| Answer relevancy (RAGAS) | 0.42 | 0.61 | 0.65 |
| Factual correctness (RAGAS) | 0.49 | 0.61 | 0.63 |

Right names by question type: origin 0.44 / 0.54 / **0.96**, impact 0.38 / 0.50 / **1.00**, definition 0.50 / 0.50 / **0.89**, PII 0.65 / 0.75 / **1.00**. On the 5 dashboard and KPI questions, Lineo answers all 5 completely; classic RAG at most 1.

Caveats: the RAGAS judge is the same `gpt-4.1-mini` that answers, so RAGAS scores may be generous (the exact metrics use no LLM). Answer relevancy scores a correct "I don't know" as 0.

```bash
uv run python -m evaluation.run --ragas   # load the demo first; calls Azure OpenAI; logs to MLflow
```
</details>

## Security and privacy

- **No data values are sent to the LLM**: only names, types, SQL and documentation.
- **`run_sql` is guarded in code, not in the prompt**: one read-only statement, known tables only, no file or network access, no PII columns. 15 SQL attacks are tested and refused.
- **AI text never overwrites human documentation**: it is stored apart.
- Secrets live in `.env`, which is never committed.

## Development

```bash
uv run pytest
```

The code tests need the demo files. The graph and API tests also need Neo4j **with the demo loaded**; otherwise they are skipped, not failed. No test calls Azure, so tests are free. [CI](.github/workflows/ci.yml) builds the demo, lints and runs the tests on every push.

<details>
<summary>Project structure</summary>

```
lineo/
├── ingestion/     dbt files + SQLGlot → Neo4j graph
├── enrichment/    LLM descriptions, tags, PII, embeddings
├── graphrag/      retrieval, graph walk, answers
├── mcp_server/    MCP tools and the SQL guard
├── api/           FastAPI: graph tools over HTTP, project import, serves the web page
├── ui/            web copilot (HTML, CSS, vanilla JS, SVG; no build step)
├── evaluation/    34-question benchmark, exact metrics, RAGAS, MLflow
├── examples/      extra dbt YAML for the demo: 2 dashboards, 3 KPIs
├── tests/         pytest
└── assets/        logo, illustration, screenshots
```
</details>

<details>
<summary>Tech stack</summary>

| Layer | Tool |
|---|---|
| Source of truth | dbt (`manifest.json`, `catalog.json`) |
| SQL understanding | SQLGlot (column lineage, 30+ dialects, SQL safety) |
| Graph and vectors | Neo4j 5 |
| LLM | Azure OpenAI: `gpt-4.1-mini`, `text-embedding-3-small` |
| Tools | MCP Python SDK |
| Web | FastAPI, vanilla JS + SVG |
| Evaluation | RAGAS, MLflow |
| Tooling | uv, Docker Compose, pytest, GitHub Actions |
</details>

The web API has interactive docs at http://localhost:8000/docs. To refresh the screenshots, load the demo, start the web copilot and run `uv run --with playwright python assets/src/screenshots.py demo`.

## Next: a tool-agnostic Lineo

Today Lineo runs on dbt, Neo4j and Azure OpenAI. The idea needs none of them: *build an exact lineage graph, then let a small LLM phrase it.* The goal is one adapter per tool, all writing the same graph:

| Layer | Today | Next |
|---|---|---|
| Metadata | dbt | OpenLineage, SQL files and query logs, warehouse schemas |
| Dashboards | dbt exposures | Power BI, Looker, Metabase, Tableau |
| Warehouse for `run_sql` | DuckDB | PostgreSQL, Snowflake, BigQuery, Databricks |
| Graph store | Neo4j | other graph or vector stores |
| LLM | Azure OpenAI | OpenAI, Claude, Mistral, local models (Ollama) |

## Quickstart

**You need:** [uv](https://docs.astral.sh/uv/), Docker, and an Azure OpenAI resource (a small chat model and an embedding model). Azure is only used for descriptions, search by meaning and answers.

```bash
git clone https://github.com/Chaksterr/lineo.git && cd lineo
cp .env.example .env          # Neo4j password + Azure endpoint, key, deployment names
uv sync                       # Python 3.13 + dependencies
docker compose up -d          # Neo4j
uv run uvicorn api.app:app    # web copilot → http://localhost:8000
```

Lineo starts empty. Open http://localhost:8000, click **Choose a project**, then load a project or import a new one.

### Import your dbt project

1. In your dbt project, run `dbt docs generate`. It only reads the table structure; it rebuilds nothing.
2. In the web copilot, click **Import a project** and drop `target/manifest.json` (required) and `target/catalog.json` (recommended: without it, lineage stops at table level).
3. Click **Import**, wait for *Done*, then **Open the project**.

Any dbt project on any warehouse works: the SQL dialect is detected from the manifest. **Enrich with AI** calls Azure once per table (re-imports of unchanged tables are free, thanks to a cache).

<details>
<summary>From the command line</summary>

```bash
uv run python -m ingestion.load --target /path/to/your_project/target --reset   # or --dialect snowflake
uv run python -m enrichment.run
```

`run_sql` has no default database: set `DUCKDB_PATH=/path/to/warehouse.duckdb` in `.env` to enable it (DuckDB only for now).
</details>

<details>
<summary>Try it with the demo project (jaffle_shop)</summary>

The demo is dbt Labs' jaffle_shop on DuckDB, with 2 dashboards and 3 KPIs added. It is also needed for the full test suite.

```bash
git clone --depth 1 https://github.com/dbt-labs/jaffle_shop_duckdb.git data/jaffle_shop
cp examples/jaffle_shop/models/* data/jaffle_shop/models/
(cd data/jaffle_shop && uv run --project ../.. dbt build --profiles-dir . \
                     && uv run --project ../.. dbt docs generate --profiles-dir .)

uv run python -m ingestion.load --target data/jaffle_shop/target --reset
uv run python -m enrichment.run
```
</details>

### Use it from your assistant (MCP)

Lineo is a standard [MCP](https://modelcontextprotocol.io) server over stdio. Every client starts it with the same command; use absolute paths:

```bash
uv --directory /absolute/path/to/lineo run python -m mcp_server.server
```

<details>
<summary>Config for OpenCode, Cursor, VS Code, Codex, Gemini CLI, Claude</summary>

**OpenCode** (`opencode.json`):

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "lineo": {
      "type": "local",
      "command": ["uv", "--directory", "/absolute/path/to/lineo", "run", "python", "-m", "mcp_server.server"],
      "enabled": true
    }
  }
}
```

**Cursor, Gemini CLI, Claude Desktop, Windsurf** (`~/.cursor/mcp.json`, `~/.gemini/settings.json`, `claude_desktop_config.json`…). For **VS Code** (`.vscode/mcp.json`), use `"servers"` instead of `"mcpServers"`.

```json
{
  "mcpServers": {
    "lineo": {
      "command": "uv",
      "args": ["--directory", "/absolute/path/to/lineo", "run", "python", "-m", "mcp_server.server"]
    }
  }
}
```

**Codex CLI** (`~/.codex/config.toml`):

```toml
[mcp_servers.lineo]
command = "uv"
args = ["--directory", "/absolute/path/to/lineo", "run", "python", "-m", "mcp_server.server"]
```

**Claude Code**: `claude mcp add lineo -- uv --directory /absolute/path/to/lineo run python -m mcp_server.server`

**No assistant**: `npx @modelcontextprotocol/inspector uv --directory /absolute/path/to/lineo run python -m mcp_server.server`

If the client cannot find `uv`, give its full path (`which uv`).
</details>

| Tool | Answers |
|---|---|
| `search_tables` | *Where is revenue?* |
| `get_lineage` | *Where does X come from?* (each step, with its transformation and SQL) |
| `impact_analysis` | *What breaks if…?* (models, columns, joins, failing tests) |
| `explain_column` | *What does X mean?* (descriptions, keys, tests, stale-doc warning) |
| `find_pii` | *Where is personal data?* |
| `run_sql` | *Give me the numbers* (read-only, PII columns refused) |

All tools are read-only and return errors the model can act on, such as *"`stg_order` does not exist. Did you mean `stg_orders`?"*.
