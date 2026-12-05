"""Importer un projet dbt depuis l'interface web : les mêmes étapes que la ligne de commande
(`ingestion.load` puis `enrichment.run`), lancées en arrière-plan, avec un suivi lisible.

    fichiers déposés (manifest.json, catalog.json)
        → data/projects/<projet>/target/
        → graphe Neo4j (remplace le projet chargé)
        → (option) descriptions IA, PII, embeddings

Un seul import à la fois. L'état est en mémoire : il suffit pour un outil local.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ingestion.project_info import DIALECTS, detect_dialect, forget, read_metadata, remember  # noqa: F401 (DIALECTS: utilisé par l'API)
from ingestion.project_info import current as current_project  # noqa: F401 (utilisé par l'API)

ROOT = Path(__file__).resolve().parent.parent
PROJECTS_DIR = ROOT / "data/projects"
MAX_BYTES = 300 * 1024 * 1024  # un manifest de très gros projet dépasse rarement 100 Mo



class ImportRefused(ValueError):
    """Fichier invalide : le message est montré tel quel dans l'interface."""


@dataclass
class Job:
    state: str = "idle"  # idle | running | done | error
    project: str | None = None
    dialect: str | None = None
    step: str = ""
    log: list[str] = field(default_factory=list)
    counts: dict = field(default_factory=dict)
    error: str | None = None
    started: float = 0.0
    finished: float = 0.0

    def say(self, msg: str) -> None:
        self.step = msg
        self.log.append(msg)


job = Job()
_lock = threading.Lock()


def status() -> dict:
    out = asdict(job)
    out["elapsed"] = round((job.finished or time.time()) - job.started, 1) if job.started else 0
    return out


def check_files(manifest_bytes: bytes, catalog_bytes: bytes | None) -> tuple[dict, str]:
    """Vérifie que ce sont bien des fichiers dbt ; renvoie les métadonnées et un nom de projet sûr."""
    if len(manifest_bytes) > MAX_BYTES or (catalog_bytes and len(catalog_bytes) > MAX_BYTES):
        raise ImportRefused("File too large (300 MB maximum).")
    try:
        manifest = json.loads(manifest_bytes)
    except ValueError as e:
        raise ImportRefused("manifest.json is not valid JSON.") from e
    if not isinstance(manifest, dict) or "nodes" not in manifest or "metadata" not in manifest:
        raise ImportRefused("This is not a dbt manifest.json (no \"nodes\" and \"metadata\" keys).")
    if catalog_bytes:
        try:
            catalog = json.loads(catalog_bytes)
        except ValueError as e:
            raise ImportRefused("catalog.json is not valid JSON.") from e
        if not isinstance(catalog, dict) or "nodes" not in catalog:
            raise ImportRefused("This is not a dbt catalog.json (no \"nodes\" key).")
    meta = manifest["metadata"]
    name = re.sub(r"[^a-zA-Z0-9_-]", "_", str(meta.get("project_name") or "projet"))[:60] or "projet"
    return meta, name


def start(manifest_bytes: bytes, catalog_bytes: bytes | None, dialect: str, enrich: bool) -> dict:
    """Nouveau projet déposé dans l'interface : on garde ses fichiers, puis on le charge."""
    meta, name = check_files(manifest_bytes, catalog_bytes)
    if not _lock.acquire(blocking=False):
        raise ImportRefused("An import is already running: wait for it to finish.")
    try:
        target = PROJECTS_DIR / name / "target"
        target.mkdir(parents=True, exist_ok=True)
        (target / "manifest.json").write_bytes(manifest_bytes)
        catalog_path = target / "catalog.json"
        if catalog_bytes:
            catalog_path.write_bytes(catalog_bytes)
        elif catalog_path.exists():
            catalog_path.unlink()  # ne pas mélanger avec le catalog d'un import précédent
        _launch(name, target, meta, dialect, enrich)
    except BaseException:
        _lock.release()
        raise
    return status()


