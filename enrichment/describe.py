"""L'IA décrit chaque table et chaque colonne, et ajoute des tags (PII, money, date…).

- 1 appel LLM par table (toutes ses colonnes d'un coup).
- Le prompt contient le CONTEXTE DU GRAPHE : SQL, origine de chaque colonne et sa transformation,
  clés, tests. L'IA décrit à partir de faits, pas de suppositions.
- Ordre de la lignée (sources d'abord) : une table profite des descriptions de ses sources.
- Les descriptions humaines (schema.yml) ne sont jamais écrasées : l'IA écrit dans `ai_description`.
"""

from __future__ import annotations

import os
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from neo4j import Driver

from enrichment.llm import LLM

LANGUAGE = os.environ.get("DESCRIPTION_LANGUAGE", "French")
WORKERS = int(os.environ.get("ENRICH_WORKERS", "8"))  # appels LLM en parallèle (tables d'un même niveau)
MAX_SQL_CHARS = 4000

COLUMN_TAGS = [
    "id",
    "primary_key",
    "foreign_key",
    "pii",
    "money",
    "date",
    "timestamp",
    "status",
    "category",
    "count",
    "metric",
    "text",
    "boolean",
    "other",
]
PII_CATEGORIES = [
    "none",
    "name",
    "email",
    "phone",
    "address",
    "birth_date",
    "government_id",
    "financial",
    "health",
    "location",
    "other",
]

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["table_description", "table_tags", "columns"],
    "properties": {
        "table_description": {"type": "string"},
        "table_tags": {"type": "array", "items": {"type": "string"}},
        "columns": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "description", "tags", "pii", "pii_category"],
                "properties": {
                    "name": {"type": "string"},
                    "description": {"type": "string"},
                    "tags": {"type": "array", "items": {"type": "string", "enum": COLUMN_TAGS}},
                    "pii": {"type": "boolean"},
                    "pii_category": {"type": "string", "enum": PII_CATEGORIES},
                },
            },
        },
    },
}

SYSTEM = f"""You are a senior data engineer writing a data catalog.
Write every description in {LANGUAGE}, in 1 or 2 short, plain sentences a business user understands.
Rules:
- Base yourself ONLY on the facts given (SQL, lineage, transformations, keys, tests, existing docs).
  If the business meaning is uncertain, describe what the data is technically; never invent.
- Mention a transformation when it matters (renamed from X, sum of Y per customer, converted from cents…).
- table_tags: 2 to 5 short lowercase words (layer such as raw/staging/mart, and business domain).
- pii = true only if the column can identify a real person directly
  (name, email, phone, address, birth date, government id, precise location).
  Technical ids are NOT pii. If pii is false, pii_category = "none".
- Return exactly one entry per column listed, with the same column name."""


def _fetch_graph(driver: Driver) -> dict:
    """Tout le contexte utile en quelques requêtes (pas une requête par colonne)."""
    q = lambda cypher: driver.execute_query(cypher).records  # noqa: E731
    return {
        "tables": q("""MATCH (t:Table) RETURN t.id AS id, t.name AS name, t.kind AS kind,
                       t.materialized AS materialized, t.description AS description, t.sql AS sql"""),
        "columns": q("""MATCH (t:Table)-[:HAS_COLUMN]->(c:Column)
                        RETURN t.id AS table_id, c.id AS id, c.name AS name, c.data_type AS type,
                               c.description AS description, c.is_primary_key AS pk,
                               c.in_warehouse AS in_warehouse"""),
        "flows": q("""MATCH (s:Column)-[f:FLOWS_TO]->(c:Column)
                      RETURN c.id AS dst, s.id AS src, s.table + '.' + s.name AS src_name,
                             f.type AS type, f.expression AS expression"""),
        "refs": q("""MATCH (c:Column)-[:REFERENCES]->(p:Column)
                     RETURN c.id AS col, p.table + '.' + p.name AS target"""),
        "tests": q("""MATCH (c:Column)-[:TESTED_BY]->(x:Test) RETURN c.id AS col, x.test_type AS type"""),
        "feeds": q("""MATCH (a:Table)-[:FEEDS]->(b:Table) RETURN a.id AS parent, b.id AS child"""),
    }


