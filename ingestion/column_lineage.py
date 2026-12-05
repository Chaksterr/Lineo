"""Lignée colonne par colonne avec SQLGlot.

dbt sait que `customers` dépend de `stg_orders` (niveau table), mais pas QUELLE colonne vient de
QUELLE colonne, ni COMMENT. SQLGlot lit le SQL compilé de chaque modèle et produit :

1. des flux colonne -> colonne, avec le type de transformation :
     direct      select status                          (copie)
     renamed     select user_id as customer_id          (même valeur, autre nom)
     aggregated  count(order_id) as number_of_orders    (SUM, COUNT, MIN, MAX…)
     derived     sum(case when … then amount end)       (calcul, condition)
2. les colonnes utilisées seulement pour JOINDRE (JOIN … ON) ou FILTRER (WHERE, HAVING) :
   elles n'apparaissent pas dans le résultat, mais le modèle casse sans elles.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from sqlglot import exp, parse_one
from sqlglot.errors import SqlglotError
from sqlglot.lineage import Node, lineage
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, build_scope
from sqlglot.schema import MappingSchema

# Du plus simple au plus fort : quand plusieurs chemins existent, on garde le plus fort.
TRANSFORM_RANK = {"direct": 0, "renamed": 1, "aggregated": 2, "derived": 3}


@dataclass
class ColumnFlow:
    src: str  # id colonne source
    dst: str  # id colonne produite
    type: str  # direct | renamed | aggregated | derived
    functions: list[str] = field(default_factory=list)  # ex. ["SUM"]
    expression: str = ""  # SQL de l'étape qui transforme (vide si direct/renamed)


@dataclass
class ColumnUsage:
    column: str  # id colonne utilisée
    table: str  # id du modèle qui l'utilise
    kind: str  # join | filter


@dataclass
class LineageResult:
    flows: list[ColumnFlow] = field(default_factory=list)
    usages: list[ColumnUsage] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _key(database: str | None, schema: str | None, name: str) -> tuple[str, str, str]:
    return ((database or "").lower(), (schema or "").lower(), name.lower())


def _col_name(lineage_name: str) -> str:
    """'"stg_payments"."order_id"' ou 'stg_payments.order_id' -> 'order_id'."""
    return lineage_name.split(".")[-1].strip('"').lower()


def _build_schema(nodes: dict, cat_nodes: dict) -> tuple[dict, dict]:
    """Schéma SQLGlot {db: {schema: {table: {col: type}}}} + (db, schema, table) -> id dbt."""
    schema: dict = {}
    relation_to_id: dict[tuple[str, str, str], str] = {}
    for node_id, node in nodes.items():
        if node["resource_type"] not in {"model", "seed", "snapshot", "source"}:
            continue
        name = node.get("alias") or node.get("identifier") or node["name"]
        key = _key(node.get("database"), node.get("schema"), name)
        relation_to_id[key] = node_id
        cols = {c.lower(): v["type"] for c, v in cat_nodes.get(node_id, {}).get("columns", {}).items()}
        if cols:
            schema.setdefault(key[0], {}).setdefault(key[1], {})[key[2]] = cols
    return schema, relation_to_id


def _leaf_id(leaf: Node, relation_to_id: dict) -> str | None:
    """Feuille de l'arbre SQLGlot (colonne lue dans une vraie table) -> id de colonne dbt."""
    if leaf.downstream or not isinstance(leaf.expression, exp.Table):
        return None
    t = leaf.expression
    table_id = relation_to_id.get(_key(t.catalog, t.db, t.name))
    return f"{table_id}.{_col_name(leaf.name)}" if table_id else None


def _paths(node: Node, path: list[Node] | None = None):
    """Tous les chemins racine -> feuille de l'arbre de lignée."""
    path = (path or []) + [node]
    if not node.downstream:
        yield path
    for child in node.downstream:
        yield from _paths(child, path)


def _classify(path: list[Node], src_col: str, dst_col: str) -> tuple[str, list[str], str]:
    """Regarde chaque étape du chemin et en déduit le type de transformation."""
    functions: list[str] = []
    derived_sql = ""
    agg_sql = ""
    for step in path[:-1]:  # la dernière étape est la table source elle-même
        inner = step.expression.this if isinstance(step.expression, exp.Alias) else step.expression
        if isinstance(inner, exp.Column):
            continue  # simple passage de colonne
        aggs = list(inner.find_all(exp.AggFunc))
        functions += [type(a).__name__.upper() for a in aggs]
        # Agrégation « pure » : SUM(col), COUNT(DISTINCT col)… sans calcul autour ni dedans
        pure_agg = (
            isinstance(inner, exp.AggFunc)
            and not any(isinstance(n, (exp.Func, exp.Binary, exp.Case)) for n in inner.this.walk())
            if inner.this is not None
            else isinstance(inner, exp.AggFunc)
        )
        if pure_agg:
            agg_sql = agg_sql or inner.sql(comments=False)
        else:
            derived_sql = derived_sql or inner.sql(comments=False)

    functions = sorted(set(functions))
    if derived_sql:
        return "derived", functions, derived_sql[:500]
    if functions:
        return "aggregated", functions, agg_sql[:500]
    if src_col != dst_col:
        return "renamed", [], ""
    return "direct", [], ""


