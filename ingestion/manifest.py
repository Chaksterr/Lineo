"""Lecture d'un projet dbt : manifest.json (structure + docs) et catalog.json (vraies colonnes).

Sortie : un objet `Project` avec des listes simples (tables, colonnes, tests, liens),
indépendantes de Neo4j. On peut donc tester cette partie sans base de données.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

# Types de nœuds dbt qu'on considère comme des « tables »
TABLE_TYPES = {"model", "seed", "snapshot", "source"}


@dataclass
class Table:
    id: str  # ex. "model.jaffle_shop.stg_orders"
    name: str  # ex. "stg_orders"
    kind: str  # model | seed | snapshot | source
    description: str
    sql: str  # code SQL brut (vide pour seeds/sources)
    path: str  # fichier d'origine
    materialized: str  # table | view | seed | source…


@dataclass
class Column:
    id: str  # ex. "model.jaffle_shop.stg_orders.order_id"
    table_id: str
    name: str
    data_type: str  # vient de catalog.json ("" si inconnu)
    description: str  # vient de manifest.json ("" si non documentée)
    in_warehouse: bool  # existe vraiment dans la base (catalog)
    documented: bool  # décrite dans schema.yml (manifest)
    is_primary_key: bool = False  # déduit des tests unique + not_null (ou d'une contrainte dbt)


@dataclass
class Test:
    id: str
    name: str
    test_type: str  # unique | not_null | accepted_values | relationships…
    table_id: str
    column_id: str | None  # None si le test porte sur toute la table


@dataclass
class Dashboard:
    id: str
    name: str
    kind: str  # dashboard | notebook | application…
    description: str
    url: str


@dataclass
class Project:
    tables: list[Table] = field(default_factory=list)
    columns: list[Column] = field(default_factory=list)
    tests: list[Test] = field(default_factory=list)
    dashboards: list[Dashboard] = field(default_factory=list)
    feeds: list[tuple[str, str]] = field(default_factory=list)  # (parent_id, enfant_id)
    # clés étrangères : (colonne qui pointe, colonne pointée), tirées des tests `relationships`
    references: list[tuple[str, str]] = field(default_factory=list)


def _read_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def load_project(target_dir: str | Path) -> Project:
    """Lit `target/manifest.json` (obligatoire) et `target/catalog.json` (optionnel)."""
    target = Path(target_dir)
    manifest = _read_json(target / "manifest.json")
    catalog_path = target / "catalog.json"
    catalog = _read_json(catalog_path) if catalog_path.exists() else {"nodes": {}, "sources": {}}

    # Dans le manifest, les sources sont rangées à part des autres nœuds : on les réunit.
    all_nodes = {**manifest["nodes"], **manifest.get("sources", {})}
    catalog_nodes = {**catalog.get("nodes", {}), **catalog.get("sources", {})}

    project = Project()
    table_ids: set[str] = set()

    # --- Tables + colonnes -------------------------------------------------
    for node_id, node in all_nodes.items():
        kind = node["resource_type"]
        if kind not in TABLE_TYPES:
            continue
        table_ids.add(node_id)
        project.tables.append(
            Table(
                id=node_id,
                name=node.get("alias") or node["name"],
                kind=kind,
                description=node.get("description", ""),
                sql=node.get("raw_code", ""),
                path=node.get("original_file_path", ""),
                materialized=node.get("config", {}).get("materialized", kind),
            )
        )

        # Colonnes : union de ce qui est documenté (manifest) et de ce qui existe (catalog).
        # Noms en minuscules : certains entrepôts (Snowflake) renvoient des MAJUSCULES.
        documented = {c.lower(): v for c, v in node.get("columns", {}).items()}
        real = {c.lower(): v for c, v in catalog_nodes.get(node_id, {}).get("columns", {}).items()}
        for col_name in sorted(documented.keys() | real.keys()):
            doc = documented.get(col_name, {})
            project.columns.append(
                Column(
                    id=f"{node_id}.{col_name}",
                    table_id=node_id,
                    name=col_name,
                    data_type=real.get(col_name, {}).get("type", "") or doc.get("data_type") or "",
                    description=doc.get("description", ""),
                    in_warehouse=col_name in real,
                    documented=col_name in documented,
                )
            )

    column_ids = {c.id for c in project.columns}

    # --- Lignée table -> table --------------------------------------------
    # parent_map existe pour tous les nœuds (liste vide si aucun parent) : cf. erreur 001.
    for child_id, parents in manifest.get("parent_map", {}).items():
        if child_id not in table_ids:
            continue
        for parent_id in parents:
            if parent_id in table_ids:
                project.feeds.append((parent_id, child_id))

    # --- Tests ------------------------------------------------------------
    for node_id, node in manifest["nodes"].items():
        if node["resource_type"] != "test":
            continue
        table_id = node.get("attached_node") or next(
            (p for p in node.get("depends_on", {}).get("nodes", []) if p in table_ids), None
        )
        if table_id is None:  # test singulier qui ne vise aucune table connue
            continue
        col = (node.get("column_name") or "").lower()
        column_id = f"{table_id}.{col}" if col and f"{table_id}.{col}" in column_ids else None
        project.tests.append(
            Test(
                id=node_id,
                name=node["name"],
                test_type=(node.get("test_metadata") or {}).get("name", "singular"),
                table_id=table_id,
                column_id=column_id,
            )
        )

    # --- Clés ----------------------------------------------------------------
    _add_keys(project, all_nodes, manifest["nodes"], table_ids, column_ids)

    # --- Dashboards (exposures dbt) -----------------------------------------
    for exp_id, exp in manifest.get("exposures", {}).items():
        project.dashboards.append(
            Dashboard(
                id=exp_id,
                name=exp.get("label") or exp["name"],
                kind=exp.get("type", ""),
                description=exp.get("description", ""),
                url=exp.get("url") or "",
            )
        )
        for parent_id in exp.get("depends_on", {}).get("nodes", []):
            if parent_id in table_ids:
                project.feeds.append((parent_id, exp_id))

    return project


def _ref_name(ref_text: str) -> str:
    """ "ref('customers')" -> "customers" ; "source('shop', 'orders')" -> "orders"."""
    inside = ref_text[ref_text.find("(") + 1 : ref_text.rfind(")")]
    return inside.split(",")[-1].strip().strip("'\"")


def _add_keys(
    project: Project, all_nodes: dict, manifest_nodes: dict, table_ids: set[str], column_ids: set[str]
) -> None:
    """Clés primaires (unique + not_null, ou contrainte primary_key) et clés étrangères (relationships)."""
    tests_per_column: dict[str, set[str]] = {}
    for t in project.tests:
        if t.column_id:
            tests_per_column.setdefault(t.column_id, set()).add(t.test_type)

    pk_ids = {cid for cid, types in tests_per_column.items() if {"unique", "not_null"} <= types}

    # Contraintes déclarées dans dbt (dbt >= 1.5) : au niveau colonne ou au niveau modèle.
    for node_id in table_ids:
        node = all_nodes[node_id]
        for col_name, col in node.get("columns", {}).items():
            if any(c.get("type") == "primary_key" for c in col.get("constraints", [])):
                pk_ids.add(f"{node_id}.{col_name.lower()}")
        for c in node.get("constraints", []):
            if c.get("type") == "primary_key":
                pk_ids.update(f"{node_id}.{col.lower()}" for col in c.get("columns", []))

    for col in project.columns:
        col.is_primary_key = col.id in pk_ids

    # Tests `relationships` : orders.customer_id doit exister dans customers.customer_id
    names_to_ids = {all_nodes[i].get("alias") or all_nodes[i]["name"]: i for i in table_ids}
    for node in manifest_nodes.values():
        meta = node.get("test_metadata") or {}
        if node["resource_type"] != "test" or meta.get("name") != "relationships":
            continue
        kwargs = meta.get("kwargs", {})
        from_table = node.get("attached_node")
        to_table = names_to_ids.get(_ref_name(kwargs.get("to", "")))
        from_col = f"{from_table}.{(kwargs.get('column_name') or node.get('column_name') or '').lower()}"
        to_col = f"{to_table}.{(kwargs.get('field') or '').lower()}"
        if from_col in column_ids and to_col in column_ids:
            project.references.append((from_col, to_col))
