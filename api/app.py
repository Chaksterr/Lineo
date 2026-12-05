"""API web Lineo : les mêmes outils que le serveur MCP, en HTTP/JSON, plus l'interface web (`ui/`).

Lancer :
    uv run uvicorn api.app:app --reload          # puis http://localhost:8000

Couche FINE comme `mcp_server/server.py` : la logique reste dans `mcp_server/tools.py`
et `graphrag/`. Ici seulement :
- `/api/overview` et `/api/graph` : ce dont l'interface a besoin pour DESSINER le graphe ;
- un endpoint par outil MCP de lecture du graphe (search, lineage, impact, explain, pii) ;
  pas de SQL ici : l'interface est un copilote de questions, `run_sql` reste réservé au MCP ;
- `/api/import` : charger un AUTRE projet dbt depuis l'interface (manifest.json + catalog.json) ;
- `/api/examples` : questions d'exemple construites à partir du projet chargé ;
- `/api/ask` : question (français ou anglais) → GraphRAG → réponse du LLM
  + le DIAGRAMME du morceau de graphe concerné (origine, impact ou PII), que l'interface dessine.
Erreurs prévues (nom inconnu) → HTTP 400 avec le message lisible.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from graphrag.retriever import ANSWER_SYSTEM_WEB, Hit, answer, retrieve
from api import importer
from mcp_server import tools

ROOT = Path(__file__).resolve().parent.parent
UI_DIR = ROOT / "ui"

app = FastAPI(title="Lineo", version="0.1.0", description="Lignée, impact et PII d'un projet dbt.")


@app.exception_handler(tools.ToolError)
@app.exception_handler(importer.ImportRefused)
async def _expected_error(_: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": str(exc)})


def _q(query: str, **params) -> list[dict]:
    return [dict(r) for r in tools.driver().execute_query(query, **params).records]


# ---------------------------------------------------------------------------
# Vue d'ensemble et graphe (pour l'interface)
# ---------------------------------------------------------------------------
@app.get("/api/overview")
def overview() -> dict:
    [counts] = _q(
        """CALL () { MATCH (t:Table) WHERE t.kind = 'model' RETURN count(t) AS models }
           CALL () { MATCH (t:Table) WHERE t.kind <> 'model' RETURN count(t) AS sources }
           CALL () { MATCH (c:Column) RETURN count(c) AS columns }
           CALL () { MATCH (c:Column {pii: true}) RETURN count(c) AS pii_columns }
           CALL () { MATCH (x:Test) RETURN count(x) AS tests }
           CALL () { MATCH (d:Dashboard) RETURN count(d) AS dashboards }
           CALL () { MATCH (m:Metric) RETURN count(m) AS metrics }
           CALL () { MATCH ()-[r:FLOWS_TO]->() RETURN count(r) AS column_flows }
           CALL () { MATCH (c:Column) WHERE c.ai_description IS NOT NULL RETURN count(c) AS ai_described }
           RETURN models, sources, columns, pii_columns, tests, dashboards, metrics, column_flows, ai_described"""
    )
    return counts | {"project": importer.current_project()}


@app.get("/api/graph")
def graph() -> dict:
    """Nœuds (tables, dashboards, métriques) et liens FEEDS : la carte de la plateforme."""
    nodes = _q(
        """MATCH (n) WHERE n:Table OR n:Dashboard OR n:Metric
           OPTIONAL MATCH (n)-[:HAS_COLUMN]->(c:Column)
           RETURN n.name AS name, toLower(labels(n)[0]) AS type,
                  CASE WHEN n:Metric THEN 'metric' ELSE n.kind END AS kind,
                  n.materialized AS materialized, coalesce(n.label, n.name) AS label,
                  coalesce(n.description, n.ai_description, '') AS description,
                  count(c) AS columns, count(CASE WHEN c.pii THEN 1 END) AS pii
           ORDER BY name"""
    )
    edges = _q(
        """MATCH (a)-[:FEEDS]->(b) WHERE (a:Table OR a:Metric) AND (b:Table OR b:Dashboard OR b:Metric)
           RETURN a.name AS source, b.name AS target ORDER BY source, target"""
    )
    return {"nodes": nodes, "edges": edges}


# ---------------------------------------------------------------------------
# Les outils MCP, en HTTP
# ---------------------------------------------------------------------------
@app.get("/api/node/{name}")
def node(name: str) -> dict:
    """Fiche d'une table, colonne, métrique ou dashboard."""
    [dash] = _q("MATCH (d:Dashboard {name: $n}) RETURN d{.*} AS d", n=name) or [None]
    if dash:
        d = dash["d"]
        sources = _q(
            f"""MATCH (x)-[:FEEDS*1..{tools.MAX_DEPTH}]->(:Dashboard {{name: $n}})
                RETURN DISTINCT x.name AS name, toLower(labels(x)[0]) AS type ORDER BY name""",
            n=name,
        )
        return {
            "node": d["name"],
            "type": "dashboard",
            "description": d.get("description"),
            "owner": d.get("owner"),
            "url": d.get("url"),
            "built_from": sources,
        }
    return tools.explain_column(name)


