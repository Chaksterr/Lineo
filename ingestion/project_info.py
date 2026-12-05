"""Quel projet dbt est chargé dans le graphe : écrit à chaque import (ligne de commande ou web),
lu par l'interface. Aucun projet par défaut : tant que rien n'est importé, le graphe est vide.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CURRENT = ROOT / "data/current_project.json"

# adapter dbt (manifest.metadata.adapter_type) → dialecte SQLGlot
DIALECTS = {
    "duckdb": "duckdb", "postgres": "postgres", "snowflake": "snowflake", "bigquery": "bigquery",
    "redshift": "redshift", "databricks": "databricks", "spark": "spark", "trino": "trino",
    "athena": "athena", "sqlserver": "tsql", "fabric": "tsql", "synapse": "tsql",
    "clickhouse": "clickhouse", "oracle": "oracle", "mysql": "mysql", "materialize": "postgres",
}


def read_metadata(target: str | Path) -> dict:
    manifest = json.loads((Path(target) / "manifest.json").read_text(encoding="utf-8"))
    return manifest.get("metadata", {})


def detect_dialect(metadata: dict, fallback: str = "duckdb") -> str:
    return DIALECTS.get(str(metadata.get("adapter_type", "")).lower(), fallback)


def remember(name: str, metadata: dict, dialect: str, target: str | Path) -> None:
    target = Path(target).resolve()
    CURRENT.parent.mkdir(parents=True, exist_ok=True)
    CURRENT.write_text(json.dumps({
        "name": name,
        "adapter": metadata.get("adapter_type"),
        "dialect": dialect,
        "dbt_version": metadata.get("dbt_version"),
        "target": str(target.relative_to(ROOT)) if target.is_relative_to(ROOT) else str(target),
        "imported_at": time.strftime("%Y-%m-%d %H:%M"),
    }, indent=2), encoding="utf-8")


def current() -> dict | None:
    return json.loads(CURRENT.read_text(encoding="utf-8")) if CURRENT.exists() else None


def forget() -> None:
    """Plus aucun projet chargé."""
    CURRENT.unlink(missing_ok=True)
