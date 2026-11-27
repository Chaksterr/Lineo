"""Outils Lineo et serveur MCP, sur le graphe jaffle_shop (Neo4j doit tourner, ingestion faite).

Les réponses attendues sont des faits connus de jaffle_shop : si un test échoue après une
modification, c'est une régression.
"""

import asyncio

import pytest

from mcp_server import tools


def _neo4j_ok() -> bool:
    try:
        tools.driver()
        return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _neo4j_ok(), reason="Neo4j indisponible")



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
