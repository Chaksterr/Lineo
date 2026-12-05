"""Mesures exactes de l'évaluation : la recherche de noms doit être stricte, sinon les scores mentent."""

from evaluation.exact import mentions, score


def test_table_name_not_matched_inside_another():
    assert not mentions("le modèle `stg_orders` casse", "orders")
    assert mentions("le modèle `orders` casse", "orders")


def test_table_matched_in_dotted_and_full_ids():
    assert mentions("`orders.amount`", "orders")
    assert mentions("model.jaffle_shop.orders.amount", "orders.amount")
    assert not mentions("stg_orders.amount", "orders.amount")


def test_case_insensitive():
    assert mentions("ORDERS.AMOUNT", "orders.amount")


def test_score_recall_and_forbidden():
    q = {"type": "impact", "expected": ["customers", "orders"], "forbidden": ["stg_customers"]}
    s = score(q, response="`orders` et `stg_customers` cassent", contexts=["customers", "orders"])
    assert s["exact_context_recall"] == 1.0
    assert s["exact_answer_recall"] == 0.5
    assert s["forbidden_hits"] == 1
    assert s["correct_abstention"] is None


def test_abstention_only_scored_for_out_of_graph():
    q = {"type": "hors_graphe", "expected": []}
    s = score(q, response="Je ne sais pas d'après le graphe.", contexts=[])
    assert s["correct_abstention"] is True
    assert s["exact_answer_recall"] is None
