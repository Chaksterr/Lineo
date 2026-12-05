"""Embeddings + index vectoriels dans Neo4j.

Un embedding transforme un texte en vecteur (liste de nombres). Deux textes de sens proche ont
des vecteurs proches. L'index vectoriel permet de retrouver, à partir d'une question, les tables et
colonnes dont le SENS est proche, même sans mot en commun (« chiffre d'affaires » → `amount`).
"""

from __future__ import annotations

from neo4j import Driver

from enrichment.llm import LLM


def _table_text(t) -> str:
    parts = [f"Table {t['name']} ({t['kind']})"]
    for d in (t["description"], t["ai_description"]):
        if d:
            parts.append(d)
    if t["tags"]:
        parts.append("Tags: " + ", ".join(sorted(t["tags"])))
    if t["columns"]:
        parts.append("Colonnes: " + ", ".join(sorted(t["columns"])))  # ordre stable (erreur 009)
    if t["metrics"]:
        parts.append("Métriques (KPI): " + ", ".join(sorted(t["metrics"])))
    if t["dashboards"]:
        parts.append("Dashboards: " + ", ".join(sorted(t["dashboards"])))
    return ". ".join(parts)


def _column_text(c) -> str:
    parts = [f"Colonne {c['table']}.{c['name']} ({c['data_type'] or 'type inconnu'})"]
    for d in (c["description"], c["ai_description"]):
        if d:
            parts.append(d)
    if c["tags"]:
        parts.append("Tags: " + ", ".join(c["tags"]))
    return ". ".join(parts)


def embed_all(driver: Driver, llm: LLM) -> dict[str, int]:
    tables = driver.execute_query(
        """MATCH (t:Table)
           OPTIONAL MATCH (t)-[:HAS_COLUMN]->(c:Column)
           WITH t, collect(c.name) AS columns
           OPTIONAL MATCH (t)-[:FEEDS]->(m:Metric)
           WITH t, columns, collect(m.label + ' = ' + m.formula) AS metrics
           OPTIONAL MATCH (t)-[:FEEDS]->(d:Dashboard)
           RETURN t.id AS id, t.name AS name, t.kind AS kind, t.description AS description,
                  t.ai_description AS ai_description, t.tags AS tags, columns, metrics,
                  collect(d.name) AS dashboards"""
    ).records
    columns = driver.execute_query(
        """MATCH (c:Column)
           RETURN c.id AS id, c.table AS table, c.name AS name, c.data_type AS data_type,
                  c.description AS description, c.ai_description AS ai_description, c.tags AS tags"""
    ).records

    for label, records, to_text in (("Table", tables, _table_text), ("Column", columns, _column_text)):
        texts = [to_text(r) for r in records]
        vectors = llm.embed(texts)
        # setNodeVectorProperty stocke le vecteur en float32 : 2x plus compact qu'une liste normale
        driver.execute_query(
            f"""UNWIND $rows AS row
                MATCH (n:{label} {{id: row.id}})
                SET n.embedding_text = row.text
                WITH n, row
                CALL db.create.setNodeVectorProperty(n, 'embedding', row.vector)""",
            rows=[
                {"id": r["id"], "text": t, "vector": v}
                for r, t, v in zip(records, texts, vectors, strict=True)
            ],
        )
        driver.execute_query(
            f"""CREATE VECTOR INDEX {label.lower()}_embedding IF NOT EXISTS
                FOR (n:{label}) ON n.embedding
                OPTIONS {{indexConfig: {{
                    `vector.dimensions`: {llm.dimensions},
                    `vector.similarity_function`: 'cosine'
                }}}}"""
        )
    driver.execute_query("CALL db.awaitIndexes(60)")
    llm.save_cache()
    return {"tables": len(tables), "columns": len(columns), "dimensions": llm.dimensions}


def semantic_search(driver: Driver, llm: LLM, question: str, label: str = "Column", k: int = 5):
    """Les k nœuds dont le sens est le plus proche de la question."""
    [vector] = llm.embed([question])
    return driver.execute_query(
        f"""CALL db.index.vector.queryNodes('{label.lower()}_embedding', $k, $vector)
            YIELD node, score
            RETURN coalesce(node.table + '.', '') + node.name AS name, round(score, 3) AS score""",
        k=k,
        vector=vector,
    ).records
