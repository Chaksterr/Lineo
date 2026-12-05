"""Lecture d'un projet dbt : manifest.json (structure + docs) et catalog.json (vraies colonnes).

Sortie : un objet `Project` avec des listes simples (tables, colonnes, tests, liens),
indépendantes de Neo4j. On peut donc tester cette partie sans base de données.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from sqlglot import exp, parse_one
from sqlglot.errors import SqlglotError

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
    relation: str = ""  # nom PHYSIQUE dans l'entrepôt (alias dbt), ex. "patient" ; `name` reste unique
    grain: list[str] = field(default_factory=list)  # colonnes qui identifient une ligne, ex. ["order_id"]
    grain_source: str = ""  # primary_key | group_by | "" (inconnu)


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
    detail: str = ""  # paramètres lisibles : valeurs acceptées, colonne visée par relationships…


@dataclass
class Dashboard:
    id: str
    name: str
    kind: str  # dashboard | notebook | application…
    description: str
    url: str
    owner: str = ""


@dataclass
class Metric:
    """Indicateur dbt (KPI), ex. chiffre_affaires = SUM(orders.amount)."""

    id: str
    name: str
    label: str
    description: str
    type: str  # simple | ratio | derived | cumulative | conversion
    formula: str  # lisible, ex. « SUM(orders.amount) » ou « chiffre_affaires / nombre_commandes »
    column_ids: list[str] = field(default_factory=list)  # colonnes lues directement par la métrique


@dataclass
class Project:
    tables: list[Table] = field(default_factory=list)
    columns: list[Column] = field(default_factory=list)
    tests: list[Test] = field(default_factory=list)
    dashboards: list[Dashboard] = field(default_factory=list)
    metrics: list[Metric] = field(default_factory=list)
    feeds: list[tuple[str, str]] = field(default_factory=list)  # (parent_id, enfant_id)
    # clés étrangères : (colonne qui pointe, colonne pointée), tirées des tests `relationships`
    references: list[tuple[str, str]] = field(default_factory=list)


def _read_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def _unique_names(all_nodes: dict) -> dict[str, str]:
    """Nom affiché de chaque table : le nom dbt (celui de `ref()`), unique dans un projet.

    Le nom physique (alias) ne l'est pas : dans Tuva, `patient` désigne 4 tables de schémas différents.
    Une source qui porte le même nom qu'un modèle est préfixée par le nom de la source.
    """
    tables = {i: n for i, n in all_nodes.items() if n["resource_type"] in TABLE_TYPES}
    names = {i: n["name"] for i, n in tables.items()}
    taken = Counter(names.values())
    for i, n in tables.items():
        if n["resource_type"] == "source" and taken[names[i]] > 1:
            names[i] = f"{n['source_name']}__{n['name']}"
    return names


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

    names = _unique_names(all_nodes)

    # --- Tables + colonnes -------------------------------------------------
    for node_id, node in all_nodes.items():
        kind = node["resource_type"]
        if kind not in TABLE_TYPES or node.get("time_spine"):  # calendrier technique des métriques
            continue
        table_ids.add(node_id)
        project.tables.append(
            Table(
                id=node_id,
                name=names[node_id],
                kind=kind,
                description=node.get("description", ""),
                sql=node.get("raw_code", ""),
                path=node.get("original_file_path", ""),
                materialized=node.get("config", {}).get("materialized", kind),
                relation=node.get("alias") or node.get("identifier") or node["name"],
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
                detail=_test_detail(node.get("test_metadata") or {}),
            )
        )

    # --- Clés, puis grain (une ligne = quoi ?) -----------------------------------
    _add_keys(project, all_nodes, manifest["nodes"], table_ids, column_ids)
    _add_grain(project, all_nodes)

    # --- Dashboards (exposures dbt) -----------------------------------------
    for exp_id, exposure in manifest.get("exposures", {}).items():
        project.dashboards.append(
            Dashboard(
                id=exp_id,
                name=exposure.get("label") or exposure["name"],
                kind=exposure.get("type", ""),
                description=exposure.get("description", ""),
                url=exposure.get("url") or "",
                owner=(exposure.get("owner") or {}).get("name") or "",
            )
        )
        for parent_id in exposure.get("depends_on", {}).get("nodes", []):
            if parent_id in table_ids:
                project.feeds.append((parent_id, exp_id))

    # --- Métriques (KPI, couche sémantique dbt) ---------------------------------
    _add_metrics(project, manifest, all_nodes, table_ids, column_ids)

    return project


AGG_SQL = {"sum": "SUM", "count": "COUNT", "average": "AVG", "min": "MIN", "max": "MAX",
           "median": "MEDIAN", "sum_boolean": "SUM", "percentile": "PERCENTILE"}  # fmt: skip


def _add_metrics(project: Project, manifest: dict, all_nodes: dict, table_ids: set, column_ids: set) -> None:
    """Métriques dbt → formule lisible + liens : table → métrique, métrique → métrique.

    Une métrique « simple » agrège une mesure d'un semantic_model (lui-même posé sur un modèle) ;
    ratio et derived combinent d'autres métriques.
    """
    # mesure → (id du modèle, formule SQL, id de colonne si l'expression est une simple colonne)
    measures: dict[str, tuple[str, str, str | None]] = {}
    for sm in manifest.get("semantic_models", {}).values():
        model_id = next((n for n in sm.get("depends_on", {}).get("nodes", []) if n in table_ids), None)
        if model_id is None:
            continue
        table = _unique_names(all_nodes)[model_id]
        for m in sm.get("measures", []):
            expr = str(m.get("expr") or m["name"])
            col_id = f"{model_id}.{expr.lower()}"
            col_id = col_id if col_id in column_ids else None
            target = f"{table}.{expr}" if col_id else expr
            agg = m.get("agg", "")
            sql = f"COUNT(DISTINCT {target})" if agg == "count_distinct" else f"{AGG_SQL.get(agg, agg.upper())}({target})"
            measures[m["name"]] = (model_id, sql, col_id)

    metric_ids = set(manifest.get("metrics", {}))
    for metric_id, m in manifest.get("metrics", {}).items():
        params = m.get("type_params") or {}
        kind = m.get("type", "")
        names = lambda key: (params.get(key) or {}).get("name", "?")  # noqa: E731
        if kind == "simple" and params.get("measure"):
            _, formula, _ = measures.get(params["measure"]["name"], ("", params["measure"]["name"], None))
        elif kind == "ratio":
            formula = f"{names('numerator')} / {names('denominator')}"
        elif kind == "derived":
            formula = params.get("expr") or ""
        elif kind == "cumulative" and params.get("measure"):
            formula = f"cumul de {measures.get(params['measure']['name'], ('', params['measure']['name']))[1]}"
        else:
            formula = ""
        if m.get("filter") and (wheres := (m["filter"] or {}).get("where_filters")):
            formula += " WHERE " + " AND ".join(w.get("where_sql_template", "") for w in wheres)

        used = [measures[i["name"]] for i in params.get("input_measures", []) if i["name"] in measures]
        direct = kind in {"simple", "cumulative"}
        project.metrics.append(
            Metric(
                id=metric_id,
                name=m["name"],
                label=m.get("label") or m["name"],
                description=m.get("description", ""),
                type=kind,
                formula=formula,
                column_ids=sorted({c for _, _, c in used if c}) if direct else [],
            )
        )
        # Liens : modèle → métrique simple ; métrique → métrique qui la combine (ratio, derived)
        parents = {p for p in m.get("depends_on", {}).get("nodes", []) if p in metric_ids}
        if direct:
            parents |= {model_id for model_id, _, _ in used}
        project.feeds.extend((p, metric_id) for p in sorted(parents))


def _test_detail(meta: dict) -> str:
    """Paramètres d'un test, en texte court : « credit_card, coupon » ou « → customers.customer_id »."""
    kwargs = meta.get("kwargs") or {}
    if meta.get("name") == "accepted_values" and kwargs.get("values"):
        return ", ".join(str(v) for v in kwargs["values"])
    if meta.get("name") == "relationships" and kwargs.get("to") and kwargs.get("field"):
        return f"→ {_ref_name(kwargs['to'])}.{kwargs['field'].lower()}"
    return ""


