"""GraphRAG : retrouver les bons éléments du graphe pour une question, puis suivre leurs liens.

    question
       │
       ▼
  ① points de départ   recherche vectorielle (sens) + noms cités dans la question (exact)
       │
       ▼
  ② reclassement       on ajoute les VOISINS des meilleurs résultats (lignée de colonnes, même table)
       │               et on reclasse tout par proximité de sens avec la question
       ▼
  ③ parcours           pour les gagnants : amont (origine), aval (impact), jointures, clés, tests, PII
       │
       ▼
  ④ contexte           texte compact et factuel, prêt pour le LLM

Mode `vector_only=True` : seulement ① par vecteurs, sans graphe → sert de point de comparaison
(RAG classique) pour l'évaluation de l'étape 5.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from neo4j import Driver

from enrichment.llm import LLM

MAX_DEPTH = 6  # longueur max d'un chemin de lignée
NAME_MATCH_BONUS = 0.3  # un nom cité tel quel dans la question est presque sûrement le sujet


@dataclass
class Hit:
    id: str
    label: str  # Table | Column
    name: str  # "orders" ou "orders.amount"
    score: float
    why: str  # vector | name | neighbor


@dataclass
class Retrieval:
    question: str
    hits: list[Hit] = field(default_factory=list)
    blocks: list[str] = field(default_factory=list)  # un morceau de contexte par élément retenu (RAGAS)

    @property
    def context(self) -> str:
        return "\n\n".join(self.blocks)


# ---------------------------------------------------------------------------
# ① Points de départ
# ---------------------------------------------------------------------------
def _vector_hits(driver: Driver, vector: list[float], k: int) -> list[Hit]:
    hits = []
    for label in ("Table", "Column"):
        records = driver.execute_query(
            f"""CALL db.index.vector.queryNodes('{label.lower()}_embedding', $k, $v)
                YIELD node, score
                RETURN node.id AS id, coalesce(node.table + '.', '') + node.name AS name, score""",
            k=k,
            v=vector,
        ).records
        hits += [Hit(r["id"], label, r["name"], r["score"], "vector") for r in records]
    return hits


def _name_hits(driver: Driver, question: str) -> list[Hit]:
    """Noms de tables / colonnes écrits tels quels dans la question (ex. `stg_orders`)."""
    words = set(re.findall(r"[a-zA-Z_][a-zA-Z0-9_]*(?:\.[a-zA-Z_][a-zA-Z0-9_]*)?", question.lower()))
    if not words:
        return []
    records = driver.execute_query(
        """MATCH (n) WHERE (n:Table OR n:Column)
             AND (toLower(n.name) IN $words OR toLower(n.table + '.' + n.name) IN $words)
           RETURN n.id AS id, labels(n)[0] AS label,
                  coalesce(n.table + '.', '') + n.name AS name""",
        words=list(words),
    ).records
    # un nom de colonne seul (« amount ») existe dans plusieurs tables : on les garde toutes
    return [Hit(r["id"], r["label"], r["name"], 1.0, "name") for r in records]


# ---------------------------------------------------------------------------
# ② Reclassement par les voisins du graphe
# ---------------------------------------------------------------------------
def _rerank_with_neighbors(driver: Driver, vector: list[float], seeds: list[Hit], k: int) -> list[Hit]:
    """Ajoute les voisins des meilleurs résultats puis reclasse tout par similarité avec la question.

    Exemple : « paiement par carte bancaire » trouve `payment_method` ; son voisin en aval
    `orders.credit_card_amount` est en fait plus proche de la question → il remonte.
    """
    seed_ids = [h.id for h in seeds]
    records = driver.execute_query(
        """
        MATCH (s) WHERE s.id IN $ids
        CALL (s) {
            // colonnes reliées par la lignée (amont ou aval, 1 à 2 pas)
            MATCH (s:Column)-[:FLOWS_TO*1..2]-(n:Column) RETURN n
            UNION
            // colonnes de la même table
            MATCH (s:Column)<-[:HAS_COLUMN]-(:Table)-[:HAS_COLUMN]->(n:Column) RETURN n
            UNION
            // tables voisines (FEEDS) et table de la colonne
            MATCH (s:Table)-[:FEEDS]-(n:Table) RETURN n
            UNION
            MATCH (s:Column)<-[:HAS_COLUMN]-(n:Table) RETURN n
            UNION
            RETURN s AS n
        }
        WITH DISTINCT n WHERE n.embedding IS NOT NULL
        RETURN n.id AS id, labels(n)[0] AS label, coalesce(n.table + '.', '') + n.name AS name,
               vector.similarity.cosine(n.embedding, $v) AS score
        """,
        ids=seed_ids,
        v=vector,
    ).records

    named = {h.id for h in seeds if h.why == "name"}
    by_id: dict[str, Hit] = {}
    for r in records:
        why = "name" if r["id"] in named else ("vector" if r["id"] in seed_ids else "neighbor")
        # même échelle que l'index vectoriel de Neo4j : (1 + cosinus) / 2
        score = (1 + r["score"]) / 2 + (NAME_MATCH_BONUS if why == "name" else 0)
        by_id[r["id"]] = Hit(r["id"], r["label"], r["name"], round(score, 3), why)
    ranked = sorted(by_id.values(), key=lambda h: h.score, reverse=True)

    # Diversité : une simple copie (direct/renamed) d'une colonne déjà retenue n'apporte rien,
    # son contexte (origine, aval) contient déjà l'autre. On la saute pour laisser la place.
    copies = _copy_groups(driver, [h.id for h in ranked if h.label == "Column"])
    cols: list[Hit] = []
    for h in (h for h in ranked if h.label == "Column"):
        if any(c.id in copies.get(h.id, set()) for c in cols):
            continue
        cols.append(h)
        if len(cols) == k:
            break
    # on garde les meilleures colonnes ET les meilleures tables (questions sur l'un ou l'autre)
    tables = [h for h in ranked if h.label == "Table"][: max(2, k // 2)]
    return sorted(cols + tables, key=lambda h: h.score, reverse=True)


def _copy_groups(driver: Driver, col_ids: list[str]) -> dict[str, set[str]]:
    """Pour chaque colonne : les colonnes qui sont la même donnée (chaîne de copies/renommages)."""
    records = driver.execute_query(
        f"""MATCH (c:Column) WHERE c.id IN $ids
            OPTIONAL MATCH p=(c)-[:FLOWS_TO*1..{MAX_DEPTH}]-(o:Column)
            WHERE all(r IN relationships(p) WHERE r.type IN ['direct', 'renamed'])
            RETURN c.id AS id, collect(DISTINCT o.id) AS same""",
        ids=col_ids,
    ).records
    return {r["id"]: set(r["same"]) for r in records}


# ---------------------------------------------------------------------------
# ③ Parcours du graphe autour des gagnants
# ---------------------------------------------------------------------------
def _fmt_step(rel_type: str | None, expression: str | None) -> str:
    """Transformation écrite APRÈS la colonne qu'elle produit : « B (= SUM(x), aggregated) ».

    Cf. erreur 006 : avec « A → [SUM] B », le LLM croyait que la somme était faite dans A.
    """
    if not rel_type or rel_type == "direct":
        return ""
    if rel_type == "renamed":
        return " (renommée)"
    return f" (= {expression}, {rel_type})" if expression else f" ({rel_type})"


def _column_kpis(driver: Driver, col_id: str) -> dict:
    """Métriques et dashboards qui dépendent de la colonne (elle-même, ses descendantes, ses jointures)."""
    rec = driver.execute_query(
        f"""MATCH (c:Column {{id: $id}})
            OPTIONAL MATCH (c)-[:FLOWS_TO*0..{MAX_DEPTH}]->(d:Column)
            WITH collect(DISTINCT d) AS cols
            CALL (cols) {{
                UNWIND cols AS x
                // calculées depuis la colonne ou une descendante…
                OPTIONAL MATCH (x)-[:COMPUTES]->(:Metric)-[:FEEDS*0..{MAX_DEPTH}]->(m1:Metric)
                // …ou posées sur un modèle qui joint/filtre sur elle (tout le modèle casse)
                OPTIONAL MATCH (x)-[:JOINS_ON|FILTERS]->(:Table)-[:FEEDS*1..{MAX_DEPTH}]->(m2:Metric)
                WITH collect(DISTINCT m1) + collect(DISTINCT m2) AS ms
                RETURN [m IN ms | m.name + ' = ' + m.formula] AS metrics
            }}
            CALL (cols) {{
                UNWIND cols AS x
                MATCH (t:Table) WHERE (t)-[:HAS_COLUMN]->(x) OR (x)-[:JOINS_ON|FILTERS]->(t)
                MATCH (t)-[:FEEDS*0..{MAX_DEPTH}]->(b:Dashboard)
                RETURN collect(DISTINCT b.name) AS dashboards
            }}
            RETURN metrics, dashboards""",
        id=col_id,
    ).records[0]
    return {"metrics": sorted(set(rec["metrics"])), "dashboards": rec["dashboards"]}


def _column_facts(driver: Driver, col_id: str) -> str:
    rec = driver.execute_query(
        """
        MATCH (t:Table)-[:HAS_COLUMN]->(c:Column {id: $id})
        OPTIONAL MATCH (c)-[:TESTED_BY]->(x:Test)
        OPTIONAL MATCH (c)-[:REFERENCES]->(pk:Column)
        OPTIONAL MATCH (fk:Column)-[:REFERENCES]->(c)
        RETURN c, t.name AS table, t.kind AS kind,
               collect(DISTINCT x.test_type + CASE WHEN coalesce(x.detail, '') = '' THEN '' ELSE ' (' + x.detail + ')' END) AS tests,
               collect(DISTINCT pk.table + '.' + pk.name) AS refs,
               collect(DISTINCT fk.table + '.' + fk.name) AS referenced_by
        """,
        id=col_id,
    ).records[0]
    c = rec["c"]

    # Origine : chemins complets depuis les colonnes sources (sans parent)
    up = driver.execute_query(
        f"""MATCH p=(src:Column)-[:FLOWS_TO*1..{MAX_DEPTH}]->(c:Column {{id: $id}})
            WHERE NOT ()-[:FLOWS_TO]->(src)
            RETURN [n IN nodes(p) | n.table + '.' + n.name] AS names,
                   [r IN relationships(p) | [r.type, r.expression]] AS steps""",
        id=col_id,
    ).records
    # Impact : colonnes en aval + modèles qui utilisent la colonne (ou ses descendantes) pour joindre/filtrer
    down = driver.execute_query(
        f"""MATCH (c:Column {{id: $id}})
            OPTIONAL MATCH (c)-[:FLOWS_TO*1..{MAX_DEPTH}]->(d:Column)
            WITH c, collect(DISTINCT d) AS desc
            UNWIND desc + [c] AS x
            OPTIONAL MATCH (x)-[u:JOINS_ON|FILTERS]->(m:Table)
            RETURN [d IN desc | d.table + '.' + d.name + CASE WHEN d.pii THEN ' (PII)' ELSE '' END] AS columns,
                   collect(DISTINCT CASE WHEN m IS NULL THEN null
                                         ELSE m.name + ' (' + toLower(type(u)) + ' via ' + x.table + '.' + x.name + ')' END) AS used_in""",
        id=col_id,
    ).records[0]

    lines = [
        f"### Colonne {c['table']}.{c['name']} ({c.get('data_type') or '?'}) — table {rec['table']} ({rec['kind']})"
    ]
    for label, key in (("Description (humaine)", "description"), ("Description (IA)", "ai_description")):
        if c.get(key):
            lines.append(f"- {label} : {c[key]}")
    if c.get("tags"):
        lines.append(f"- Tags : {', '.join(c['tags'])}")
    if c.get("pii"):
        lines.append(f"- DONNÉE PERSONNELLE : oui ({c.get('pii_category')})")
    if c.get("is_primary_key"):
        lines.append("- Clé primaire")
    if rec["refs"]:
        lines.append(f"- Clé étrangère vers : {', '.join(rec['refs'])}")
    if rec["referenced_by"]:
        lines.append(f"- Référencée par : {', '.join(rec['referenced_by'])}")
    if rec["tests"]:
        lines.append(f"- Tests : {', '.join(sorted(rec['tests']))}")
    if c.get("in_warehouse") is False:
        lines.append("- ATTENTION : documentée mais absente de la base (documentation obsolète)")
    for path in up:
        chain = path["names"][0]
        for name, (rtype, expr) in zip(path["names"][1:], path["steps"], strict=True):
            chain += f" → {name}{_fmt_step(rtype, expr)}"
        lines.append(f"- Origine : {chain}")
    if not up:
        lines.append("- Origine : colonne source (aucune colonne en amont)")
    lines.append(f"- Colonnes en aval : {', '.join(sorted(down['columns'])) or 'aucune'}")
    if down["used_in"]:
        lines.append(f"- Utilisée pour joindre/filtrer dans : {', '.join(sorted(down['used_in']))}")
    kpi = _column_kpis(driver, col_id)
    if kpi["metrics"]:
        lines.append(f"- Métriques (KPI) touchées : {'; '.join(sorted(kpi['metrics']))}")
    if kpi["dashboards"]:
        lines.append(f"- Dashboards touchés : {', '.join(sorted(kpi['dashboards']))}")
    return "\n".join(lines)


def _table_facts(driver: Driver, table_id: str) -> str:
    rec = driver.execute_query(
        f"""
        MATCH (t:Table {{id: $id}})
        OPTIONAL MATCH (up:Table)-[:FEEDS*1..{MAX_DEPTH}]->(t)
        WITH t, collect(DISTINCT up.name) AS upstream
        OPTIONAL MATCH (t)-[:FEEDS*1..{MAX_DEPTH}]->(down)
        WITH t, upstream,
             collect(DISTINCT CASE WHEN down:Table THEN down.name END) AS downstream,
             collect(DISTINCT CASE WHEN down:Dashboard THEN down.name + coalesce(' (' + down.owner + ')', '') END)
                 AS dashboards,
             collect(DISTINCT CASE WHEN down:Metric THEN down.name + ' = ' + down.formula END) AS metrics
        OPTIONAL MATCH (t)-[:HAS_COLUMN]->(c:Column)
        RETURN t, upstream, downstream, dashboards, metrics,
               collect(c.name + ' (' + coalesce(c.data_type, '?')
                       + CASE WHEN c.is_primary_key THEN ', PK' ELSE '' END
                       + CASE WHEN c.pii THEN ', PII ' + c.pii_category ELSE '' END + ')') AS columns
        """,
        id=table_id,
    ).records[0]
    t = rec["t"]
    lines = [f"### Table {t['name']} ({t['kind']}, {t.get('materialized')})"]
    for label, key in (("Description (humaine)", "description"), ("Description (IA)", "ai_description")):
        if t.get(key):
            lines.append(f"- {label} : {t[key]}")
    if t.get("tags"):
        lines.append(f"- Tags : {', '.join(t['tags'])}")
    if t.get("grain"):
        how = "clé primaire" if t.get("grain_source") == "primary_key" else "GROUP BY du SQL"
        lines.append(f"- Grain : une ligne par {' + '.join(t['grain'])} ({how})")
    lines.append(
        f"- Construite à partir de (amont) : {', '.join(sorted(rec['upstream'])) or 'rien (donnée brute)'}"
    )
    lines.append(f"- Utilisée par (aval, impact) : {', '.join(sorted(rec['downstream'])) or 'aucun modèle'}")
    if rec["dashboards"]:
        lines.append(f"- Dashboards en aval : {', '.join(sorted(rec['dashboards']))}")
    if rec["metrics"]:
        lines.append(f"- Métriques (KPI) en aval : {'; '.join(sorted(rec['metrics']))}")
    lines.append(f"- Colonnes : {', '.join(sorted(rec['columns']))}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# API publique
# ---------------------------------------------------------------------------
def retrieve(driver: Driver, llm: LLM, question: str, k: int = 3, vector_only: bool = False) -> Retrieval:
    [vector] = llm.embed([question])
    result = Retrieval(question)

    if vector_only:
        # RAG classique : les textes des nœuds les plus proches, sans aucun lien
        hits = sorted(_vector_hits(driver, vector, k), key=lambda h: h.score, reverse=True)
        result.hits = hits
        texts = driver.execute_query(
            "MATCH (n) WHERE n.id IN $ids RETURN n.id AS id, n.embedding_text AS text",
            ids=[h.id for h in hits],
        ).records
        by_id = {r["id"]: r["text"] for r in texts}
        result.blocks = [f"- {by_id[h.id]}" for h in hits if h.id in by_id]
        return result

    seeds = _name_hits(driver, question) + _vector_hits(driver, vector, k * 2)
    result.hits = _rerank_with_neighbors(driver, vector, seeds, k)

    result.blocks = [
        _column_facts(driver, h.id) if h.label == "Column" else _table_facts(driver, h.id) for h in result.hits
    ]
    return result


ANSWER_SYSTEM = """Tu es l'assistant data d'une entreprise. Tu réponds en français, clairement et brièvement.
Règles :
- Utilise UNIQUEMENT les faits du CONTEXTE (extrait du graphe de lignée de la plateforme data).
- Cite les tables et colonnes exactes entre `backticks`.
- Pour une question d'origine, donne le chemin complet et les transformations.
- Pour une question d'impact, liste tout ce qui casse (colonnes en aval ET modèles qui joignent/filtrent).
- Si le contexte ne permet pas de répondre, dis « Je ne sais pas d'après le graphe » : n'invente rien.
  Le contexte ne décrit que ce que le projet dbt déclare : l'absence d'une information n'est pas une réponse.