def _flows_for_model(
    node_id: str, sql: str, out_cols, schema, relation_to_id, dialect, result: LineageResult, flows: dict
) -> None:
    # Un seul appel par modèle (toutes les colonnes, cache partagé) au lieu d'un par colonne :
    # SQLGlot ne relit et ne qualifie le SQL qu'une fois. ~60× plus rapide sur un gros projet (Tuva).
    roots: dict[str, Node] = {}
    try:
        roots = {k.lower(): v for k, v in lineage(None, sql, schema=schema, dialect=dialect).items()}
    except SqlglotError:
        pass  # une colonne problématique ne doit pas bloquer les autres : on retombe sur une par une
    for col in out_cols:
        col = col.lower()
        root = roots.get(col)
        if root is None:
            try:
                root = lineage(col, sql, schema=schema, dialect=dialect)
            except SqlglotError as e:
                result.errors.append(f"{node_id.split('.')[-1]}.{col}: {e}")
                continue
        dst = f"{node_id}.{col}"
        for path in _paths(root):
            src = _leaf_id(path[-1], relation_to_id)
            if src is None:
                continue
            ttype, funcs, expr = _classify(path, _col_name(path[-1].name), col)
            old = flows.get((src, dst))
            if old is None or TRANSFORM_RANK[ttype] > TRANSFORM_RANK[old.type]:
                flows[(src, dst)] = ColumnFlow(src, dst, ttype, funcs, expr)


def _usages_for_model(
    node_id: str, sql: str, schema, relation_to_id, dialect, result: LineageResult, usages: set
) -> None:
    """Colonnes présentes dans JOIN … ON, WHERE ou HAVING, ramenées à leur table d'origine."""
    try:
        tree = qualify(parse_one(sql, dialect=dialect), schema=schema, dialect=dialect)
        root_scope = build_scope(tree)
    except SqlglotError as e:
        result.errors.append(f"{node_id.split('.')[-1]} (joins/filtres): {e}")
        return
    if root_scope is None:
        return

    for scope in root_scope.traverse():
        select = scope.expression
        if not isinstance(select, exp.Select):
            continue
        found: list[tuple[exp.Column, str]] = []
        for join in select.args.get("joins") or []:
            if join.args.get("on") is not None:
                found += [(c, "join") for c in join.args["on"].find_all(exp.Column)]
            for using in join.args.get("using") or []:
                found += [(exp.column(using.name, t), "join") for t in scope.sources]
        for clause in ("where", "having"):
            if select.args.get(clause) is not None:
                found += [(c, "filter") for c in select.args[clause].find_all(exp.Column)]

        for column, kind in found:
            source = scope.sources.get(column.table)
            leaves: list[Node] = []
            if isinstance(source, exp.Table):  # lu directement dans une vraie table
                leaves = [Node(name=f"{source.name}.{column.name}", expression=source, source=source)]
            elif isinstance(source, Scope):  # lu dans une CTE / sous-requête : on remonte
                try:
                    sub = lineage(
                        column.name, source.expression, schema=schema, dialect=dialect, scope=source
                    )
                    leaves = list(sub.walk())
                except SqlglotError:
                    continue
            for leaf in leaves:
                col_id = _leaf_id(leaf, relation_to_id)
                if col_id:
                    usages.add((col_id, node_id, kind))


def column_lineage(target_dir: str | Path, dialect: str = "duckdb") -> LineageResult:
    target = Path(target_dir)
    manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
    catalog = json.loads((target / "catalog.json").read_text(encoding="utf-8"))
    nodes = {**manifest["nodes"], **manifest.get("sources", {})}
    cat_nodes = {**catalog.get("nodes", {}), **catalog.get("sources", {})}
    schema_dict, relation_to_id = _build_schema(nodes, cat_nodes)
    schema = MappingSchema(schema_dict, dialect=dialect)  # construit une fois, pas à chaque appel

    result = LineageResult()
    flows: dict[tuple[str, str], ColumnFlow] = {}
    usages: set[tuple[str, str, str]] = set()

    for node_id, node in nodes.items():
        sql = node.get("compiled_code")
        if node["resource_type"] != "model" or not sql:
            continue
        out_cols = cat_nodes.get(node_id, {}).get("columns", {})
        _flows_for_model(node_id, sql, out_cols, schema, relation_to_id, dialect, result, flows)
        _usages_for_model(node_id, sql, schema, relation_to_id, dialect, result, usages)

    result.flows = sorted(flows.values(), key=lambda f: (f.dst, f.src))
    result.usages = [ColumnUsage(c, t, k) for c, t, k in sorted(usages)]
    return result