@app.get("/api/lineage/{name}")
def lineage(name: str, direction: Literal["upstream", "downstream", "both"] = "both") -> dict:
    return tools.get_lineage(name, direction)


@app.get("/api/impact/{name}")
def impact(name: str) -> dict:
    return tools.impact_analysis(name)


@app.get("/api/search")
def search(q: str, k: int = 8) -> dict:
    return tools.search_tables(q, k)


@app.get("/api/pii")
def pii(table: str | None = None) -> dict:
    return tools.find_pii(table)


class AskRequest(BaseModel):
    question: str = Field(min_length=3, max_length=1000)
    mode: Literal["graphrag", "vector"] = "graphrag"
    answer: bool = True  # False : seulement la recherche (pas d'appel au LLM de chat)


# Intention de la question : quel diagramme montrer. Mots en français et en anglais.
IMPACT_WORDS = ("cass", "impact", "supprim", "modifi", "chang", "renomm", "enlev", "retir",
                "break", "drop", "delet", "remov", "renam", "affect")
ORIGIN_WORDS = ("vient", "viennent", "origin", "calcul", "source", "proven", "construit", "lignée",
                "come", "comes", "computed", "calculated", "built", "derived", "lineage", "where does")
PII_WORDS = ("pii", "personnel", "rgpd", "personal", "gdpr", "privacy", "sensible", "sensitive")


def _intent(question: str) -> str:
    q = question.lower()
    if any(w in q for w in PII_WORDS):
        return "pii"
    if any(w in q for w in IMPACT_WORDS):
        return "impact"
    if any(w in q for w in ORIGIN_WORDS):
        return "origin"
    return "context"


def _reach(start: str, rel: dict[str, list[str]]) -> set[str]:
    out, stack = set(), list(rel.get(start, []))
    while stack:
        x = stack.pop()
        if x not in out:
            out.add(x)
            stack += rel.get(x, [])
    return out


def _diagram(question: str, hits: list[Hit]) -> dict | None:
    """Le morceau de graphe à dessiner pour cette question, avec un rôle par nœud :
    focus (le sujet), upstream (origine), impacted (casse), downstream (dépend), found (trouvé), pii."""
    if not hits:
        return None
    g = graph()
    parents: dict[str, list[str]] = {}
    children: dict[str, list[str]] = {}
    for e in g["edges"]:
        parents.setdefault(e["target"], []).append(e["source"])
        children.setdefault(e["source"], []).append(e["target"])

    intent = _intent(question)
    focus = hits[0].name  # le meilleur élément : nom cité tel quel, sinon le plus proche par le sens
    focus_table = focus.split(".")[0]
    found = {h.name.split(".")[0] for h in hits[:4]}
    roles: dict[str, str] = {}
    extra: dict = {}

    if intent == "pii":
        pii_tables = {n["name"] for n in g["nodes"] if n["pii"]}
        keep = set(pii_tables)
        for t in pii_tables:
            keep |= _reach(t, children)
        roles = {n: "pii" if n in pii_tables else "downstream" for n in keep}
        focus, focus_table = None, None
        extra["pii"] = tools.find_pii()
    else:
        up = _reach(focus_table, parents)
        down = _reach(focus_table, children)
        roles = {n: "upstream" for n in up} | {n: "downstream" for n in down}
        if intent == "impact":
            impact = tools.impact_analysis(focus)
            broken = [x if isinstance(x, str) else x["name"]
                      for k in ("broken_models", "broken_dashboards", "broken_metrics")
                      for x in impact.get(k, [])]
            # une colonne peut casser un modèle par une jointure sans être sur le chemin FEEDS direct
            for b in broken:
                roles[b] = "impacted"
            if focus != focus_table:  # colonne : on ne garde de l'amont que le strict nécessaire
                roles = {n: r for n, r in roles.items() if r != "upstream"}
            extra["impact"] = impact
        elif "." in focus:
            paths = tools.get_lineage(focus, "upstream").get("upstream_paths", [])
            extra["column_paths"] = paths
            on_path = {s["column"].split(".")[0] for p in paths for s in p}
            if on_path:  # origine d'une colonne : seulement les tables de son vrai chemin
                roles = {n: r for n, r in roles.items() if r != "upstream" or n in on_path}
        for f in found:
            roles.setdefault(f, "found")
        roles[focus_table] = "focus"

    names = set(roles)
    return {
        "intent": intent,
        "focus": focus,
        "nodes": [n | {"role": roles[n["name"]]} for n in g["nodes"] if n["name"] in names],
        "edges": [e for e in g["edges"] if e["source"] in names and e["target"] in names],
        **extra,
    }


@app.post("/api/ask")
def ask(body: AskRequest) -> dict:
    vector_only = body.mode == "vector"
    llm = tools.llm()
    if body.answer:
        text, r = answer(tools.driver(), llm, body.question, vector_only=vector_only,
                         system=ANSWER_SYSTEM_WEB)
    else:
        text, r = None, retrieve(tools.driver(), llm, body.question, vector_only=vector_only)
    llm.save_cache()
    try:
        diagram = _diagram(body.question, r.hits)
    except tools.ToolError:  # le diagramme est un bonus : la réponse reste utile sans lui
        diagram = None
    return {
        "question": body.question,
        "mode": body.mode,
        "answer": text,
        "hits": [{"name": h.name, "type": h.label.lower(), "score": round(h.score, 3), "why": h.why} for h in r.hits],
        "context": r.context,
        "diagram": diagram,
    }


