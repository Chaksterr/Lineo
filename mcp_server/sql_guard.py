"""Exécution SÉCURISÉE de SQL écrit par une IA.

Principe : la sécurité est dans le CODE, pas dans le prompt (un prompt peut être contourné).
Défense en profondeur, chaque couche suffit à bloquer une attaque à elle seule :

  1. SQLGlot : une seule requête, de type lecture (SELECT / WITH / UNION), rien d'autre.
  2. Pas de fonction qui lit des fichiers ou le réseau (read_csv, read_parquet, glob…),
     pas de `FROM 'fichier.csv'` : seulement les tables connues de la base.
  3. Pas de colonne PII renvoyée : toute référence à une colonne PII est refusée,
     sauf à l'intérieur d'un COUNT (qui ne révèle aucune valeur).
  4. LIMIT imposé par enrobage : SELECT * FROM (<requête>) LIMIT n.
  5. DuckDB ouvert en lecture seule, avec l'accès externe désactivé.
"""

from __future__ import annotations

import datetime as dt
import decimal
from pathlib import Path

import duckdb
from sqlglot import exp, parse
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import build_scope

MAX_LIMIT = 1000
DIALECT = "duckdb"

# Tout ce qui écrit, modifie, configure ou attache quelque chose
FORBIDDEN_NODES = tuple(
    t
    for t in (
        getattr(exp, n, None)
        for n in (
            "Insert",
            "Update",
            "Delete",
            "Merge",
            "Create",
            "Drop",
            "Alter",
            "AlterTable",
            "Command",
            "Copy",
            "Set",
            "Pragma",
            "Attach",
            "Detach",
            "Use",
            "Transaction",
            "Commit",
            "Rollback",
            "LoadData",
            "Grant",
            "Revoke",
            "Install",
            "Export",
        )
    )
    if isinstance(t, type)
)
# Fonctions DuckDB qui lisent des fichiers, le réseau ou exécutent du SQL dynamique
FORBIDDEN_FUNCTIONS = {
    "read_csv",
    "read_csv_auto",
    "read_parquet",
    "parquet_scan",
    "read_json",
    "read_json_auto",
    "read_json_objects",
    "read_ndjson",
    "read_text",
    "read_blob",
    "glob",
    "sniff_csv",
    "query",
    "query_table",
    "iceberg_scan",
    "delta_scan",
    "sqlite_scan",
    "postgres_scan",
    "mysql_scan",
    "read_xlsx",
    "st_read",
    "getenv",
    "current_setting",
}


class SQLRefused(ValueError):
    """Requête refusée : le message explique pourquoi, pour que l'IA puisse corriger."""


def _function_name(node: exp.Expression) -> str:
    if isinstance(node, exp.Anonymous):
        return str(node.name).lower()
    return node.sql_name().lower()


def _schema(con: duckdb.DuckDBPyConnection) -> tuple[dict, set[str]]:
    rows = con.execute(
        """SELECT table_catalog, table_schema, table_name, column_name, data_type
           FROM information_schema.columns"""
    ).fetchall()
    schema: dict = {}
    tables: set[str] = set()
    for cat, sch, tbl, col, typ in rows:
        schema.setdefault(cat, {}).setdefault(sch, {}).setdefault(tbl, {})[col] = typ
        tables.add(tbl.lower())
    return schema, tables


def check_query(
    sql: str, schema: dict, known_tables: set[str], pii_columns: set[tuple[str, str]], catalog: str
) -> exp.Query:
    """Renvoie l'arbre de la requête si elle est sûre, sinon lève SQLRefused."""
    try:
        statements = [s for s in parse(sql, read=DIALECT) if s is not None]
    except SqlglotError as e:
        raise SQLRefused(f"SQL invalide : {e}") from e
    if len(statements) != 1:
        raise SQLRefused("Une seule requête à la fois (pas de « ; » multiples).")
    stmt = statements[0]

    # 1. lecture seule
    if not isinstance(stmt, exp.Query):
        raise SQLRefused(f"Seules les requêtes de lecture (SELECT) sont autorisées, pas {stmt.key.upper()}.")
    for node in stmt.walk():
        if isinstance(node, FORBIDDEN_NODES):
            raise SQLRefused(f"Opération interdite : {node.key.upper()}.")

    # 2. pas de fichiers / réseau / SQL dynamique ; seulement des tables connues
    for func in stmt.find_all(exp.Func):
        if _function_name(func) in FORBIDDEN_FUNCTIONS:
            raise SQLRefused(f"Fonction interdite : {_function_name(func)}().")
    cte_names = {c.alias_or_name.lower() for c in stmt.find_all(exp.CTE)}
    for table in stmt.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):  # FROM 'fichier.csv' ou FROM fonction()
            raise SQLRefused("Seules les tables de la base sont autorisées (pas de fichier ni de fonction).")
        if table.name.lower() not in known_tables | cte_names:
            raise SQLRefused(
                f"Table inconnue : {table.name}. Tables disponibles : {', '.join(sorted(known_tables))}."
            )

    # 3. pas de valeurs PII (SELECT * est déplié par qualify, donc aussi contrôlé)
    try:
        qualified = qualify(stmt.copy(), schema=schema, dialect=DIALECT, catalog=catalog, db="main")
    except SqlglotError as e:
        raise SQLRefused(f"Colonne ou table introuvable : {e}") from e
    leaked = set()
    root = build_scope(qualified)
    for scope in root.traverse() if root else []:
        for col in scope.columns:
            source = scope.sources.get(col.table)
            if isinstance(source, exp.Table) and (source.name.lower(), col.name.lower()) in pii_columns:
                if col.find_ancestor(exp.Count) is None:
                    leaked.add(f"{source.name}.{col.name}")
    if leaked:
        raise SQLRefused(
            "Colonnes contenant des données personnelles (PII) interdites : "
            + ", ".join(sorted(leaked))
            + ". Seul COUNT(...) est autorisé sur ces colonnes. Évite aussi SELECT * sur ces tables."
        )
    return stmt


def _jsonable(v):
    if isinstance(v, (dt.date, dt.datetime, dt.time)):
        return v.isoformat()
    if isinstance(v, decimal.Decimal):
        return float(v)
    return v


def run_safe_sql(sql: str, db_path: Path, pii_columns: set[tuple[str, str]], limit: int = 100) -> dict:
    limit = max(1, min(int(limit), MAX_LIMIT))
    con = duckdb.connect(str(db_path), read_only=True, config={"enable_external_access": False})
    try:
        schema, tables = _schema(con)
        catalog = con.execute("SELECT current_database()").fetchone()[0]
        stmt = check_query(sql, schema, tables, pii_columns, catalog)

        # 4. LIMIT imposé : on demande une ligne de plus pour savoir si c'est tronqué
        wrapped = exp.select("*").from_(stmt.subquery("_q")).limit(limit + 1)
        final_sql = wrapped.sql(dialect=DIALECT)
        cur = con.execute(final_sql)
        columns = [d[0] for d in cur.description]
        rows = cur.fetchall()
    except duckdb.Error as e:
        raise SQLRefused(f"Erreur DuckDB : {e}") from e
    finally:
        con.close()

    truncated = len(rows) > limit
    rows = [[_jsonable(v) for v in r] for r in rows[:limit]]
    return {
        "columns": columns,
        "rows": rows,
        "row_count": len(rows),
        "truncated": truncated,
        "executed_sql": final_sql,
    }
