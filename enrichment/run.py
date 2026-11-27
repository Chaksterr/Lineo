"""Enrichit le graphe avec l'IA : descriptions, tags, PII, embeddings.

Usage :
    uv run python -m enrichment.run              # tout
    uv run python -m enrichment.run --skip-describe
    uv run python -m enrichment.run --search "chiffre d'affaires"

Relancer ne coûte presque rien : tout ce qui n'a pas changé vient du cache (data/cache/).
"""

from __future__ import annotations

import argparse

from enrichment.describe import describe_all
from enrichment.embed import embed_all, semantic_search
from enrichment.llm import LLM
from ingestion.neo4j_writer import get_driver


def main() -> None:
    parser = argparse.ArgumentParser(description="Enrichissement IA du graphe")
    parser.add_argument("--skip-describe", action="store_true", help="ne refait pas les descriptions")
    parser.add_argument("--skip-embed", action="store_true", help="ne refait pas les embeddings")
    parser.add_argument("--search", help="tester la recherche sémantique avec une question")
    args = parser.parse_args()

    llm = LLM()
    with get_driver() as driver:
        if args.search:
            for label in ("Table", "Column"):
                print(f"{label}s les plus proches de « {args.search} » :")
                for r in semantic_search(driver, llm, args.search, label):
                    print(f"  {r['score']}  {r['name']}")
            return

        if not args.skip_describe:
            print(f"Descriptions et tags ({llm.chat_model}) :")
            print("  →", describe_all(driver, llm))
        if not args.skip_embed:
            print(f"Embeddings ({llm.embed_model}) :")
            print("  →", embed_all(driver, llm))
    print(llm.usage)


if __name__ == "__main__":
    main()
