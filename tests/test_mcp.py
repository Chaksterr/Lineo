"""Outils Lineo et serveur MCP, sur le graphe jaffle_shop (Neo4j doit tourner, ingestion faite).

Les réponses attendues sont des faits connus de jaffle_shop : si un test échoue après une
modification, c'est une régression.
"""

import asyncio

import pytest

from mcp_server import tools


from conftest import DEMO_DB, DEMO_SKIP_REASON, demo_graph_loaded

_neo4j_ok = demo_graph_loaded  # ces tests vérifient des faits de la démo : ignorés sur un autre projet
pytestmark = pytest.mark.skipif(not demo_graph_loaded(), reason=DEMO_SKIP_REASON)


@pytest.fixture(autouse=True)
def _demo_warehouse(monkeypatch):
    """run_sql n'a pas de base par défaut : les tests pointent sur l'entrepôt DuckDB de la démo."""
    monkeypatch.setenv("DUCKDB_PATH", str(DEMO_DB))



# --- outils (fonctions Python) -------------------------------------------------
def test_impact_table():
    r = tools.impact_analysis("stg_orders")
    assert {m["name"] for m in r["broken_models"]} == {"customers", "orders"}


def test_impact_colonne_voit_les_jointures():
    """Le cas qui justifie le projet : la colonne n'est pas dans le résultat, mais sert à joindre."""
    r = tools.impact_analysis("stg_payments.order_id")
    assert r["downstream_columns"] == []
    assert r["broken_models"] == ["customers", "orders"]


def test_lineage_avec_transformations():
    [path] = tools.get_lineage("customer_lifetime_value")["upstream_paths"]
    assert [s["column"] for s in path] == [
        "raw_payments.amount",
        "stg_payments.amount",
        "customers.customer_lifetime_value",
    ]
    assert path[1]["transformation"] == "derived" and "/ 100" in path[1]["expression"]
    assert path[2]["transformation"] == "aggregated" and "SUM" in path[2]["expression"]


def test_lineage_renommage():
    [path] = tools.get_lineage("stg_orders.customer_id")["upstream_paths"]
    assert path[0]["column"] == "raw_orders.user_id" and path[1]["transformation"] == "renamed"


def test_explain_doc_obsolete():
    assert "obsolète" in tools.explain_column("customers.total_order_amount")["warning"]


def test_find_pii():
    r = tools.find_pii()
    assert {(c["table"], c["column"]) for c in r["pii_columns"]} >= {
        ("customers", "first_name"),
        ("raw_customers", "last_name"),
        ("stg_customers", "first_name"),
    }


def test_enrichissement_complet():
    """Chaque colonne a une description IA et un vecteur (cf. erreur 010 : le LLM peut en oublier)."""
    rec = (
        tools.driver()
        .execute_query(
            """MATCH (c:Column) RETURN count(c) AS total,
                  count(c.ai_description) AS decrites, count(c.embedding) AS vecteurs"""
        )
        .records[0]
    )
    assert rec["total"] == rec["decrites"] == rec["vecteurs"]


def test_nom_inconnu_suggere():
    with pytest.raises(tools.ToolError, match="stg_orders"):
        tools.impact_analysis("stg_order")


def test_nom_ambigu():
    with pytest.raises(tools.ToolError, match="ambigu"):
        tools.explain_column("amount")


def test_run_sql_utilise_les_pii_du_graphe():
    with pytest.raises(Exception, match="PII"):
        tools.run_sql("select last_name from stg_customers")


def _has_metrics() -> bool:
    return bool(tools.driver().execute_query("MATCH (m:Metric) RETURN count(m) AS n").records[0]["n"])


@pytest.mark.skipif(not (_neo4j_ok() and _has_metrics()), reason="pas de métriques dans le graphe (lineo_extras.yml)")
def test_metriques():
    """« Comment est calculé le panier moyen ? » : formule + ce qu'elle lit, jusqu'aux colonnes."""
    r = tools.explain_column("Panier moyen")  # le libellé marche aussi
    assert r["type"] == "metric" and r["formula"] == "chiffre_affaires / nombre_commandes"
    assert r["columns"] == ["orders.amount", "orders.order_id"]
    assert tools.impact_analysis("chiffre_affaires")["broken_metrics"] == ["panier_moyen"]


@pytest.mark.skipif(not (_neo4j_ok() and _has_metrics()), reason="pas de métriques dans le graphe (lineo_extras.yml)")
def test_impact_jusquaux_kpi_et_dashboards():
    """La colonne ne sert qu'à joindre, mais casse orders, donc ses métriques et son dashboard."""
    r = tools.impact_analysis("stg_payments.order_id")
    assert r["broken_metrics"] == ["chiffre_affaires", "nombre_commandes", "panier_moyen"]
    assert r["broken_dashboards"] == ["Fidélité clients", "Ventes mensuelles"]
    t = tools.impact_analysis("customers")
    assert [d["name"] for d in t["broken_dashboards"]] == ["Fidélité clients"]


# --- serveur MCP (protocole, en mémoire) -------------------------------------------
def test_serveur_mcp():
    from mcp import Client

    from mcp_server.server import server

    async def scenario():
        async with Client(server) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            assert names == {
                "search_tables",
                "get_lineage",
                "impact_analysis",
                "explain_column",
                "find_pii",
                "run_sql",
            }
            ok = await c.call_tool("impact_analysis", {"name": "stg_orders"})
            assert not ok.is_error and "2 modèle(s)" in ok.structured_content["summary"]
            # une erreur PRÉVUE doit arriver à l'IA avec son explication (cf. erreur 008)
            ko = await c.call_tool("run_sql", {"query": "select * from customers"})
            assert ko.is_error and "PII" in ko.content[0].text

    asyncio.run(scenario())
