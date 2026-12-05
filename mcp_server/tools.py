"""Logique des outils Lineo : fonctions Python normales, testables sans MCP.

`server.py` ne fait que les exposer en MCP. Règles communes :
- lecture seule, réponses déterministes (sauf `search_tables`, qui utilise des embeddings) ;
- sorties compactes et structurées (un LLM les lit : pas de gros dump) ;
- erreurs utiles : nom inconnu → suggestions « vouliez-vous dire… ».
"""

from __future__ import annotations

import difflib
import os
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv
from neo4j import Driver

from enrichment.llm import LLM
from graphrag.retriever import _column_kpis, _name_hits, _rerank_with_neighbors, _vector_hits
from ingestion.neo4j_writer import get_driver
from mcp_server.sql_guard import run_safe_sql

MAX_DEPTH = 10


class ToolError(ValueError):
    """Erreur renvoyée telle quelle à l'IA : le message doit l'aider à se corriger."""


@lru_cache(maxsize=1)
def driver() -> Driver:
    d = get_driver()
    d.verify_connectivity()
    return d


@lru_cache(maxsize=1)
def llm() -> LLM:
    return LLM()


# ---------------------------------------------------------------------------
# Résolution d'un nom (« stg_orders », « stg_orders.order_id », « order_id »)
# ---------------------------------------------------------------------------
def resolve(name: str) -> dict:
    """Trouve la table ou la colonne désignée. Lève ToolError avec des suggestions sinon."""
    key = name.strip().strip("`\"'").lower()
    records = (
        driver()
        .execute_query(
            """MATCH (n) WHERE (n:Table AND toLower(n.name) = $k)
                        OR (n:Column AND toLower(n.table + '.' + n.name) = $k)
                        OR (n:Metric AND (toLower(n.name) = $k OR toLower(n.label) = $k))
           RETURN n.id AS id, labels(n)[0] AS label, coalesce(n.table + '.', '') + n.name AS name""",
            k=key,
        )
        .records
    )
    if not records and "." not in key:  # nom de colonne seul : « customer_lifetime_value »
        records = (
            driver()
            .execute_query(
                """MATCH (n:Column) WHERE toLower(n.name) = $k
               RETURN n.id AS id, 'Column' AS label, n.table + '.' + n.name AS name""",
                k=key,
            )
            .records
        )
        if len(records) > 1:
            raise ToolError(
                f"« {name} » est ambigu : précise la table. Candidats : "
                + ", ".join(sorted(r["name"] for r in records))
            )
    if not records:
        all_names = [
            r["name"]
            for r in driver()
            .execute_query(
                """MATCH (n) WHERE n:Table OR n:Column OR n:Metric
               RETURN coalesce(n.table + '.', '') + n.name AS name"""
            )
            .records
        ]
        close = difflib.get_close_matches(key, all_names, n=3, cutoff=0.6)
        hint = f" Vouliez-vous dire : {', '.join(close)} ?" if close else ""
        raise ToolError(f"« {name} » n'existe pas dans le graphe.{hint}")
    return dict(records[0])


def _desc(n: dict) -> str:
    return n.get("description") or n.get("ai_description") or ""


# ---------------------------------------------------------------------------
# 1. search_tables
# ---------------------------------------------------------------------------
def search_tables(query: str, k: int = 5) -> dict:
    k = max(1, min(k, 20))
    [vector] = llm().embed([query])
    seeds = _name_hits(driver(), query) + _vector_hits(driver(), vector, k * 2)
    hits = _rerank_with_neighbors(driver(), vector, seeds, k)
    llm().save_cache()
    details = {
        r["id"]: r
        for r in driver()
        .execute_query(
            """MATCH (n) WHERE n.id IN $ids
           RETURN n.id AS id, n.description AS description, n.ai_description AS ai_description,
                  n.data_type AS data_type, n.pii AS pii""",
            ids=[h.id for h in hits],
        )
        .records
    }
    return {
        "query": query,
        "results": [
            {
                "name": h.name,
                "type": h.label.lower(),
                "score": h.score,
                "description": _desc(details[h.id]),
                **({"data_type": details[h.id]["data_type"]} if h.label == "Column" else {}),
                **({"pii": True} if details[h.id]["pii"] else {}),
            }
            for h in hits
        ],
    }


