"""Poser une question au graphe en ligne de commande.

Usage :
    uv run python -m graphrag.ask "Qu'est-ce qui casse si je supprime stg_payments.order_id ?"
    uv run python -m graphrag.ask "..." --context        # montre le contexte envoyé au LLM
    uv run python -m graphrag.ask "..." --no-answer      # seulement la recherche (gratuit hors cache)
    uv run python -m graphrag.ask "..." --vector-only    # RAG classique, pour comparer
"""

from __future__ import annotations

import argparse

from enrichment.llm import LLM
from graphrag.retriever import answer, retrieve
from ingestion.neo4j_writer import get_driver


def main() -> None:
    parser = argparse.ArgumentParser(description="Question → GraphRAG → réponse")
    parser.add_argument("question")
    parser.add_argument("-k", type=int, default=3, help="nombre de colonnes retenues")
    parser.add_argument("--context", action="store_true", help="afficher le contexte")
    parser.add_argument("--no-answer", action="store_true", help="ne pas appeler le LLM pour répondre")
    parser.add_argument("--vector-only", action="store_true", help="RAG classique (sans graphe)")
    args = parser.parse_args()

    llm = LLM()
    with get_driver() as driver:
        if args.no_answer:
            text, r = None, retrieve(driver, llm, args.question, args.k, args.vector_only)
        else:
            text, r = answer(driver, llm, args.question, args.k, args.vector_only)

    print("Éléments retenus :")
    for h in r.hits:
        print(f"  {h.score:.3f}  {h.label:6} {h.name:38} ({h.why})")
    if args.context or args.no_answer:
        print("\n--- CONTEXTE ---\n" + r.context)
    if text:
        print("\n--- RÉPONSE ---\n" + text)
    llm.save_cache()
    print(f"\n{llm.usage}")


if __name__ == "__main__":
    main()
