"""Écriture d'un `Project` dans Neo4j.

Principes :
- MERGE au lieu de CREATE → on peut relancer le chargement sans créer de doublons (idempotent).
- UNWIND → on envoie une liste entière en une seule requête au lieu d'une requête par élément.
- Contraintes d'unicité sur `id` → Neo4j refuse les doublons et crée un index (MERGE rapide).
"""

from __future__ import annotations

import os
from dataclasses import asdict

from dotenv import load_dotenv
from neo4j import Driver, GraphDatabase, NotificationDisabledClassification

from ingestion.column_lineage import LineageResult
from ingestion.manifest import Project

CONSTRAINTS = [
    "CREATE CONSTRAINT table_id IF NOT EXISTS FOR (n:Table) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT column_id IF NOT EXISTS FOR (n:Column) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT test_id IF NOT EXISTS FOR (n:Test) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT dashboard_id IF NOT EXISTS FOR (n:Dashboard) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT metric_id IF NOT EXISTS FOR (n:Metric) REQUIRE n.id IS UNIQUE",
]

MERGE_TABLES = """
UNWIND $rows AS row
MERGE (t:Table {id: row.id})
SET t.name = row.name, t.kind = row.kind, t.description = row.description,
    t.sql = row.sql, t.path = row.path, t.materialized = row.materialized,
    t.grain = row.grain, t.grain_source = row.grain_source, t.relation = row.relation
"""

MERGE_COLUMNS = """
UNWIND $rows AS row
MATCH (t:Table {id: row.table_id})
MERGE (c:Column {id: row.id})
SET c.name = row.name, c.table = t.name, c.data_type = row.data_type,
    c.description = row.description, c.in_warehouse = row.in_warehouse,
    c.documented = row.documented, c.is_primary_key = row.is_primary_key
MERGE (t)-[:HAS_COLUMN]->(c)
"""

MERGE_TESTS = """
UNWIND $rows AS row
MERGE (x:Test {id: row.id})
SET x.name = row.name, x.test_type = row.test_type, x.detail = row.detail
WITH x, row
// Un test vise une colonne si on la connaît, sinon toute la table.
OPTIONAL MATCH (c:Column {id: row.column_id})
OPTIONAL MATCH (t:Table {id: row.table_id})
WITH x, coalesce(c, t) AS target
WHERE target IS NOT NULL
MERGE (target)-[:TESTED_BY]->(x)
"""

MERGE_DASHBOARDS = """
UNWIND $rows AS row
MERGE (d:Dashboard {id: row.id})
SET d.name = row.name, d.kind = row.kind, d.description = row.description, d.url = row.url,
    d.owner = row.owner
"""

MERGE_METRICS = """
UNWIND $rows AS row
MERGE (m:Metric {id: row.id})
SET m.name = row.name, m.label = row.label, m.description = row.description,
    m.type = row.type, m.formula = row.formula
WITH m, row
UNWIND row.column_ids AS col_id
MATCH (c:Column {id: col_id})
MERGE (c)-[:COMPUTES]->(m)
"""

MERGE_FEEDS = """
UNWIND $rows AS row
MATCH (parent {id: row.parent}) WHERE parent:Table OR parent:Metric
MATCH (child {id: row.child}) WHERE child:Table OR child:Dashboard OR child:Metric
MERGE (parent)-[:FEEDS]->(child)
"""

MERGE_REFERENCES = """
UNWIND $rows AS row
MATCH (fk:Column {id: row.src})
MATCH (pk:Column {id: row.dst})
MERGE (fk)-[:REFERENCES]->(pk)
"""

# le type de transformation est une PROPRIÉTÉ de la relation
MERGE_FLOWS = """
UNWIND $rows AS row
MATCH (src:Column {id: row.src})
MATCH (dst:Column {id: row.dst})
MERGE (src)-[r:FLOWS_TO]->(dst)
SET r.type = row.type, r.functions = row.functions, r.expression = row.expression
"""

