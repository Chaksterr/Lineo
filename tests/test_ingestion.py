"""Ingestion (`ingestion/`) : lecture de manifest.json + catalog.json et lignée SQLGlot, SANS Neo4j.

Les attentes sont des faits connus de jaffle_shop (lus dans le SQL et schema.yml) :
si un test échoue après une modification, c'est une régression.
"""

from pathlib import Path

import pytest

from ingestion.column_lineage import column_lineage
from ingestion.manifest import _ref_name, _test_detail, group_by_columns, load_project

TARGET = Path(__file__).resolve().parent.parent / "data" / "jaffle_shop" / "target"
M = "model.jaffle_shop."

needs_target = pytest.mark.skipif(not (TARGET / "manifest.json").exists(), reason="dbt target/ absent")


@pytest.fixture(scope="module")
def project():
    return load_project(TARGET)


@pytest.fixture(scope="module")
def lineage():
    return column_lineage(TARGET)


# --- fonctions pures ----------------------------------------------------------------
def test_ref_name():
    assert _ref_name("ref('customers')") == "customers"
    assert _ref_name("source('shop', 'orders')") == "orders"


def test_test_detail():
    assert _test_detail({"name": "accepted_values", "kwargs": {"values": ["a", "b"]}}) == "a, b"
    assert (
        _test_detail({"name": "relationships", "kwargs": {"to": "ref('customers')", "field": "Customer_ID"}})
        == "→ customers.customer_id"
    )
    assert _test_detail({"name": "not_null", "kwargs": {"column_name": "x"}}) == ""
    assert _test_detail({}) == ""


# --- manifest + catalog -------------------------------------------------------------
@needs_target
def test_tables(project):
    assert sorted(t.name for t in project.tables) == [
        "customers", "orders", "raw_customers", "raw_orders", "raw_payments",
        "stg_customers", "stg_orders", "stg_payments",
    ]  # fmt: skip
    kinds = {t.name: t.kind for t in project.tables}
    assert kinds["raw_orders"] == "seed" and kinds["orders"] == "model"


@needs_target
def test_liens_entre_tables(project):
    feeds = {(p.split(".")[-1], c.split(".")[-1]) for p, c in project.feeds}
    assert {("stg_orders", "customers"), ("stg_payments", "orders"), ("raw_orders", "stg_orders")} <= feeds


@needs_target
def test_cles(project):
    pks = {c.id for c in project.columns if c.is_primary_key}
    assert {M + "customers.customer_id", M + "orders.order_id", M + "stg_payments.payment_id"} <= pks
    assert project.references == [(M + "orders.customer_id", M + "customers.customer_id")]


@needs_target
def test_doc_obsolete(project):
    """total_order_amount est dans schema.yml mais le SQL ne la produit pas."""
    stale = [c.id for c in project.columns if c.documented and not c.in_warehouse]
    assert stale == [M + "customers.total_order_amount"]


@needs_target
def test_parametres_des_tests(project):
    details = {(t.column_id, t.test_type): t.detail for t in project.tests}
    assert details[(M + "stg_payments.payment_method", "accepted_values")] == (
        "credit_card, coupon, bank_transfer, gift_card"
    )
    assert details[(M + "orders.customer_id", "relationships")] == "→ customers.customer_id"
    assert details[(M + "orders.order_id", "unique")] == ""


# --- lignée colonne par colonne (SQLGlot) ---------------------------------------------
@needs_target
def test_lignee_sans_erreur(lineage):
    assert lineage.errors == []
    assert lineage.flows


@needs_target
def test_types_de_transformation(lineage):
    flows = {(f.src.split(".", 2)[-1], f.dst.split(".", 2)[-1]): f for f in lineage.flows}
    assert flows[("raw_orders.user_id", "stg_orders.customer_id")].type == "renamed"
    assert flows[("stg_orders.order_id", "orders.order_id")].type == "direct"
    cents = flows[("raw_payments.amount", "stg_payments.amount")]
    assert cents.type == "derived" and cents.expression == "source.amount / 100"
    clv = flows[("stg_payments.amount", "customers.customer_lifetime_value")]
    assert clv.type == "aggregated" and clv.functions == ["SUM"]


@needs_target
def test_colonnes_de_jointure(lineage):
    """stg_payments.order_id n'est copiée nulle part, mais customers et orders joignent dessus."""
    joins = {(u.column.split(".", 2)[-1], u.table.split(".")[-1]) for u in lineage.usages if u.kind == "join"}
    assert {("stg_payments.order_id", "customers"), ("stg_payments.order_id", "orders")} <= joins
    assert not any(f.src == M + "stg_payments.order_id" for f in lineage.flows)


# --- grain (une ligne = quoi ?) ---------------------------------------------------------
@needs_target
def test_grain_des_modeles(project):
    grains = {t.name: (t.grain, t.grain_source) for t in project.tables}
    assert grains["orders"] == (["order_id"], "primary_key")
    assert grains["customers"] == (["customer_id"], "primary_key")
    assert grains["raw_orders"] == ([], "")  # seed sans test : inconnu, pas deviné


