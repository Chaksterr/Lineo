"""Projet chargé et commande d'import : pas de projet par défaut (ni Neo4j ni LLM)."""

import subprocess
import sys

from ingestion.project_info import detect_dialect


def test_dialecte_detecte_depuis_le_manifest():
    assert detect_dialect({"adapter_type": "snowflake"}) == "snowflake"
    assert detect_dialect({"adapter_type": "sqlserver"}) == "tsql"
    assert detect_dialect({}) == "duckdb"


def test_import_en_ligne_de_commande_exige_un_projet():
    r = subprocess.run([sys.executable, "-m", "ingestion.load"], capture_output=True, text=True)
    assert r.returncode != 0 and "--target" in r.stderr
    r = subprocess.run([sys.executable, "-m", "ingestion.load", "--target", "/nulle/part"], capture_output=True, text=True)
    assert r.returncode != 0 and "dbt docs generate" in r.stderr


# --- choisir un projet : rien n'est chargé par défaut ------------------------------------
def test_liste_des_projets_importes(tmp_path, monkeypatch):
    from api import importer

    target = tmp_path / "shop" / "target"
    target.mkdir(parents=True)
    (target / "manifest.json").write_text('{"nodes": {}, "metadata": {"adapter_type": "snowflake"}}')
    monkeypatch.setattr(importer, "PROJECTS_DIR", tmp_path)
    [p] = importer.saved_projects()
    assert p["name"] == "shop" and p["adapter"] == "snowflake" and p["has_catalog"] is False


def test_charger_un_projet_inconnu_est_refuse(tmp_path, monkeypatch):
    import pytest

    from api import importer

    monkeypatch.setattr(importer, "PROJECTS_DIR", tmp_path)
    with pytest.raises(importer.ImportRefused, match="Unknown project"):
        importer.load_saved("../../etc", enrich=False)


def test_aucun_projet_choisi(tmp_path, monkeypatch):
    from ingestion import project_info

    monkeypatch.setattr(project_info, "CURRENT", tmp_path / "current_project.json")
    assert project_info.current() is None
    project_info.remember("shop", {"adapter_type": "duckdb"}, "duckdb", tmp_path)
    assert project_info.current()["name"] == "shop"
    project_info.forget()
    assert project_info.current() is None
