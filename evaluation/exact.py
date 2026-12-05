"""Mesures exactes : sans LLM, gratuites, sans bruit.

Pour chaque question, `expected` liste les noms qui doivent apparaître (tables, colonnes, valeurs).
On vérifie leur présence par une recherche de nom « entier » :
`orders` ne compte pas dans `stg_orders`, mais compte dans `orders.amount` ou `model.jaffle_shop.orders`.
"""

from __future__ import annotations

import re

ABSTAIN = re.compile(r"je ne sais pas|ne permet pas de répondre|aucune information|pas d'information", re.I)


def mentions(text: str, name: str) -> bool:
    return re.search(rf"(?<![\w]){re.escape(name)}(?![\w])", text, re.I) is not None


def _recall(text: str, expected: list[str]) -> float | None:
    if not expected:
        return None
    return sum(mentions(text, n) for n in expected) / len(expected)


def score(question: dict, response: str, contexts: list[str]) -> dict:
    expected: list[str] = question.get("expected") or []
    forbidden: list[str] = question.get("forbidden") or []
    context = "\n".join(contexts)
    abstained = ABSTAIN.search(response) is not None

    return {
        # le contexte contenait-il les bons éléments ?  (moitié ① : recherche)
        "exact_context_recall": _recall(context, expected),
        # la réponse les cite-t-elle ?                   (moitié ② : génération)
        "exact_answer_recall": _recall(response, expected),
        # faux positifs : noms interdits cités dans la réponse
        "forbidden_hits": sum(mentions(response, n) for n in forbidden),
        # pour hors_graphe : a-t-il dit « je ne sais pas » ? pour les autres : s'est-il abstenu à tort ?
        "abstained": abstained,
        "correct_abstention": abstained if question["type"] == "hors_graphe" else None,
    }
