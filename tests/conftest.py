"""Outils communs des tests.

Deux familles de tests :
- tests du CODE (ingestion, sécurité SQL, métriques d'évaluation, refus de l'import) : ils lisent les
  fichiers du projet de démo jaffle_shop comme données de test, sans Neo4j ;
- tests des FAITS du graphe chargé (`test_mcp.py`, `test_api.py`) : ils vérifient des réponses connues
  de la démo, donc ils ne tournent que si la démo est le projet chargé dans Neo4j. Avec votre propre
  projet chargé, ils sont ignorés (skip) au lieu d'échouer.
"""

from pathlib import Path

DEMO_DB = Path(__file__).resolve().parent.parent / "data/jaffle_shop/jaffle_shop.duckdb"


def demo_graph_loaded() -> bool:
    """Neo4j répond ET le graphe chargé est la démo jaffle_shop."""
    try:
        from mcp_server import tools

        rows = tools.driver().execute_query(
            "MATCH (t:Table) WHERE t.id STARTS WITH 'model.jaffle_shop.' RETURN count(t) AS n"
        ).records
        return rows[0]["n"] > 0
    except Exception:
        return False


DEMO_SKIP_REASON = (
    "le graphe chargé n'est pas la démo jaffle_shop (ou Neo4j est arrêté) : "
    "uv run python -m ingestion.load --target data/jaffle_shop/target --reset"
)
