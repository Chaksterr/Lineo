"""Construit le graphe Neo4j à partir d'un projet dbt.

Usage (dans le projet dbt, lancer d'abord `dbt docs generate`) :
    uv run python -m ingestion.load --target /chemin/mon_projet/target --reset
    uv run python -m ingestion.load --target ... --dialect snowflake    # sinon détecté depuis le manifest

Pas de projet par défaut : on dit toujours lequel charger.
"""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path

from ingestion.column_lineage import column_lineage
from ingestion.manifest import load_project
from ingestion.neo4j_writer import get_driver, write_project
from ingestion.project_info import DIALECTS, detect_dialect, read_metadata, remember


def main() -> None:
    parser = argparse.ArgumentParser(description="dbt manifest -> graphe Neo4j")
    parser.add_argument(
        "--target", required=True, help="dossier target/ de votre projet dbt (contient manifest.json)"
    )
    parser.add_argument("--reset", action="store_true", help="vide toute la base Neo4j avant de charger")
    parser.add_argument(
        "--dialect", default="auto", choices=["auto", *sorted(set(DIALECTS.values()))],
        help="SQL de l'entrepôt ; 'auto' = lu dans le manifest (adapter dbt)",
    )
    args = parser.parse_args()
    if not (Path(args.target) / "manifest.json").exists():
        parser.error(f"pas de manifest.json dans {args.target} : lancer `dbt docs generate` dans le projet dbt")
    meta = read_metadata(args.target)
    if args.dialect == "auto":
        args.dialect = detect_dialect(meta)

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
    if args.reset:  # le graphe ne contient plus que ce projet : l'interface affiche son nom
        remember(str(meta.get("project_name") or Path(args.target).resolve().parent.name), meta, args.dialect, args.target)

    print("Dans Neo4j : " + ", ".join(f"{v} {k}" for k, v in counts.items()))


if __name__ == "__main__":
    main()
