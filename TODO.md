# TODO : Lineo

Légende : `[ ]` à faire · `[x]` fait

On avance **étape par étape** : on ne passe pas à la suivante tant que la précédente ne marche pas.
Chaque étape est expliquée dans [`docs/etapes/`](docs/etapes/). Les concepts rencontrés sont dans [`docs/concepts/`](docs/concepts/), les erreurs dans [`docs/erreurs/`](docs/erreurs/).

---

## Étape 0 : Préparer l'environnement
- [x] Vérifier les outils (Python, uv, Docker, git)
- [x] Créer le projet Python (`pyproject.toml`, `.venv`, Python 3.12)
- [x] Lancer Neo4j avec Docker Compose
- [x] Récupérer le projet dbt `jaffle_shop`
- [x] Installer dbt (`dbt-duckdb`) et générer `manifest.json`
- [x] Charger les données de test dans DuckDB (`dbt build`)

**Terminé quand :** Neo4j répond sur http://localhost:7474 et `manifest.json` existe.

## Étape 1 : Construire la carte (`ingestion/`)
- [x] Générer `catalog.json` (`dbt docs generate`) pour avoir toutes les colonnes
- [x] Lire `manifest.json` (modèles, sources, seeds, colonnes, tests)
- [x] Créer les nœuds `Table`, `Column`, `Test` dans Neo4j
- [x] Créer les liens `FEEDS`, `HAS_COLUMN`, `TESTED_BY`
- [x] (optionnel) Lignée colonne par colonne avec SQLGlot
- [x] Commande `python -m ingestion.load`
- [x] Vérifier : idempotence, impact de `stg_orders`, PII cachée
- [x] Clés primaires (`is_primary_key`) et étrangères (`REFERENCES`)
- [x] Type de transformation sur `FLOWS_TO` (direct, renamed, aggregated, derived)
- [x] Dépendances cachées `JOINS_ON` / `FILTERS`
- [ ] (plus tard) Grain des modèles (`GROUP BY`)
- [ ] (plus tard) Couche métier : KPI, propriétaires, domaines (`business.yml` ou Tuva)
- [ ] Tests automatiques (pytest) pour `ingestion/` (MCP et run_sql : faits)

**Terminé quand :** on voit le graphe des tables dans Neo4j Browser.

## Étape 2 : Enrichir avec l'IA (`enrichment/`)
- [x] Configurer Azure OpenAI (endpoint, clé, noms des déploiements dans `.env`)
- [x] Petit module `llm.py` (client Azure, JSON structuré, cache) pour changer de fournisseur facilement
- [x] Générer description + tags (`PII`, `money`, `date`) : **1 appel par table** (toutes ses colonnes d'un coup)
- [x] Calculer les embeddings (par lots, `text-embedding-3-small`, dimension réduite)
- [x] Ne pas recalculer ce qui n'a pas changé (hash du SQL + doc)
- [x] Créer l'index vectoriel dans Neo4j

- [ ] (plus tard) Relecture humaine des descriptions IA
- [ ] (plus tard) PII : traiter les identifiants pseudonymes (RGPD strict)

**Terminé quand :** chaque nœud a une description, des tags et un vecteur.

## Étape 3 : Recherche GraphRAG (`graphrag/`)
- [x] Recherche vectorielle : question → tables proches
- [x] Parcours du graphe : amont (lignée) et aval (impact)
- [x] Construire le contexte pour le LLM

- [x] Recherche hybride (noms exacts) + reclassement par les voisins + diversité
- [x] Réponse LLM + mode `--vector-only` (RAG classique) pour comparer

**Terminé quand :** une question renvoie les bonnes tables et leurs liens.

## Étape 4 : Outils MCP (`mcp_server/`)
- [x] `search_tables`
- [x] `get_lineage`
- [x] `impact_analysis`
- [x] `explain_column`
- [x] `find_pii`
- [x] `run_sql` (SQLGlot : `SELECT` seulement + limite de lignes)
- [x] Tester avec un vrai client MCP (stdio) + 28 tests pytest
- [x] Tester dans Claude Code : 3 questions, bons outils choisis seuls (docs/etapes/04-mcp.md)

**Terminé quand :** Claude Desktop répond à « qu'est-ce qui casse si je supprime `stg_orders` ? » avec nos outils.

> ✅ Étapes 0 → 4 = démo complète. La suite est un bonus.

## Étape 5 : Agents (`agents/`)
- [ ] Routeur LangGraph
- [ ] Agents Lineage, Glossary, SQL, Governance
- [ ] Garde-fous (max étapes, pas de valeurs PII, « je ne sais pas »)

## Étape 6 : API + interface (`api/`, `ui/`)
- [ ] Endpoint FastAPI `/ask`
- [ ] Chat Streamlit (+ vue du graphe)
- [ ] Tout dans `docker compose`

## Étape 7 : Évaluation (`evaluation/`)
- [ ] 50 questions avec réponses attendues
- [ ] RAG classique (baseline) : `--vector-only`, ET une variante sur la doc humaine seule (sinon biais)
- [ ] Scores RAGAS des deux systèmes
- [ ] Suivi dans MLflow
- [ ] Remplir le tableau du README

## Étape 8 : Finaliser
- [ ] README (installation, résultats, captures)
- [ ] Vidéo de démo
- [ ] GitHub Actions
- [ ] (optionnel) Tester sur le projet dbt de GitLab
