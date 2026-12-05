"""Suivi des évaluations dans MLflow : une exécution par système, pour comparer dans le temps.

    uv run mlflow ui --backend-store-uri sqlite:///data/mlflow.db     # puis http://localhost:5000

Chaque exécution enregistre : paramètres (k, modèles, version du code), moyennes globales et par type
de question, et les fichiers answers.jsonl + summary.md.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TRACKING_URI = f"sqlite:///{ROOT / 'data' / 'mlflow.db'}"
EXPERIMENT = "lineo-evaluation"


def _git_commit() -> str:
    try:
        sha = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, text=True).strip()
        dirty = subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT, text=True).strip()
        return sha + ("-dirty" if dirty else "")
    except (OSError, subprocess.CalledProcessError):
        return "inconnu"


def log_runs(rows: list[dict], metrics: list[str], params: dict, out_dir: Path, mean) -> None:
    os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")
    import mlflow

    mlflow.set_tracking_uri(TRACKING_URI)
    mlflow.set_experiment(EXPERIMENT)
    commit = _git_commit()

    for system in sorted({r["system"] for r in rows}):
        mine = [r for r in rows if r["system"] == system]
        with mlflow.start_run(run_name=f"{out_dir.name}-{system}"):
            mlflow.log_params({**params, "system": system, "git_commit": commit, "n_questions": len(mine)})
            for metric in metrics:
                value = mean([r["scores"].get(metric) for r in mine])
                if value is not None:
                    mlflow.log_metric(metric, value)
                for typ in sorted({r["type"] for r in mine}):
                    v = mean([r["scores"].get(metric) for r in mine if r["type"] == typ])
                    if v is not None:
                        mlflow.log_metric(f"{typ}.{metric}", v)
            mlflow.log_artifact(str(out_dir / "answers.jsonl"))
            mlflow.log_artifact(str(out_dir / "summary.md"))