def _add_grain(project: Project, all_nodes: dict) -> None:
    """Grain d'un modèle : ce qu'une ligne représente.

    1. la clé primaire si on la connaît (preuve la plus forte : testée unique + not_null) ;
    2. sinon les colonnes du GROUP BY du SELECT final (SQL compilé) ;
    3. sinon inconnu (laissé vide plutôt que deviné).
    """
    pks: dict[str, list[str]] = {}
    for c in project.columns:
        if c.is_primary_key:
            pks.setdefault(c.table_id, []).append(c.name)
    for t in project.tables:
        if t.id in pks:
            t.grain, t.grain_source = sorted(pks[t.id]), "primary_key"
        elif cols := group_by_columns(all_nodes[t.id].get("compiled_code") or ""):
            t.grain, t.grain_source = cols, "group_by"


def group_by_columns(sql: str, dialect: str = "duckdb") -> list[str]:
    """Colonnes du GROUP BY du SELECT le plus extérieur ([] si absent, calculé ou illisible)."""
    if not sql.strip():
        return []
    try:
        tree = parse_one(sql, dialect=dialect)
    except SqlglotError:
        return []
    if not isinstance(tree, exp.Select) or not (group := tree.args.get("group")):
        return []
    names = []
    for e in group.expressions:
        if isinstance(e, exp.Literal) and e.is_int:  # GROUP BY 1 → 1re colonne du SELECT
            idx = int(e.this) - 1
            if not 0 <= idx < len(tree.expressions):
                return []
            e = tree.expressions[idx]
            names.append(e.alias_or_name.lower())
        elif isinstance(e, exp.Column):
            names.append(e.name.lower())
        else:
            return []  # GROUP BY sur une expression : on ne devine pas
    return [n for n in names if n] if all(names) else []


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
    # `to: ref('customers')` désigne le NOM dbt du modèle (pas son nom physique, qui peut différer)
    names_to_ids = {all_nodes[i]["name"]: i for i in table_ids if all_nodes[i]["resource_type"] != "source"}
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