def test_grain_par_group_by():
    assert group_by_columns("select customer_id, count(*) as n from x group by customer_id") == ["customer_id"]
    assert group_by_columns("select customer_id, d, count(*) from x group by 1, 2") == ["customer_id", "d"]
    assert group_by_columns("select date_trunc('month', d) as m, count(*) from x group by 1") == ["m"]
    assert group_by_columns("select date_trunc('month', d), count(*) from x group by date_trunc('month', d)") == []
    # seul le SELECT final compte : un GROUP BY dans une CTE ne dit rien du résultat
    assert group_by_columns("with a as (select k from y group by k) select * from a") == []
    assert group_by_columns("") == [] and group_by_columns("pas du sql (") == []


# --- dashboards et métriques (examples/jaffle_shop/models/lineo_extras.yml) ---------------
def _has_extras() -> bool:
    import json

    return (TARGET / "manifest.json").exists() and bool(
        json.loads((TARGET / "manifest.json").read_text()).get("metrics")
    )


needs_extras = pytest.mark.skipif(not _has_extras(), reason="lineo_extras.yml non copié dans jaffle_shop")


@needs_extras
def test_dashboards(project):
    owners = {d.name: d.owner for d in project.dashboards}
    assert owners == {"Ventes mensuelles": "Équipe finance", "Fidélité clients": "Équipe marketing"}
    feeds = {(p.split(".")[-1], c.split(".")[-1]) for p, c in project.feeds if c.startswith("exposure.")}
    assert feeds == {("orders", "ventes_mensuelles"), ("customers", "fidelite_clients")}


@needs_extras
def test_metriques(project):
    metrics = {m.name: m for m in project.metrics}
    assert metrics["chiffre_affaires"].formula == "SUM(orders.amount)"
    assert metrics["chiffre_affaires"].column_ids == [M + "orders.amount"]
    assert metrics["nombre_commandes"].formula == "COUNT(orders.order_id)"
    ratio = metrics["panier_moyen"]
    assert (ratio.type, ratio.formula, ratio.column_ids) == ("ratio", "chiffre_affaires / nombre_commandes", [])
    feeds = {(p.split(".")[-1], c.split(".")[-1]) for p, c in project.feeds if c.startswith("metric.")}
    assert feeds == {
        ("orders", "chiffre_affaires"), ("orders", "nombre_commandes"),
        ("chiffre_affaires", "panier_moyen"), ("nombre_commandes", "panier_moyen"),
    }  # fmt: skip


@needs_extras
def test_calendrier_technique_ignore(project):
    """metricflow_time_spine est exigé par dbt pour les métriques, mais n'est pas une donnée métier."""
    assert "metricflow_time_spine" not in {t.name for t in project.tables}


# --- sources (jaffle_shop n'en a pas : mini-manifest) ------------------------------------
def test_sources(tmp_path):
    import json

    manifest = {
        "nodes": {
            "model.p.stg_orders": {
                "resource_type": "model", "name": "stg_orders", "description": "", "raw_code": "select 1",
                "compiled_code": "select id as order_id from shop.orders", "original_file_path": "m.sql",
                "config": {"materialized": "view"}, "columns": {},
            }
        },
        "sources": {
            "source.p.shop.orders": {
                "resource_type": "source", "name": "orders", "source_name": "shop",
                "description": "Commandes du site", "original_file_path": "s.yml",
                "columns": {"id": {"description": "Identifiant"}},
            }
        },
        "parent_map": {"model.p.stg_orders": ["source.p.shop.orders"]},
    }  # fmt: skip
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    p = load_project(tmp_path)
    kinds = {t.name: t.kind for t in p.tables}
    assert kinds == {"orders": "source", "stg_orders": "model"}
    assert p.feeds == [("source.p.shop.orders", "model.p.stg_orders")]
    assert [c.id for c in p.columns] == ["source.p.shop.orders.id"]


# --- gros projets : noms de tables uniques (cas réel de Tuva) -------------------------------
def test_noms_uniques_meme_si_le_nom_physique_se_repete():
    from ingestion.manifest import _unique_names

    nodes = {
        "model.p.core__patient": {"resource_type": "model", "name": "core__patient", "alias": "patient"},
        "model.p.input_layer__patient": {"resource_type": "model", "name": "input_layer__patient", "alias": "patient"},
        "model.p.orders": {"resource_type": "model", "name": "orders"},
        "source.p.raw.orders": {"resource_type": "source", "name": "orders", "source_name": "raw"},
        "test.p.x": {"resource_type": "test", "name": "x"},
    }
    names = _unique_names(nodes)
    assert names["model.p.core__patient"] == "core__patient"  # le nom de ref(), pas l'alias
    assert names["source.p.raw.orders"] == "raw__orders"  # source qui porte le nom d'un modèle
    assert len(set(names.values())) == len(names) and "test.p.x" not in names
