"""Scores RAGAS (version 0.4, métriques `ragas.metrics.collections`).

Un LLM-juge note chaque (question, contexte, réponse, référence). Voir docs/concepts/ragas.md.

    ① recherche   context_recall      le contexte contient-il tout ce que dit la référence ?
                  context_precision   le contexte est-il utile, et le plus utile en premier ?
    ② génération  faithfulness        la réponse n'invente-t-elle rien par rapport au contexte ?
                  answer_relevancy    la réponse répond-elle à la question posée ?
    total         factual_correctness la réponse dit-elle la même chose que la référence ? (F1)

Juge : RAGAS_JUDGE_DEPLOYMENT dans .env (par défaut le même modèle que celui qui répond,
ce qui peut le rendre un peu indulgent : à garder en tête en lisant les scores).
Les réponses du juge sont mises en cache sur disque (data/cache/ragas/) : relancer ne coûte rien.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

from openai import AsyncAzureOpenAI
from ragas.cache import DiskCacheBackend
from ragas.embeddings.base import embedding_factory
from ragas.llms import llm_factory
from ragas.metrics.collections import (
    AnswerRelevancy,
    ContextPrecisionWithReference,
    ContextRecall,
    FactualCorrectness,
    Faithfulness,
)

import enrichment.llm  # noqa: F401  (charge .env)

CACHE_DIR = Path(__file__).resolve().parent.parent / "data" / "cache" / "ragas"
CONCURRENCY = 4  # appels simultanés au juge (limite de débit Azure)

RAGAS_METRICS = ["context_recall", "context_precision", "faithfulness", "answer_relevancy", "factual_correctness"]


def _build_metrics() -> dict:
    client = AsyncAzureOpenAI(
        azure_endpoint=os.environ["AZURE_OPENAI_ENDPOINT"],
        api_key=os.environ["AZURE_OPENAI_API_KEY"],
        api_version=os.environ.get("AZURE_OPENAI_API_VERSION", "2024-10-21"),
    )
    judge = os.environ.get("RAGAS_JUDGE_DEPLOYMENT") or os.environ["AZURE_OPENAI_CHAT_DEPLOYMENT"]
    cache = DiskCacheBackend(str(CACHE_DIR))
    llm = llm_factory(judge, provider="azure", client=client, cache=cache, temperature=0)
    embeddings = embedding_factory(
        "openai", model=os.environ["AZURE_OPENAI_EMBEDDING_DEPLOYMENT"], client=client, cache=cache
    )
    return {
        "context_recall": ContextRecall(llm=llm),
        "context_precision": ContextPrecisionWithReference(llm=llm),
        "faithfulness": Faithfulness(llm=llm),
        "answer_relevancy": AnswerRelevancy(llm=llm, embeddings=embeddings),
        "factual_correctness": FactualCorrectness(llm=llm, mode="f1"),
    }


async def _score_row(metrics: dict, row: dict, sem: asyncio.Semaphore) -> dict:
    q, resp, ctx, ref = row["question"], row["response"], row["contexts"], row["reference"]
    calls = {
        "context_recall": lambda m: m.ascore(user_input=q, retrieved_contexts=ctx, reference=ref),
        "context_precision": lambda m: m.ascore(user_input=q, reference=ref, retrieved_contexts=ctx),
        "faithfulness": lambda m: m.ascore(user_input=q, response=resp, retrieved_contexts=ctx),
        "answer_relevancy": lambda m: m.ascore(user_input=q, response=resp),
        "factual_correctness": lambda m: m.ascore(response=resp, reference=ref),
    }
    scores: dict[str, float | None] = {}
    for name, call in calls.items():
        async with sem:
            try:
                scores[name] = float((await call(metrics[name])).value)
            except Exception as e:  # un échec du juge ne doit pas arrêter toute l'évaluation
                print(f"  ! {row['id']} {row['system']} {name} : {type(e).__name__}: {e}")
                scores[name] = None
    return scores


async def _score_all(rows: list[dict]) -> list[dict]:
    metrics = _build_metrics()
    sem = asyncio.Semaphore(CONCURRENCY)
    return await asyncio.gather(*(_score_row(metrics, r, sem) for r in rows))


def ragas_scores(rows: list[dict]) -> list[dict]:
    """Une liste de scores par ligne, dans le même ordre que `rows`."""
    print(f"RAGAS : {len(rows)} réponses × {len(RAGAS_METRICS)} métriques…")
    return asyncio.run(_score_all(rows))