# ---------------------------------------------------------------------------
# 2. get_lineage
# ---------------------------------------------------------------------------
def _column_paths(col_id: str, upstream: bool) -> list[list[dict]]:
    pattern = (
        f"(far:Column)-[:FLOWS_TO*1..{MAX_DEPTH}]->(c:Column {{id: $id}}) WHERE NOT ()-[:FLOWS_TO]->(far)"
        if upstream
        else f"(c:Column {{id: $id}})-[:FLOWS_TO*1..{MAX_DEPTH}]->(far:Column) WHERE NOT (far)-[:FLOWS_TO]->()"
    )
    records = (
        driver()
        .execute_query(
            f"""MATCH p={pattern}
            RETURN [n IN nodes(p) | n.table + '.' + n.name] AS names,
                   [r IN relationships(p) | [r.type, r.expression]] AS steps""",
            id=col_id,
        )
        .records
    )
    paths = []
    for r in records:
        path = [{"column": r["names"][0]}]
        for name, (rtype, expr) in zip(r["names"][1:], r["steps"], strict=True):
            step = {"column": name, "transformation": rtype}
            if expr:
                step["expression"] = expr
            path.append(step)
        paths.append(path)
    return sorted(paths, key=lambda p: [s["column"] for s in p])


def _table_neighbors(table_id: str, upstream: bool) -> list[dict]:
    pattern = (
        f"(x)-[:FEEDS*1..{MAX_DEPTH}]->(t:Table {{id: $id}})"
        if upstream
        else f"(t:Table {{id: $id}})-[:FEEDS*1..{MAX_DEPTH}]->(x)"
    )
    records = (
        driver()
        .execute_query(
            f"""MATCH p={pattern}
            RETURN x.name AS name, labels(x)[0] AS type, x.kind AS kind, min(length(p)) AS distance
            ORDER BY distance, name""",
            id=table_id,
        )
        .records
    )
    return [
        {"name": r["name"], "type": r["type"].lower(), "kind": r["kind"], "distance": r["distance"]}
        for r in records
    ]


def get_lineage(name: str, direction: str = "upstream") -> dict:
    if direction not in {"upstream", "downstream", "both"}:
        raise ToolError("direction doit valoir 'upstream', 'downstream' ou 'both'.")
    node = resolve(name)
    if node["label"] == "Metric":
        return {"node": node["name"], "type": "metric", "direction": direction, **_metric_card(node["id"])}
    out: dict = {"node": node["name"], "type": node["label"].lower(), "direction": direction}
    for d in ("upstream", "downstream"):
        if direction in (d, "both"):
            if node["label"] == "Table":
                out[d] = _table_neighbors(node["id"], upstream=(d == "upstream"))
            else:
                out[d + "_paths"] = _column_paths(node["id"], upstream=(d == "upstream"))
    return out


# ---------------------------------------------------------------------------
# 3. impact_analysis
# ---------------------------------------------------------------------------
def impact_analysis(name: str) -> dict:
    node = resolve(name)
    if node["label"] == "Table":
        downstream = _table_neighbors(node["id"], upstream=False)
        models = [x for x in downstream if x["type"] == "table"]
        dashboards = [x for x in downstream if x["type"] == "dashboard"]
        metrics = [x["name"] for x in downstream if x["type"] == "metric"]
        pii = (
            driver()
            .execute_query(
                """MATCH (t:Table)-[:HAS_COLUMN]->(c:Column {pii: true}) WHERE t.name IN $names
               RETURN c.table + '.' + c.name AS col ORDER BY col""",
                names=[m["name"] for m in models],
            )
            .records
        )
        return {
            "node": node["name"],
            "type": "table",
            "summary": (
                f"Supprimer ou modifier {node['name']} casse {len(models)} modèle(s)"
                f", {len(dashboards)} dashboard(s) et {len(metrics)} métrique(s)."
            ),
            "broken_models": models,
            "broken_dashboards": dashboards,
            "broken_metrics": metrics,
            "pii_columns_in_impacted_models": [r["col"] for r in pii],
        }

    if node["label"] == "Metric":
        card = _metric_card(node["id"])
        return {
            "node": node["name"],
            "type": "metric",
            "summary": f"Modifier {node['name']} change {len(card['used_by_metrics'])} autre(s) métrique(s).",
            "broken_metrics": card["used_by_metrics"],
        }

    rec = (
        driver()
        .execute_query(
            f"""
        MATCH (c:Column {{id: $id}})
        OPTIONAL MATCH (c)-[:FLOWS_TO*1..{MAX_DEPTH}]->(d:Column)
        WITH c, collect(DISTINCT d) AS desc
        CALL (c, desc) {{
            UNWIND desc + [c] AS x
            OPTIONAL MATCH (x)-[u:JOINS_ON|FILTERS]->(m:Table)
            RETURN collect(DISTINCT CASE WHEN m IS NULL THEN null ELSE
                   {{model: m.name, usage: toLower(type(u)), via: x.table + '.' + x.name}} END) AS usages
        }}
        CALL (c, desc) {{
            UNWIND desc + [c] AS x
            OPTIONAL MATCH (x)-[:TESTED_BY]->(t:Test)
            RETURN collect(DISTINCT t.name) AS tests
        }}
        OPTIONAL MATCH (fk:Column)-[:REFERENCES]->(c)
        RETURN [d IN desc | {{column: d.table + '.' + d.name, pii: coalesce(d.pii, false)}}] AS columns,
               usages, tests, collect(DISTINCT fk.table + '.' + fk.name) AS foreign_keys
        """,
            id=node["id"],
        )
        .records[0]
    )

    columns = sorted(rec["columns"], key=lambda x: x["column"])
    usages = sorted(rec["usages"], key=lambda x: (x["model"], x["via"]))
    kpi = _column_kpis(driver(), node["id"])
    models = sorted({c["column"].split(".")[0] for c in columns} | {u["model"] for u in usages})
    return {
        "node": node["name"],
        "type": "column",
        "summary": (
            f"Supprimer {node['name']} touche {len(columns)} colonne(s) en aval et casse "
            f"{len(models)} modèle(s) : {', '.join(models) or 'aucun'}."
        ),
        "broken_models": models,
        "downstream_columns": columns,
        "used_in_joins_or_filters": usages,
        "failing_tests": sorted(rec["tests"]),
        "foreign_keys_pointing_here": sorted(rec["foreign_keys"]),
        "broken_metrics": sorted(m.split(" = ")[0] for m in kpi["metrics"]),
        "broken_dashboards": sorted(kpi["dashboards"]),
    }