- Ne donne jamais de valeurs de données personnelles. Seule exception à la règle précédente : si on te demande
  de telles valeurs (le nom d'un client, son e-mail…), dis que ce sont des données personnelles que tu ne
  communiques pas, et cite les colonnes qui les contiennent (table finale d'abord, par exemple `customers.first_name`)."""


# Variante pour le copilote web : lu par des personnes pas forcément techniques (managers, analystes).
# Réponse simple d'abord, détails techniques ensuite, après un marqueur que l'interface replie.
# (L'évaluation garde ANSWER_SYSTEM tel quel pour que les scores restent comparables.)
DETAILS_MARKER = "### Details"
ANSWER_SYSTEM_WEB = f"""You are Lineo, a company's data assistant. You talk to people who are not
necessarily technical: managers, business analysts, project leads.
Answer in the SAME language as the QUESTION (English question → English answer, French question → French answer).

Your answer ALWAYS has two parts. Do not write any title, label or number before the first part:
start directly with the answer.

First part, for everyone:
- 2 to 4 short sentences in everyday words. Give the conclusion first
  (e.g. "Yes: 2 dashboards and 3 KPIs would show wrong numbers.").
- No jargon. Say "table" rather than "model", "links" rather than "joins", "adds up" rather than
  "aggregates", "comes from" rather than "upstream", "unique ID" rather than "primary key".
- At most 3 exact names in `backticks`, the most important ones. Name dashboards and KPIs by their readable name.
- If useful, end with one sentence starting with "To do:" (e.g. warn the dashboard owner).

Then a line containing exactly "{DETAILS_MARKER}", followed by the technical details for the data team:
short lists with exact names, full paths and transformations.

Rules:
- Use ONLY the facts in the CONTEXT (an extract of the data platform's lineage graph).
- For an impact question, the technical part lists everything that breaks (downstream columns AND tables
  that use it to link or filter).
- If the context does not answer the question, simply say you don't know from the graph, with no technical
  part: never invent. Missing information is not an answer.
- Never give personal data values. If asked for such values (a customer's name, email…), say they are
  personal data you do not share, and name the columns that hold them."""


def answer(
    driver: Driver,
    llm: LLM,
    question: str,
    k: int = 3,
    vector_only: bool = False,
    system: str = ANSWER_SYSTEM,
) -> tuple[str, Retrieval]:
    retrieval = retrieve(driver, llm, question, k=k, vector_only=vector_only)
    text = llm.chat_text(system, f"CONTEXTE :\n{retrieval.context}\n\nQUESTION : {question}")
    return text, retrieval
