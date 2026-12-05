"""Captures d'écran du copilote web pour le README (assets/screenshots/*.png).

Le serveur doit tourner (uv run uvicorn api.app:app) avec le bon projet chargé.
Playwright n'est pas une dépendance du projet : on le prend juste le temps de la commande.

    uv run --with playwright python assets/src/screenshots.py demo      # projet de démo chargé
    uv run --with playwright python assets/src/screenshots.py tuva      # Tuva chargé

Navigateur : celui de Playwright (`playwright install chromium`), ou n'importe quel Chrome via
CHROME_PATH=/chemin/vers/chrome.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

URL = "http://localhost:8000/"
OUT = Path(__file__).resolve().parent.parent / "screenshots"
VIEWPORT = {"width": 1440, "height": 900}

SHOTS = {
    "demo": [
        # (fichier, thème, question ou None, ouvrir le diagramme, déplier les détails)
        ("home", "light", None, False, False),
        ("impact", "light", "What breaks if I drop stg_payments.order_id?", True, True),
        ("origin", "dark", "How is customer_lifetime_value computed?", True, False),
        ("pii", "light", "Which columns contain personal data?", True, False),
    ],
    "tuva": [
        ("tuva-impact", "light", "What breaks if I drop core__member_month?", True, False),
    ],
}


def ask(page: Page, question: str) -> None:
    page.fill("#ask-input", question)
    page.press("#ask-input", "Enter")
    # la réponse est là quand le message n'affiche plus « Searching the graph… »
    page.wait_for_function(
        "() => { const b = [...document.querySelectorAll('.msg.bot .body')].pop();"
        " return b && !b.querySelector('.loading'); }",
        timeout=120_000,
    )


def shoot(page: Page, name: str, theme: str, question: str | None, diagram: bool, details: bool) -> None:
    page.goto(URL)
    page.evaluate(f"localStorage.setItem('lineo-theme', '{theme}')")
    page.reload()
    page.wait_for_selector("#stats span", timeout=20_000)
    if question:
        ask(page, question)
        if diagram:
            page.click(".art-card")
            page.wait_for_selector("#diagram .node")
        if details:
            page.evaluate("document.querySelectorAll('.tech').forEach(d => d.open = true)")
    page.wait_for_timeout(400)  # fin des transitions
    path = OUT / f"{name}.png"
    page.screenshot(path=path)
    print(f"  {path.relative_to(OUT.parent.parent)}")


def main() -> None:
    which = sys.argv[1] if len(sys.argv) > 1 else "demo"
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("CHROME_PATH") or None)
        page = browser.new_page(viewport=VIEWPORT, device_scale_factor=2)
        for shot in SHOTS[which]:
            shoot(page, *shot)
        browser.close()


if __name__ == "__main__":
    main()
