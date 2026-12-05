"""Serveur MCP Lineo : expose les outils de `tools.py` à n'importe quel assistant compatible MCP
(Claude Desktop, Claude Code, Cursor, n8n, notre futur agent…).

Lancer :
    uv run python -m mcp_server.server        # transport stdio (tout client MCP : OpenCode, Cursor, VS Code, Codex, Claude…)

Couche FINE : aucune logique métier ici, seulement
- le nom et la DESCRIPTION de chaque outil (c'est ce que le LLM lit pour choisir l'outil),
- la description de chaque paramètre,
- les annotations (lecture seule, pas d'effet de bord).
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError as MCPToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from mcp_server import tools
from mcp_server.sql_guard import SQLRefused

INSTRUCTIONS = """Lineo connaît la plateforme data de l'entreprise : tables et colonnes dbt,
leur lignée (d'où vient chaque donnée, avec les transformations), l'impact d'une modification,
les clés, les tests et les données personnelles (PII).
Méthode conseillée :
- nom exact inconnu → search_tables d'abord, puis les autres outils avec le nom trouvé ;
- « d'où vient / comment est calculé » → get_lineage (direction upstream) ;
- « qu'est-ce qui casse si… » → impact_analysis ;
- « que veut dire / à quoi sert » → explain_column ;
- données personnelles, RGPD → find_pii ;
- vrais chiffres → run_sql (SELECT seulement, jamais de colonnes PII).
Tout est en lecture seule. Cite toujours les noms exacts des tables et colonnes."""

server = MCPServer(name="lineo", instructions=INSTRUCTIONS, version="0.1.0")

READ_ONLY = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)
TOOL = {"annotations": READ_ONLY, "structured_output": True}


def _call(fn, *args) -> dict:
    """Erreurs PRÉVUES (nom inconnu, SQL refusé) → ToolError du SDK : le message arrive à l'IA,
    qui peut se corriger. Toute autre exception reste un plantage : message masqué côté client,
    trace complète dans les logs du serveur (cf. erreur 008)."""
    try:
        return fn(*args)
    except (tools.ToolError, SQLRefused) as e:
        raise MCPToolError(str(e)) from e


NodeName = Annotated[
    str,
    Field(
        description="Nom d'une table (ex. 'stg_orders') ou d'une colonne (ex. 'stg_orders.order_id'). "
        "Un nom de colonne seul est accepté s'il n'est pas ambigu."
    ),
]


@server.tool(**TOOL)
def search_tables(
    query: Annotated[
        str,
        Field(
            description="Question ou mots-clés en langage naturel, "
            "ex. 'chiffre d'affaires', 'date de commande'."
        ),
    ],
    k: Annotated[int, Field(description="Nombre de colonnes à renvoyer (1 à 20).", ge=1, le=20)] = 5,
) -> dict[str, Any]:
    """Trouve les tables et colonnes dont le SENS correspond à la question (recherche sémantique
    + voisins dans le graphe). À utiliser en premier quand on ne connaît pas le nom exact."""
    return _call(tools.search_tables, query, k)


@server.tool(**TOOL)
def get_lineage(
    name: NodeName,
    direction: Annotated[
        Literal["upstream", "downstream", "both"],
        Field(description="'upstream' = d'où ça vient (origine), 'downstream' = ce qui en dépend."),
    ] = "upstream",
) -> dict[str, Any]:
    """Lignée d'une table ou d'une colonne. Pour une colonne : chemins complets avec chaque
    transformation (renamed, aggregated SUM/COUNT…, derived avec l'expression SQL).
    Répond à « d'où vient X ? », « comment est calculé X ? »."""
    return _call(tools.get_lineage, name, direction)


@server.tool(**TOOL)
def impact_analysis(name: NodeName) -> dict[str, Any]:
    """Ce qui casse si on supprime ou modifie une table, une colonne ou une métrique : modèles cassés,
    dashboards, métriques (KPI), colonnes en aval, modèles qui l'utilisent pour JOINDRE ou FILTRER (même si elle n'apparaît pas
    dans leur résultat), tests qui échoueraient, clés étrangères. Répond à « qu'est-ce qui casse si… »."""
    return _call(tools.impact_analysis, name)


@server.tool(**TOOL)
def explain_column(name: NodeName) -> dict[str, Any]:
    """Fiche complète d'une colonne (ou d'une table) : description humaine et IA, type, tags,
    PII, clé primaire/étrangère, tests, origine, avertissement si la documentation est obsolète.
    Accepte aussi une métrique dbt (KPI) : formule, tables et colonnes lues.
    Répond à « que veut dire X ? », « à quoi sert X ? », « comment est calculé tel indicateur ? »."""
    return _call(tools.explain_column, name)


@server.tool(**TOOL)
def find_pii(
    table: Annotated[str | None, Field(description="Limiter à une table (optionnel).")] = None,
) -> dict[str, Any]:
    """Liste TOUTES les colonnes contenant des données personnelles (PII : noms, emails…) avec leur
    catégorie, si elles sont documentées comme PII, où elles se propagent, et les copies suspectes
    détectées par la lignée. Ne renvoie jamais de valeurs. Pour le RGPD et la gouvernance."""
    return _call(tools.find_pii, table)


@server.tool(**TOOL)
def run_sql(
    query: Annotated[
        str,
        Field(
            description="UNE requête SELECT en SQL DuckDB. Pas de colonnes PII "
            "(sauf dans COUNT), pas de SELECT * sur une table avec PII."
        ),
    ],
    limit: Annotated[int, Field(description="Nombre maximum de lignes (1 à 1000).", ge=1, le=1000)] = 100,
) -> dict[str, Any]:
    """Exécute une requête de LECTURE sur l'entrepôt (DuckDB) pour obtenir de vrais chiffres.
    Refusé : écriture, plusieurs requêtes, fichiers, tables inconnues, colonnes PII. Le message
    d'erreur explique comment corriger. Utilise get_lineage / explain_column pour connaître les
    colonnes et les jointures (clés) avant d'écrire la requête."""
    return _call(tools.run_sql, query, limit)


if __name__ == "__main__":
    server.run()  # stdio
