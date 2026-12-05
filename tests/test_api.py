"""API web (`api/app.py`) sur le graphe jaffle_shop : Neo4j doit tourner, ingestion faite.

On ne teste pas `/api/ask` ni `/api/search` : ils appellent Azure OpenAI (coût, réseau).
"""

import pytest
from fastapi.testclient import TestClient

from api.app import _diagram, app
from graphrag.retriever import Hit
from mcp_server import tools


from conftest import DEMO_SKIP_REASON, demo_graph_loaded

_neo4j_ok = demo_graph_loaded  # ces tests vérifient des faits de la démo : ignorés sur un autre projet
pytestmark = pytest.mark.skipif(not demo_graph_loaded(), reason=DEMO_SKIP_REASON)
client = TestClient(app)


def test_page_et_fichiers_statiques():
    assert "Lineo" in client.get("/").text
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/assets/lineo-logo.svg").status_code == 200


def test_overview():
    s = client.get("/api/overview").json()
    assert s["models"] == 5 and s["dashboards"] == 2 and s["metrics"] == 3
    assert s["pii_columns"] > 0


def test_graph_contient_tables_dashboards_metriques():
    g = client.get("/api/graph").json()
    types = {n["name"]: n["type"] for n in g["nodes"]}
    assert types["stg_orders"] == "table"
    assert types["Ventes mensuelles"] == "dashboard"
    assert types["chiffre_affaires"] == "metric"
    assert {"source": "stg_orders", "target": "orders"} in g["edges"]
    names = set(types)
    assert all(e["source"] in names and e["target"] in names for e in g["edges"])


def test_fiche_table_colonne_dashboard():
    assert client.get("/api/node/orders").json()["type"] == "table"
    col = client.get("/api/node/stg_orders.customer_id").json()
    assert col["type"] == "column" and col["table"] == "stg_orders"
    dash = client.get("/api/node/Ventes mensuelles").json()
    assert dash["type"] == "dashboard" and dash["owner"]
    assert "orders" in {x["name"] for x in dash["built_from"]}


def test_impact_via_api():
    r = client.get("/api/impact/stg_payments.order_id").json()
    assert r["broken_models"] == ["customers", "orders"]


def test_nom_inconnu_donne_400_avec_suggestion():
    r = client.get("/api/node/stg_order")
    assert r.status_code == 400 and "stg_orders" in r.json()["detail"]


def test_pas_de_sql_dans_l_api_web():
    assert client.post("/api/sql", json={"query": "SELECT 1"}).status_code in (404, 405)


# --- diagramme renvoyé avec chaque réponse (sans appel au LLM) ---------------------
def _roles(question: str, hit: str) -> tuple[dict, dict]:
    d = _diagram(question, [Hit("x", "Column" if "." in hit else "Table", hit, 1.0, "name")])
    return d, {n["name"]: n["role"] for n in d["nodes"]}


@pytest.mark.parametrize("q", ["Qu'est-ce qui casse si je supprime stg_payments.order_id ?",
                               "What breaks if I drop stg_payments.order_id?"])
def test_diagramme_impact_fr_et_en(q):
    d, roles = _roles(q, "stg_payments.order_id")
    assert d["intent"] == "impact" and roles["stg_payments"] == "focus"
    # cassés par une JOINTURE, et jusqu'aux KPI et dashboards
    assert {"customers", "orders", "chiffre_affaires", "Ventes mensuelles"} <= {n for n, r in roles.items() if r == "impacted"}


def test_diagramme_origine_colonne_suit_le_vrai_chemin():
    d, roles = _roles("Where does customer_lifetime_value come from?", "customers.customer_lifetime_value")
    assert d["intent"] == "origin"
    assert {n for n, r in roles.items() if r == "upstream"} == {"raw_payments", "stg_payments"}
    assert [s["column"] for s in d["column_paths"][0]][-1] == "customers.customer_lifetime_value"


def test_diagramme_pii():
    d, roles = _roles("Quelles colonnes contiennent des données personnelles ?", "customers.first_name")
    assert d["intent"] == "pii" and roles["customers"] == "pii"
    names = set(roles)
    assert all(e["source"] in names and e["target"] in names for e in d["edges"])


# --- import d'un autre projet : seulement les refus (un vrai import remplacerait le graphe de test) ---
def test_import_refuse_un_fichier_qui_n_est_pas_un_manifest():
    r = client.post("/api/import", files={"manifest": ("manifest.json", b'{"hello": 1}', "application/json")})
    assert r.status_code == 400 and "manifest.json" in r.json()["detail"]
    r = client.post("/api/import", files={"manifest": ("manifest.json", b"pas du json", "application/json")})
    assert r.status_code == 400


def test_import_refuse_un_dialecte_inconnu():
    r = client.post("/api/import", data={"dialect": "cobol"},
                    files={"manifest": ("manifest.json", b'{"nodes": {}, "metadata": {}}', "application/json")})
    assert r.status_code == 400 and "cobol" in r.json()["detail"]


def test_nom_de_projet_sans_caracteres_dangereux():
    from api.importer import check_files

    _, name = check_files(b'{"nodes": {}, "metadata": {"project_name": "../../etc/passwd"}}', None)
    assert "/" not in name and ".." not in name


def test_exemples_tires_du_projet_charge():
    fr = client.get("/api/examples?lang=fr").json()
    en = client.get("/api/examples?lang=en").json()
    assert len(fr) == len(en) == 4
    assert any("stg_" in q for _, q in en)  # des vrais noms du projet, pas du texte générique


# --- aucun projet par défaut ---------------------------------------------------------
def test_run_sql_sans_base_configuree(monkeypatch):
    monkeypatch.delenv("DUCKDB_PATH", raising=False)
    monkeypatch.setattr("mcp_server.tools.load_dotenv", lambda: None)  # ignorer un .env local
    with pytest.raises(tools.ToolError, match="DUCKDB_PATH"):
        tools.run_sql("SELECT 1")