# Cypher n'accepte pas un type de relation en paramètre : une requête par type.
MERGE_JOINS_ON = """
UNWIND $rows AS row
MATCH (c:Column {id: row.column})
MATCH (t:Table {id: row.table})
MERGE (c)-[:JOINS_ON]->(t)
"""

MERGE_FILTERS = """
UNWIND $rows AS row
MATCH (c:Column {id: row.column})
MATCH (t:Table {id: row.table})
MERGE (c)-[:FILTERS]->(t)
"""


def get_driver() -> Driver:
    """Connexion à Neo4j avec les identifiants du fichier .env."""
    load_dotenv()
    return GraphDatabase.driver(
        os.environ.get("NEO4J_URI", "bolt://localhost:7687"),
        auth=(os.environ.get("NEO4J_USER", "neo4j"), os.environ["NEO4J_PASSWORD"]),
        # Masque « ce type de relation n'existe pas » (ex. FILTERS absent si aucun WHERE).
        # Les autres avertissements (performance, dépréciation…) restent visibles. Cf. erreur 003.
        notifications_disabled_classifications=[NotificationDisabledClassification.UNRECOGNIZED],
    )


def write_project(
    driver: Driver,
    project: Project,
    lineage: LineageResult | None = None,
    reset: bool = False,
) -> dict[str, int]:
    """Écrit le projet dans Neo4j et renvoie le nombre d'éléments présents ensuite."""
    if reset:
        driver.execute_query("MATCH (n) DETACH DELETE n")

    for query in CONSTRAINTS:
        driver.execute_query(query)

    # L'ordre compte : les colonnes et les liens ont besoin que les tables existent déjà.
    driver.execute_query(MERGE_TABLES, rows=[asdict(t) for t in project.tables])
    driver.execute_query(MERGE_DASHBOARDS, rows=[asdict(d) for d in project.dashboards])
    driver.execute_query(MERGE_COLUMNS, rows=[asdict(c) for c in project.columns])
    driver.execute_query(MERGE_METRICS, rows=[asdict(m) for m in project.metrics])
    driver.execute_query(MERGE_TESTS, rows=[asdict(t) for t in project.tests])
    driver.execute_query(MERGE_FEEDS, rows=[{"parent": p, "child": c} for p, c in project.feeds])
    driver.execute_query(MERGE_REFERENCES, rows=[{"src": s, "dst": d} for s, d in project.references])
    if lineage:
        driver.execute_query(MERGE_FLOWS, rows=[asdict(f) for f in lineage.flows])
        for kind, query in (("join", MERGE_JOINS_ON), ("filter", MERGE_FILTERS)):
            rows = [asdict(u) for u in lineage.usages if u.kind == kind]
            driver.execute_query(query, rows=rows)

    return count_graph(driver)


def count_graph(driver: Driver) -> dict[str, int]:
    records, _, _ = driver.execute_query(
        """
        CALL () { MATCH (n:Table) RETURN count(n) AS tables }
        CALL () { MATCH (n:Column) RETURN count(n) AS columns }
        CALL () { MATCH (n:Test) RETURN count(n) AS tests }
        CALL () { MATCH (n:Dashboard) RETURN count(n) AS dashboards }
        CALL () { MATCH (n:Metric) RETURN count(n) AS metrics }
        CALL () { MATCH ()-[r:FEEDS]->() RETURN count(r) AS feeds }
        CALL () { MATCH (n:Column {is_primary_key: true}) RETURN count(n) AS primary_keys }
        CALL () { MATCH ()-[r:REFERENCES]->() RETURN count(r) AS foreign_keys }
        CALL () { MATCH ()-[r:FLOWS_TO]->() RETURN count(r) AS column_flows }
        CALL () { MATCH ()-[r:JOINS_ON]->() RETURN count(r) AS joins_on }
        CALL () { MATCH ()-[r:FILTERS]->() RETURN count(r) AS filters }
        RETURN tables, columns, tests, dashboards, metrics, feeds, primary_keys, foreign_keys,
               column_flows, joins_on, filters
        """
    )
    return dict(records[0])
