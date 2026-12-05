"""Les 3 systèmes comparés à l'étape 5. Même question, même LLM, même prompt : seule la RECHERCHE change.

    A. rag_human   RAG classique sur la doc HUMAINE seule (schema.yml)  → ce qu'on aurait sans Lineo
    B. rag_ai      RAG classique sur la doc enrichie par l'IA           → gain de l'étape 2 (B − A)
    C. graphrag    vecteurs + graphe                                    → gain de l'étape 3 (C − B)

A n'existe pas dans Lineo : on le reconstruit ici, en mémoire, pour ne pas toucher au graphe.
Ses textes ne contiennent que ce qu'un humain a écrit (nom, type, description schema.yml).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from neo4j import Driver

from enrichment.llm import LLM
from graphrag.retriever import ANSWER_SYSTEM, retrieve

SYSTEMS = ("rag_human", "rag_ai", "graphrag")


@dataclass
class Output:
    system: str
    response: str
    contexts: list[str]  # morceaux de contexte, dans l'ordre de classement
    hits: list[str] = field(default_factory=list)  # noms retenus : "orders" ou "orders.amount"


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    return dot / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


class HumanDocIndex:
    """Index vectoriel en mémoire sur la documentation humaine seule (système A)."""

    def __init__(self, driver: Driver, llm: LLM) -> None:
        tables = driver.execute_query(
            """MATCH (t:Table) OPTIONAL MATCH (t)-[:HAS_COLUMN]->(c:Column)
               RETURN t.name AS name, t.kind AS kind, t.description AS description, collect(c.name) AS columns
               ORDER BY name"""
        ).records
        columns = driver.execute_query(
            """MATCH (c:Column)
               RETURN c.table AS table, c.name AS name, c.data_type AS data_type, c.description AS description
               ORDER BY table, name"""
        ).records

        self.items: list[tuple[str, str, str]] = []  # (label, nom, texte)
        for t in tables:
            parts = [f"Table {t['name']} ({t['kind']})"]
            if t["description"]:
                parts.append(t["description"])
            if t["columns"]:
                parts.append("Colonnes: " + ", ".join(sorted(t["columns"])))
            self.items.append(("Table", t["name"], ". ".join(parts)))
        for c in columns:
            parts = [f"Colonne {c['table']}.{c['name']} ({c['data_type'] or 'type inconnu'})"]
            if c["description"]:
                parts.append(c["description"])
            self.items.append(("Column", f"{c['table']}.{c['name']}", ". ".join(parts)))

        self.vectors = llm.embed([text for _, _, text in self.items])

    def search(self, vector: list[float], k: int) -> list[tuple[str, str]]:
        """Comme le système B : les k tables ET les k colonnes les plus proches, triées ensemble."""
        scored = [(_cosine(vector, v), item) for item, v in zip(self.items, self.vectors, strict=True)]
        best: list[tuple[float, tuple[str, str, str]]] = []
        for label in ("Table", "Column"):
            best += sorted((s for s in scored if s[1][0] == label), key=lambda s: s[0], reverse=True)[:k]
        best.sort(key=lambda s: s[0], reverse=True)
        return [(name, text) for _, (_, name, text) in best]


def _generate(llm: LLM, question: str, contexts: list[str]) -> str:
    context = "\n\n".join(contexts)
    return llm.chat_text(ANSWER_SYSTEM, f"CONTEXTE :\n{context}\n\nQUESTION : {question}")


def run_system(
    system: str, driver: Driver, llm: LLM, question: str, k: int, human_index: HumanDocIndex | None = None
) -> Output:
    if system == "rag_human":
        assert human_index is not None
        [vector] = llm.embed([question])
        found = human_index.search(vector, k)
        contexts = [f"- {text}" for _, text in found]
        return Output(system, _generate(llm, question, contexts), contexts, [name for name, _ in found])

    if system in ("rag_ai", "graphrag"):
        r = retrieve(driver, llm, question, k=k, vector_only=(system == "rag_ai"))
        return Output(system, _generate(llm, question, r.blocks), r.blocks, [h.name for h in r.hits])

    raise ValueError(f"système inconnu : {system}")