def _lineage_order(table_ids: list[str], feeds: list) -> list[str]:
    """Tri topologique : une table vient toujours après ses sources."""
    parents = defaultdict(set)
    for f in feeds:
        parents[f["child"]].add(f["parent"])
    ordered, done = [], set()

    def visit(tid: str) -> None:
        if tid in done:
            return
        done.add(tid)
        for p in sorted(parents[tid]):
            visit(p)
        ordered.append(tid)

    for tid in sorted(table_ids):
        visit(tid)
    return ordered


def _indexes(g: dict) -> tuple[dict, dict, dict]:
    """Flux, clés étrangères et tests par colonne : calculés UNE fois, pas à chaque table."""
    flows = defaultdict(list)
    for f in sorted(g["flows"], key=lambda f: f["src"]):
        flows[f["dst"]].append(f)
    refs = {r["col"]: r["target"] for r in g["refs"]}
    tests = defaultdict(list)
    for t in g["tests"]:
        tests[t["col"]].append(t["type"])
    return flows, refs, tests


def _lineage_layers(table_ids: list[str], feeds: list) -> list[list[str]]:
    """Niveaux de lignée : une table est un niveau après la plus profonde de ses sources.
    Les tables d'un même niveau ne dépendent pas les unes des autres : on peut les décrire en parallèle."""
    order = _lineage_order(table_ids, feeds)
    parents = defaultdict(set)
    for f in feeds:
        parents[f["child"]].add(f["parent"])
    depth: dict[str, int] = {}
    for tid in order:  # ordre topologique : les sources ont déjà leur niveau
        depth[tid] = 1 + max((depth[p] for p in parents[tid] if p in depth), default=-1)
    layers: list[list[str]] = [[] for _ in range(max(depth.values(), default=-1) + 1)]
    for tid in order:
        layers[depth[tid]].append(tid)
    return layers


def _prompt(table, columns, g, ai_desc: dict[str, str], parents, children, idx=None) -> str:
    flows, refs, tests = idx or _indexes(g)

    lines = [
        f"TABLE: {table['name']}  (dbt {table['kind']}, materialized as {table['materialized']})",
        f"Existing human description: {table['description'] or '(none)'}",
        f"Built from: {', '.join(parents) or '(nothing, raw data)'}",
        f"Used by: {', '.join(children) or '(nothing)'}",
        "",
        "COLUMNS:",
    ]
    for c in columns:
        facts = [f"type {c['type'] or 'unknown'}"]
        if c["pk"]:
            facts.append("primary key")
        if c["id"] in refs:
            facts.append(f"foreign key -> {refs[c['id']]}")
        if tests[c["id"]]:
            facts.append("tests: " + ", ".join(sorted(set(tests[c["id"]]))))
        if not c["in_warehouse"]:
            facts.append("WARNING: documented but does not exist in the warehouse")
        lines.append(f"- {c['name']} ({'; '.join(facts)})")
        if c["description"]:
            lines.append(f"    human doc: {c['description']}")
        for f in flows[c["id"]]:
            how = f["type"] + (f": {f['expression']}" if f["expression"] else "")
            src_doc = ai_desc.get(f["src"], "")
            lines.append(
                f"    comes from {f['src_name']} [{how}]"
                + (f" — source meaning: {src_doc}" if src_doc else "")
            )

    sql = (table["sql"] or "")[:MAX_SQL_CHARS]
    lines += ["", "SQL:", sql or "(seed: loaded from a CSV file, no SQL)"]
    return "\n".join(lines)