# ---------------------------------------------------------------------------
# 4. explain_column (accepte aussi une table)
# ---------------------------------------------------------------------------
def _metric_card(metric_id: str) -> dict:
    """Formule d'une métrique, ce qu'elle lit (tables, colonnes, autres métriques) et qui l'utilise."""
    rec = (
        driver()
        .execute_query(
            f"""MATCH (m:Metric {{id: $id}})
            OPTIONAL MATCH (src)-[:FEEDS*1..{MAX_DEPTH}]->(m)
            WITH m, collect(DISTINCT CASE WHEN src:Table THEN src.name END) AS tables,
                    collect(DISTINCT CASE WHEN src:Metric THEN src.name + ' = ' + src.formula END) AS inputs
            OPTIONAL MATCH (m)<-[:FEEDS*0..{MAX_DEPTH}]-(:Metric)<-[:COMPUTES]-(c:Column)
            WITH m, tables, inputs, collect(DISTINCT c.table + '.' + c.name) AS columns
            OPTIONAL MATCH (m)-[:FEEDS*1..{MAX_DEPTH}]->(user:Metric)
            RETURN m, tables, inputs, columns, collect(DISTINCT user.name) AS users""",
            id=metric_id,
        )
        .records[0]
    )
    m = rec["m"]
    return {
        "label": m.get("label"),
        "metric_type": m.get("type"),
        "formula": m.get("formula"),
        "description": m.get("description") or None,
        "built_from_metrics": sorted(rec["inputs"]) or None,
        "tables": sorted(rec["tables"]),
        "columns": sorted(rec["columns"]),
        "used_by_metrics": sorted(rec["users"]),
    }


