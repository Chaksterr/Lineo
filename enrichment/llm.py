"""Seul point de contact avec le LLM (Azure OpenAI).

Si on change un jour de fournisseur, on ne modifie que ce fichier.

Économies de ressources :
- cache disque : une même demande n'est jamais payée deux fois ;
- sortie JSON structurée (json_schema) : pas de réponse mal formée à re-demander ;
- embeddings envoyés par lots, en dimension réduite ;
- compteur de tokens pour savoir ce que coûte chaque exécution.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv
from openai import AzureOpenAI

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

CACHE_FILE = Path(__file__).resolve().parent.parent / "data" / "cache" / "llm_cache.json"
EMBED_BATCH = 100  # textes par appel d'embeddings


@dataclass
class Usage:
    calls: int = 0
    cached: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    embedding_tokens: int = 0
    per_model: dict[str, int] = field(default_factory=dict)

    def __str__(self) -> str:
        return (
            f"{self.calls} appels LLM ({self.cached} depuis le cache) · "
            f"tokens : {self.prompt_tokens} entrée, {self.completion_tokens} sortie, "
            f"{self.embedding_tokens} embeddings"
        )


class LLM:
    def __init__(self) -> None:
        self.client = AzureOpenAI(
            azure_endpoint=os.environ["AZURE_OPENAI_ENDPOINT"],
            api_key=os.environ["AZURE_OPENAI_API_KEY"],
            api_version=os.environ.get("AZURE_OPENAI_API_VERSION", "2024-10-21"),
            max_retries=8,  # gros projet : Azure limite le débit (429), le client attend puis relance
        )
        self.chat_model = os.environ["AZURE_OPENAI_CHAT_DEPLOYMENT"]
        self.embed_model = os.environ["AZURE_OPENAI_EMBEDDING_DEPLOYMENT"]
        self.dimensions = int(os.environ.get("EMBEDDING_DIMENSIONS", "512"))
        self.usage = Usage()
        self._lock = threading.Lock()  # appels en parallèle (enrichissement d'un gros projet)
        self._cache: dict[str, object] = (
            json.loads(CACHE_FILE.read_text(encoding="utf-8")) if CACHE_FILE.exists() else {}
        )

    # --- cache -------------------------------------------------------------
    def _key(self, *parts: object) -> str:
        raw = json.dumps(parts, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def save_cache(self) -> None:
        with self._lock:
            data = json.dumps(self._cache, ensure_ascii=False)
        CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CACHE_FILE.with_suffix(".tmp")
        tmp.write_text(data, encoding="utf-8")
        tmp.replace(CACHE_FILE)  # jamais de cache à moitié écrit si on arrête au mauvais moment

    # --- chat → JSON -------------------------------------------------------
    def chat_json(self, system: str, user: str, schema: dict, schema_name: str = "result") -> dict:
        """Demande une réponse qui respecte EXACTEMENT le schéma JSON donné."""
        key = self._key("chat", self.chat_model, system, user, schema)
        if key in self._cache:
            self.usage.cached += 1
            return self._cache[key]  # type: ignore[return-value]

        response = self.client.chat.completions.create(
            model=self.chat_model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            response_format={
                "type": "json_schema",
                "json_schema": {"name": schema_name, "strict": True, "schema": schema},
            },
            temperature=0,  # réponses stables et reproductibles
        )
        result = json.loads(response.choices[0].message.content or "{}")
        with self._lock:
            self.usage.calls += 1
            if response.usage:
                self.usage.prompt_tokens += response.usage.prompt_tokens
                self.usage.completion_tokens += response.usage.completion_tokens
            self._cache[key] = result
        return result

    # --- chat → texte libre ------------------------------------------------
    def chat_text(self, system: str, user: str, max_tokens: int = 600) -> str:
        """Réponse rédigée (pour répondre à l'utilisateur). Même cache que chat_json."""
        key = self._key("text", self.chat_model, system, user, max_tokens)
        if key in self._cache:
            self.usage.cached += 1
            return self._cache[key]  # type: ignore[return-value]
        response = self.client.chat.completions.create(
            model=self.chat_model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            temperature=0,
            max_tokens=max_tokens,
        )
        self.usage.calls += 1
        if response.usage:
            self.usage.prompt_tokens += response.usage.prompt_tokens
            self.usage.completion_tokens += response.usage.completion_tokens
        text = response.choices[0].message.content or ""
        self._cache[key] = text
        return text

    # --- embeddings --------------------------------------------------------
    def embed(self, texts: list[str]) -> list[list[float]]:
        """Un vecteur par texte. Seuls les textes absents du cache sont envoyés, par lots."""
        keys = [self._key("embed", self.embed_model, self.dimensions, t) for t in texts]
        missing = [i for i, k in enumerate(keys) if k not in self._cache]
        self.usage.cached += len(texts) - len(missing)

        for start in range(0, len(missing), EMBED_BATCH):
            batch = missing[start : start + EMBED_BATCH]
            response = self.client.embeddings.create(
                model=self.embed_model,
                input=[texts[i] for i in batch],
                dimensions=self.dimensions,
            )
            self.usage.calls += 1
            self.usage.embedding_tokens += response.usage.total_tokens
            for i, item in zip(batch, response.data, strict=True):
                self._cache[keys[i]] = item.embedding

        return [self._cache[k] for k in keys]  # type: ignore[misc]