def saved_projects() -> list[dict]:
    """Projets déjà importés (leurs fichiers sont gardés dans data/projects/) : l'utilisateur choisit."""
    out = []
    for manifest in sorted(PROJECTS_DIR.glob("*/target/manifest.json")):
        target = manifest.parent
        try:
            meta = read_metadata(target)
        except (OSError, ValueError):
            continue
        out.append({
            "name": target.parent.name,
            "adapter": meta.get("adapter_type"),
            "has_catalog": (target / "catalog.json").exists(),
            "saved_at": time.strftime("%Y-%m-%d %H:%M", time.localtime(manifest.stat().st_mtime)),
        })
    return out


def load_saved(name: str, enrich: bool) -> dict:
    """Recharge un projet déjà importé (l'IA vient du cache : rapide et gratuit si rien n'a changé)."""
    if name not in {p["name"] for p in saved_projects()}:
        raise ImportRefused(f"Unknown project: {name}")
    if not _lock.acquire(blocking=False):
        raise ImportRefused("An import is already running: wait for it to finish.")
    try:
        target = PROJECTS_DIR / name / "target"
        _launch(name, target, read_metadata(target), "auto", enrich)
    except BaseException:
        _lock.release()
        raise
    return status()


def unload() -> None:
    """Vide le graphe : plus aucun projet chargé. Les fichiers importés restent, on peut le recharger."""
    from mcp_server import tools

    if not _lock.acquire(blocking=False):
        raise ImportRefused("An import is running: wait for it to finish.")
    try:
        tools.driver().execute_query("MATCH (n) DETACH DELETE n")
        forget()
    finally:
        _lock.release()


def _launch(name: str, target: Path, meta: dict, dialect: str, enrich: bool) -> None:
    if dialect == "auto":
        dialect = detect_dialect(meta)
    global job
    job = Job(state="running", project=name, dialect=dialect, started=time.time())
    threading.Thread(target=_run, args=(target, dialect, enrich, meta), daemon=True).start()


def _run(target: Path, dialect: str, enrich: bool, meta: dict) -> None:
    # imports ici : le module reste léger à charger, et les tests de l'API n'en dépendent pas
    from ingestion.column_lineage import column_lineage
    from ingestion.manifest import load_project
    from ingestion.neo4j_writer import write_project
    from mcp_server import tools

    try:
        job.say("Reading the dbt manifest")
        project = load_project(target)
        job.say(f"{len(project.tables)} tables, {len(project.columns)} columns, {len(project.tests)} tests, "
                f"{len(project.metrics)} metrics, {len(project.dashboards)} dashboards")

        lineage = None
        if (target / "catalog.json").exists():
            job.say(f"Column-level lineage ({dialect} SQL)")
            lineage = column_lineage(target, dialect=dialect)
            types = Counter(f.type for f in lineage.flows)
            job.say(f"{len(lineage.flows)} column links {dict(types)}, {len(lineage.errors)} model(s) not parsed")
        else:
            job.say("No catalog.json: table-level lineage only")

        job.say("Writing the graph (replaces the previous project)")
        forget()  # si l'écriture échoue, l'interface ne doit pas annoncer l'ancien projet
        job.counts = write_project(tools.driver(), project, lineage, reset=True)
        remember(job.project, meta, dialect, target)

        if enrich:
            from enrichment.describe import describe_all
            from enrichment.embed import embed_all

            llm = tools.llm()
            job.say(f"AI: descriptions, tags and PII ({llm.chat_model}), one table at a time")
            d = describe_all(tools.driver(), llm, verbose=False)
            job.say(f"Descriptions: {d}")
            job.say(f"AI: vectors for search by meaning ({llm.embed_model})")
            e = embed_all(tools.driver(), llm)
            job.say(f"Vectors: {e}")
            llm.save_cache()
        else:
            job.say("Without AI: no descriptions or PII detection, and search by meaning will find nothing")

        job.state = "done"
        job.say("Done")
    except Exception as e:  # noqa: BLE001 : toute erreur est montrée dans l'interface
        job.state = "error"
        job.error = f"{type(e).__name__}: {e}"
        job.log.append("Error: " + job.error)
    finally:
        job.finished = time.time()
        _lock.release()