def explain_column(name: str) -> dict:
    node = resolve(name)
    if node["label"] == "Metric":
        return {"node": node["name"], "type": "metric", **_metric_card(node["id"])}
    if node["label"] == "Table":
        rec = (
            driver()
            .execute_query(
                """MATCH (t:Table {id: $id}) OPTIONAL MATCH (t)-[:HAS_COLUMN]->(c:Column)
               WITH t, c ORDER BY c.name
               RETURN t, collect({name: c.name, data_type: c.data_type,
                                  description: coalesce(c.description, c.ai_description),
                                  primary_key: c.is_primary_key, pii: c.pii}) AS columns""",
                id=node["id"],
            )
            .records[0]
        )
        t = rec["t"]
        return {
            "node": t["name"],
            "type": "table",
            "kind": t["kind"],
            "materialized": t.get("materialized"),
            "description": t.get("description") or None,
            "ai_description": t.get("ai_description"),
            "tags": t.get("tags"),
            "grain": t.get("grain") or None,  # une ligne = une valeur de ces colonnes
            "columns": rec["columns"],
        }

    rec = (
        driver()
        .execute_query(
            """MATCH (t:Table)-[:HAS_COLUMN]->(c:Column {id: $id})
           OPTIONAL MATCH (c)-[:TESTED_BY]->(x:Test)
           OPTIONAL MATCH (c)-[:REFERENCES]->(pk:Column)
           OPTIONAL MATCH (fk:Column)-[:REFERENCES]->(c)
           RETURN c, t.name AS table, collect(DISTINCT x.test_type + CASE WHEN coalesce(x.detail, '') = '' THEN '' ELSE ' (' + x.detail + ')' END) AS tests,
                  collect(DISTINCT pk.table + '.' + pk.name) AS references,
                  collect(DISTINCT fk.table + '.' + fk.name) AS referenced_by""",
            id=node["id"],
        )
        .records[0]
    )
    c = rec["c"]
    out = {
        "node": node["name"],
        "type": "column",
        "table": rec["table"],
        "data_type": c.get("data_type"),
        "description": c.get("description") or None,
        "ai_description": c.get("ai_description"),
        "tags": c.get("tags"),
        "pii": bool(c.get("pii")),
        "primary_key": bool(c.get("is_primary_key")),
        "foreign_key_to": rec["references"] or None,
        "referenced_by": rec["referenced_by"] or None,
        "tests": sorted(rec["tests"]) or None,
        "origin_paths": _column_paths(node["id"], upstream=True) or "colonne source",
    }
    if c.get("pii"):
        out["pii_category"] = c.get("pii_category")
    if c.get("in_warehouse") is False:
        out["warning"] = "Documentée dans dbt mais absente de la base : documentation obsolète."
    return {k: v for k, v in out.items() if v is not None}


# ---------------------------------------------------------------------------
# 5. find_pii
# ---------------------------------------------------------------------------
def find_pii(table: str | None = None) -> dict:
    table_name = None
    if table:
        node = resolve(table)
        if node["label"] != "Table":
            raise ToolError(f"« {table} » est une colonne : donne un nom de table.")
        table_name = node["name"]
    records = (
        driver()
        .execute_query(
            """MATCH (c:Column {pii: true}) WHERE $t IS NULL OR c.table = $t
           OPTIONAL MATCH (c)-[:FLOWS_TO]->(d:Column)
           RETURN c.table AS table, c.name AS column, c.pii_category AS category,
                  c.description IS NOT NULL AND c.description CONTAINS 'PII' AS documented_as_pii,
                  collect(d.table + '.' + d.name) AS flows_to
           ORDER BY table, column""",
            t=table_name,
        )
        .records
    )
    # Copies directes d'une colonne PII que l'IA n'a pas marquées : à vérifier par un humain
    suspects = (
        driver()
        .execute_query(
            f"""MATCH p=(s:Column {{pii: true}})-[:FLOWS_TO*1..{MAX_DEPTH}]->(c:Column)
            WHERE coalesce(c.pii, false) = false
              AND all(r IN relationships(p) WHERE r.type IN ['direct', 'renamed'])
              AND ($t IS NULL OR c.table = $t)
            RETURN DISTINCT c.table + '.' + c.name AS column, s.table + '.' + s.name AS copied_from""",
            t=table_name,
        )
        .records
    )
    found = [dict(r) for r in records]
    return {
        "scope": table_name or "toutes les tables",
        "summary": (
            f"{len(found)} colonne(s) PII dans {len({r['table'] for r in found})} table(s) ; "
            f"{sum(not r['documented_as_pii'] for r in found)} non documentée(s) comme PII."
        ),
        "pii_columns": found,
        "suspected_pii_by_lineage": [dict(r) for r in suspects],
        "note": "Seuls les noms de colonnes sont renvoyés, jamais les valeurs.",
    }


# ---------------------------------------------------------------------------
# 6. run_sql
# ---------------------------------------------------------------------------
def _pii_columns() -> set[tuple[str, str]]:
    return {
        (r["t"].lower(), r["c"].lower())
        for r in driver()
        # nom PHYSIQUE de la table : c'est lui qu'on trouve dans le SQL envoyé à l'entrepôt
        .execute_query("MATCH (t:Table)-[:HAS_COLUMN]->(c:Column {pii: true}) "
                       "RETURN coalesce(t.relation, t.name) AS t, c.name AS c")
        .records
    }


def run_sql(query: str, limit: int = 100) -> dict:
    load_dotenv()
    if not os.environ.get("DUCKDB_PATH"):
        raise ToolError(
            "run_sql n'est pas configuré : mettre DUCKDB_PATH=/chemin/entrepot.duckdb dans .env "
            "(seul DuckDB est pris en charge pour l'instant)."
        )
    db_path = Path(os.environ["DUCKDB_PATH"])
    return run_safe_sql(query, db_path=db_path, pii_columns=_pii_columns(), limit=limit)