# ---------------------------------------------------------------------------
# Importer un autre projet dbt (remplace celui qui est chargé)
# ---------------------------------------------------------------------------
@app.post("/api/import")
async def import_project(
    manifest: UploadFile = File(..., description="target/manifest.json"),
    catalog: UploadFile | None = File(None, description="target/catalog.json (optionnel)"),
    dialect: str = Form("auto"),
    enrich: bool = Form(True),
) -> dict:
    if dialect != "auto" and dialect not in set(importer.DIALECTS.values()):
        raise importer.ImportRefused(f"Unknown SQL dialect: {dialect}")
    return importer.start(await manifest.read(), await catalog.read() if catalog else None, dialect, enrich)


@app.get("/api/projects")
def projects() -> dict:
    """Projets déjà importés, et celui qui est chargé (aucun par défaut : l'utilisateur choisit)."""
    current = importer.current_project()
    return {"current": current["name"] if current else None, "saved": importer.saved_projects()}


@app.post("/api/projects/{name}/load")
def load_project(name: str, enrich: bool = True) -> dict:
    return importer.load_saved(name, enrich)


@app.post("/api/projects/unload")
def unload_project() -> dict:
    importer.unload()
    return {"current": None}


@app.get("/api/import/status")
def import_status() -> dict:
    return importer.status()


# ---------------------------------------------------------------------------
# Questions d'exemple tirées du projet chargé (pas des noms de jaffle_shop codés en dur)
# ---------------------------------------------------------------------------
EXAMPLES = {
    "fr": {
        "impact": ("Impact", "Qu'est-ce qui casse si je supprime {} ?"),
        "origin": ("Origine", "Comment est calculée {} ?"),
        "pii": ("PII", "Quelles colonnes contiennent des données personnelles ?"),
        "context": ("Contexte", "À quoi sert la table {} ?"),
    },
    "en": {
        "impact": ("Impact", "What breaks if I drop {}?"),
        "origin": ("Origin", "How is {} computed?"),
        "pii": ("PII", "Which columns contain personal data?"),
        "context": ("Context", "What is the {} table used for?"),
    },
}


@app.get("/api/examples")
def examples(lang: Literal["fr", "en"] = "en") -> list[list[str]]:
    def first(query: str) -> str | None:
        rows = _q(query)
        return rows[0]["name"] if rows else None

    # Impact : la colonne qui sert le plus à JOINDRE (le cas que le RAG classique rate), sinon le modèle
    # dont dépendent le plus d'éléments.
    impact = first("""MATCH (c:Column)-[:JOINS_ON]->(m:Table)
                      RETURN c.table + '.' + c.name AS name, count(DISTINCT m) AS n ORDER BY n DESC, name LIMIT 1""") \
        or first("""MATCH (t:Table {kind: 'model'})-[:FEEDS*1..6]->(x)
                    RETURN t.name AS name, count(DISTINCT x) AS n ORDER BY n DESC, name LIMIT 1""")
    # Origine : une colonne finale avec le plus long chemin, de préférence calculée (agrégée / dérivée).
    origin = first("""MATCH p=(:Column)-[:FLOWS_TO*1..6]->(c:Column) WHERE NOT (c)-[:FLOWS_TO]->()
                      WITH c, max(length(p)) AS len,
                           any(r IN collect(last(relationships(p)).type) WHERE r IN ['aggregated', 'derived']) AS calc
                      RETURN c.table + '.' + c.name AS name ORDER BY calc DESC, len DESC, name LIMIT 1""")
    # Contexte : le modèle final (sans modèle en aval) qui a le plus de colonnes.
    context = first("""MATCH (t:Table {kind: 'model'}) WHERE NOT (t)-[:FEEDS]->(:Table)
                       OPTIONAL MATCH (t)-[:HAS_COLUMN]->(c)
                       RETURN t.name AS name, count(c) AS n ORDER BY n DESC, name LIMIT 1""")
    has_pii = bool(_q("MATCH (c:Column {pii: true}) RETURN c LIMIT 1"))
    t = EXAMPLES[lang]
    out = []
    for key, value in (("impact", impact), ("origin", origin), ("pii", has_pii), ("context", context)):
        if value:
            label, text = t[key]
            out.append([label, text.format(value) if isinstance(value, str) else text])
    return out


@app.get("/api/health")
def health() -> dict:
    try:
        tools.driver()
    except Exception as e:  # Neo4j arrêté : l'interface l'affiche clairement
        raise HTTPException(503, f"Neo4j is not reachable: {e}") from e
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Interface web
# ---------------------------------------------------------------------------
app.mount("/static", StaticFiles(directory=UI_DIR), name="static")
app.mount("/assets", StaticFiles(directory=ROOT / "assets"), name="assets")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(UI_DIR / "index.html")
