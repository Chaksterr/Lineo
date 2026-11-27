"""Convertit le texte d'un SVG en tracés (paths) avec une police donnée.

Pourquoi : une image SVG affichée dans un README (balise <img>) ne peut pas charger de police
externe. Le texte s'afficherait avec la police de chaque ordinateur (rendu différent partout).
En tracés, le rendu est identique sur GitHub, VS Code et tous les navigateurs.

Usage (polices Kalam, licence SIL OFL 1.1 : https://fonts.google.com/specimen/Kalam) :
    uv run --no-project --with fonttools python assets/src/outline_text.py \
        assets/src/scenario.src.svg assets/scenario.svg \
        --regular chemin/Kalam-Regular.ttf --bold chemin/Kalam-Bold.ttf

Classes de texte reconnues dans le SVG source : cap, capb (légendes), mono, monob (écran).
"""

from __future__ import annotations

import argparse
import re
import xml.etree.ElementTree as ET

from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.ttLib import TTFont

SVG = "http://www.w3.org/2000/svg"
ET.register_namespace("", SVG)

# classe CSS -> (graisse, taille en px, couleur par défaut)
STYLES = {
    "cap": ("regular", 15.5, "#1F2937"),
    "capb": ("bold", 15.5, "#4F46E5"),
    "mono": ("regular", 13.5, "#1F2937"),
    "monob": ("bold", 13.5, "#1F2937"),
}


def _fill(el: ET.Element, default: str) -> str:
    m = re.search(r"fill\s*:\s*([^;]+)", el.get("style", ""))
    return m.group(1).strip() if m else default


def _run_to_path(text: str, x: float, y: float, font: TTFont, size: float) -> tuple[str, float]:
    """Dessine `text` à partir de (x, y) (ligne de base). Renvoie (path d, x après le texte)."""
    glyphs = font.getGlyphSet()
    cmap = font.getBestCmap()
    scale = size / font["head"].unitsPerEm
    pen = SVGPathPen(glyphs)
    for ch in text:
        name = cmap.get(ord(ch))
        if name is None:
            raise ValueError(f"caractère absent de la police : {ch!r}")
        # l'axe y d'une police monte, celui du SVG descend : on retourne verticalement
        glyphs[name].draw(TransformPen(pen, (scale, 0, 0, -scale, x, y)))
        x += glyphs[name].width * scale
    # 1 décimale suffit à l'écran et divise la taille du fichier par ~2
    return re.sub(r"(\d+\.\d)\d+", r"\1", pen.getCommands()), x


def outline(src: str, dst: str, regular: str, bold: str) -> int:
    fonts = {"regular": TTFont(regular), "bold": TTFont(bold)}
    tree = ET.parse(src)
    parents = {c: p for p in tree.iter() for c in p}
    count = 0
    for text in list(tree.iter(f"{{{SVG}}}text")):
        weight, size, color = STYLES[text.get("class", "cap")]
        x, y = float(text.get("x")), float(text.get("y"))
        group = ET.Element(f"{{{SVG}}}g")
        # morceaux : texte direct, puis chaque <tspan> (qui peut changer de style), puis sa suite
        runs = [(text.text or "", weight, size, _fill(text, color))]
        for span in text:
            w, s, c = STYLES.get(span.get("class", ""), (weight, size, color))
            runs.append((span.text or "", w, s, _fill(span, c)))
            x_shift = float(span.get("dx", 0))
            runs[-1] = runs[-1] + (x_shift,)
            runs.append((span.tail or "", weight, size, _fill(text, color)))
        for run in runs:
            t, w, s, c = run[:4]
            x += run[4] if len(run) > 4 else 0
            if not t:
                continue
            d, x = _run_to_path(t, x, y, fonts[w], s)
            ET.SubElement(group, f"{{{SVG}}}path", {"d": d, "fill": c})
        parent = parents[text]
        parent.insert(list(parent).index(text), group)
        parent.remove(text)
        count += 1
    tree.write(dst, encoding="unicode", xml_declaration=False)
    return count


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--regular", required=True)
    ap.add_argument("--bold", required=True)
    a = ap.parse_args()
    print(f"{outline(a.src, a.dst, a.regular, a.bold)} textes convertis en tracés → {a.dst}")