def describe_all(driver: Driver, llm: LLM, verbose: bool = True) -> dict[str, int]:
    g = _fetch_graph(driver)
    tables = {t["id"]: t for t in g["tables"]}
    # Neo4j ne garantit pas l'ordre des résultats : on trie TOUT, sinon le prompt change d'une base
    # à l'autre et le cache (clé = empreinte du prompt) ne sert plus. Cf. erreur 009.
    cols_by_table = defaultdict(list)
    for c in sorted(g["columns"], key=lambda c: c["name"]):
        cols_by_table[c["table_id"]].append(c)
    parents, children = defaultdict(list), defaultdict(list)
    for f in sorted(g["feeds"], key=lambda f: (f["parent"], f["child"])):
        parents[f["child"]].append(tables[f["parent"]]["name"])
        children[f["parent"]].append(tables[f["child"]]["name"])

    ai_desc: dict[str, str] = {}  # id colonne -> description (humaine sinon IA), pour les tables suivantes
    stats = {"tables": 0, "columns": 0, "pii": 0, "missing": 0}

    idx = _indexes(g)

    def ask(tid: str) -> tuple[str, dict, dict]:
        """Appel LLM pour une table (+ relance si des colonnes manquent). Rien n'est écrit ici."""
        table, columns = tables[tid], cols_by_table[tid]
        prompt = _prompt(table, columns, g, ai_desc, parents[tid], children[tid], idx)
        result = llm.chat_json(SYSTEM, prompt, SCHEMA, schema_name="table_catalog")
        by_name = {c["name"].lower(): c for c in result["columns"]}

        # Même avec temperature=0 et un schéma JSON strict, le LLM peut OUBLIER une colonne
        # (le schéma impose la forme de chaque entrée, pas leur nombre). On vérifie, et on relance
        # une fois, seulement pour les colonnes manquantes. Cf. erreur 010.
        forgotten = [c["name"] for c in columns if c["name"] not in by_name]
        if forgotten:
            retry = llm.chat_json(
                SYSTEM,
                prompt
                + "\n\nIMPORTANT: a previous answer omitted these columns: "
                + ", ".join(forgotten)
                + ". Return entries for these columns ONLY.",
                SCHEMA,
                schema_name="table_catalog",
            )
            for c in retry["columns"]:
                if c["name"].lower() in forgotten:
                    by_name.setdefault(c["name"].lower(), c)
            if verbose:
                print(
                    f"  {table['name']:15} relance pour {len(forgotten)} colonne(s) oubliée(s) : "
                    + ", ".join(forgotten)
                )
        return tid, result, by_name

    layers = _lineage_layers(list(tables), g["feeds"])
    done_tables = 0
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for layer in layers:
            # Les sources sont déjà décrites (niveaux précédents) : les prompts sont les mêmes
            # qu'en séquentiel, donc le cache reste valable.
            for tid, result, by_name in pool.map(ask, layer):
                table, columns = tables[tid], cols_by_table[tid]
                rows = []
                for c in columns:
                    r = by_name.get(c["name"])
                    if r is None:
                        stats["missing"] += 1
                        continue
                    tags = sorted(set(r["tags"]) | ({"pii"} if r["pii"] else set()))
                    rows.append(
                        {
                            "id": c["id"],
                            "description": r["description"],
                            "tags": tags,
                            "pii": r["pii"],
                            "pii_category": r["pii_category"],
                        }
                    )
                    ai_desc[c["id"]] = c["description"] or r["description"]
                    stats["pii"] += int(r["pii"])

                driver.execute_query(
                    """MATCH (t:Table {id: $id})
                       SET t.ai_description = $description, t.tags = $tags""",
                    id=tid,
                    description=result["table_description"],
                    tags=result["table_tags"],
                )
                driver.execute_query(
                    """UNWIND $rows AS row
                       MATCH (c:Column {id: row.id})
                       SET c.ai_description = row.description, c.tags = row.tags,
                           c.pii = row.pii, c.pii_category = row.pii_category""",
                    rows=rows,
                )
                stats["tables"] += 1
                stats["columns"] += len(rows)
                if verbose:
                    print(f"  {table['name']:15} {len(rows):2} colonnes décrites  tags={result['table_tags']}")
            done_tables += len(layer)
            llm.save_cache()  # sauvegarde à chaque niveau : un arrêt ne fait pas perdre ce qui est payé
            if verbose:
                print(f"  — niveau terminé : {done_tables}/{len(tables)} tables · {llm.usage}", flush=True)

    llm.save_cache()
    return stats
