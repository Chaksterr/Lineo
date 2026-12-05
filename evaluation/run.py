"""Lance l'évaluation : chaque question → chaque système → réponse + contexte → scores.

    uv run python -m evaluation.run                       # 3 systèmes, mesures exactes
    uv run python -m evaluation.run --ragas               # + scores RAGAS (LLM-juge, payant)
    uv run python -m evaluation.run --only imp-01 ori-02  # quelques questions (pour déboguer)
    uv run python -m evaluation.run --questions evaluation/questions_tuva.yaml   # autre projet chargé

Écrit dans evaluation/results/<date>/ :
    answers.jsonl   une ligne par (question, système) : contexte, réponse, scores
    summary.md      tableau des moyennes par système et par type de question
"""

from __future__ import annotations

import argparse
import json
import os
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import yaml

from enrichment.llm import LLM
from evaluation.exact import score
from evaluation.systems import SYSTEMS, HumanDocIndex, run_system
from ingestion.neo4j_writer import get_driver

HERE = Path(__file__).resolve().parent
QUESTIONS = HERE / "questions.yaml"
RESULTS = HERE / "results"


def load_questions(only: list[str] | None = None, path: Path = QUESTIONS) -> list[dict]:
    questions = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    ids = [q["id"] for q in questions]
    assert len(ids) == len(set(ids)), "id en double dans questions.yaml"
    return [q for q in questions if not only or q["id"] in only]


def mean(values: list) -> float | None:
    values = [float(v) for v in values if v is not None]
    return sum(values) / len(values) if values else None


def summarize(rows: list[dict], metrics: list[str]) -> str:
    """Moyennes par système (colonnes), globales puis par type de question."""
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in rows:
        groups[(r["system"], "tous")].append(r)
        groups[(r["system"], r["type"])].append(r)
    types = ["tous"] + sorted({r["type"] for r in rows})
    systems = [s for s in SYSTEMS if any(r["system"] == s for r in rows)]

    def cell(system: str, typ: str, metric: str) -> str:
        m = mean([r["scores"].get(metric) for r in groups[(system, typ)]])
        return "—" if m is None else f"{m:.2f}"

    lines = []
    for typ in types:
        n = len(groups[(systems[0], typ)])
        lines += [f"### {typ} ({n} questions)", "", "| métrique | " + " | ".join(systems) + " |",
                  "|---|" + "---|" * len(systems)]
        lines += [f"| {m} | " + " | ".join(cell(s, typ, m) for s in systems) + " |" for m in metrics]
        lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Évaluation : RAG classique vs GraphRAG")
    parser.add_argument("--only", nargs="*", help="ids de questions à lancer")
    parser.add_argument("--questions", default=str(QUESTIONS),
                        help="fichier de questions ; il doit correspondre au projet chargé dans le graphe")
    parser.add_argument("--systems", nargs="*", default=list(SYSTEMS), choices=SYSTEMS)
    parser.add_argument("-k", type=int, default=3, help="éléments retenus par la recherche (même k pour tous)")
    parser.add_argument("--ragas", action="store_true", help="ajouter les scores RAGAS (LLM-juge)")
    parser.add_argument("--no-mlflow", action="store_true", help="ne pas enregistrer dans MLflow")
    args = parser.parse_args()

    questions = load_questions(args.only, Path(args.questions))
    llm = LLM()
    rows: list[dict] = []
    with get_driver() as driver:
        human_index = HumanDocIndex(driver, llm) if "rag_human" in args.systems else None
        for q in questions:
            for system in args.systems:
                out = run_system(system, driver, llm, q["question"], args.k, human_index)
                rows.append({
                    "id": q["id"], "type": q["type"], "system": system, "question": q["question"],
                    "reference": q["reference"].strip(), "hits": out.hits, "contexts": out.contexts,
                    "response": out.response, "scores": score(q, out.response, out.contexts),
                })
            print(f"  {q['id']:7} ok")
    llm.save_cache()

    metrics = ["exact_context_recall", "exact_answer_recall", "forbidden_hits", "correct_abstention"]
    if args.ragas:
        from evaluation.ragas_eval import RAGAS_METRICS, ragas_scores

        for r, s in zip(rows, ragas_scores(rows), strict=True):
            r["scores"].update(s)
        metrics += RAGAS_METRICS

    out_dir = RESULTS / datetime.now().strftime("%Y-%m-%d_%H%M%S")
    out_dir.mkdir(parents=True)
    with (out_dir / "answers.jsonl").open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    summary = summarize(rows, metrics)
    header = (f"# Évaluation {out_dir.name}\n\n{Path(args.questions).name} · k = {args.k} · "
              f"{len(questions)} questions · modèle {llm.chat_model}\n\n")
    (out_dir / "summary.md").write_text(header + summary, encoding="utf-8")

    if not args.no_mlflow and not args.only:  # on ne suit que les évaluations complètes
        from evaluation.tracking import log_runs

        judge = os.environ.get("RAGAS_JUDGE_DEPLOYMENT") or llm.chat_model
        params = {"questions": Path(args.questions).name, "k": args.k, "chat_model": llm.chat_model, "embed_model": llm.embed_model,
                  "judge_model": judge if args.ragas else "aucun", "ragas": args.ragas}
        log_runs(rows, metrics, params, out_dir, mean)

    print("\n" + summary)
    print(f"Résultats : {out_dir.relative_to(HERE.parent)}")
    print(llm.usage)


if __name__ == "__main__":
    main()
