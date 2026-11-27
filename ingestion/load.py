"""Construit le graphe Neo4j à partir d'un projet dbt.

Usage :
    uv run python -m ingestion.load                       # jaffle_shop par défaut
    uv run python -m ingestion.load --target chemin/target --reset
"""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path

from ingestion.column_lineage import column_lineage
from ingestion.manifest import load_project
from ingestion.neo4j_writer import get_driver, write_project

DEFAULT_TARGET = "data/jaffle_shop/target"


def main() -> None:
    parser = argparse.ArgumentParser(description="dbt manifest -> graphe Neo4j")
    parser.add_argument(
        "--target", default=DEFAULT_TARGET, help="dossier target/ de dbt (contient manifest.json)"
    )
    parser.add_argument("--reset", action="store_true", help="vide toute la base Neo4j avant de charger")
    parser.add_argument(
        "--dialect", default="duckdb", help="dialecte SQL pour SQLGlot (duckdb, snowflake, bigquery…)"
    )
    args = parser.parse_args()

    project = load_project(args.target)
    print(
        f"Lu depuis {args.target} : {len(project.tables)} tables, "
        f"{len(project.columns)} colonnes, {len(project.tests)} tests, "
        f"{len(project.feeds)} liens de lignée, {len(project.references)} clés étrangères"
    )

    lineage = None
    if (Path(args.target) / "catalog.json").exists():
        lineage = column_lineage(args.target, dialect=args.dialect)
        types = Counter(f.type for f in lineage.flows)
        print(
            f"Lignée colonnes (SQLGlot) : {len(lineage.flows)} flux {dict(types)}, "
            f"{len(lineage.usages)} usages join/filtre, {len(lineage.errors)} erreurs"
        )
        for e in lineage.errors[:10]:
            print(f"  ! {e}")
    else:
        print("Pas de catalog.json : lignée colonnes ignorée (lancer `dbt docs generate`)")

    with get_driver() as driver:
        driver.verify_connectivity()
        counts = write_project(driver, project, lineage, reset=args.reset)

    print("Dans Neo4j : " + ", ".join(f"{v} {k}" for k, v in counts.items()))


if __name__ == "__main__":
    main()
