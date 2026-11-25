#!/usr/bin/env python3
"""Conferencia da carta REA gerada contra a publicada (spec 009, AC3).

Lista de problemas vazia = pode publicar. Grava `conferido.json` com o sha256 do arquivo conferido;
o publicador so publica esse arquivo, com esse sha256.

Uso: python -I check_rea.py <novo.mbtiles> <publicado.mbtiles> <resumo_por_carta.txt> <pasta_estado>
     resumo_por_carta.txt = linhas "<CARTA>  <N> tiles" do build_g2t_perchart.sh
"""
import hashlib
import io
import json
import os
import random
import re
import sqlite3
import sys

CHARTS = 25                 # cartas que o build tem que trazer, todas com tile
TOTAL_MIN = 0.95            # novo >= 95% do publicado (o publicado perdeu 4 cartas: tende a crescer)
ZOOM_MIN = 0.85             # cada zoom com mais de 100 tiles
SIZE_RANGE = (0.70, 1.80)
SAMPLE = 300


def summarize(path):
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        meta = dict(con.execute("SELECT name, value FROM metadata"))
        zooms = {int(z): n for z, n in con.execute("SELECT zoom_level, COUNT(*) FROM tiles GROUP BY zoom_level")}
        ids = [r[0] for r in con.execute("SELECT rowid FROM tiles")]
        random.seed(9)
        bad = 0
        from PIL import Image
        for rid in random.sample(ids, min(SAMPLE, len(ids))):
            data = con.execute("SELECT tile_data FROM tiles WHERE rowid=?", (rid,)).fetchone()[0]
            try:
                im = Image.open(io.BytesIO(data))
                im.load()
                if im.size != (512, 512) or im.format != "WEBP":
                    bad += 1
            except Exception:
                bad += 1
        return {"meta": meta, "zooms": zooms, "size": os.path.getsize(path), "bad": bad}
    finally:
        con.close()


def parts(summary_text):
    """{carta: tiles} das linhas de resumo do build por carta."""
    out = {}
    for line in summary_text.splitlines():
        m = re.match(r"^(\S+)\s+(\d+) tiles$", line.strip())
        if m:
            out[m.group(1)] = int(m.group(2))
    return out


def problems(new, prev, per_chart):
    out = []
    empty = sorted(c for c, n in per_chart.items() if n == 0)
    if len(per_chart) != CHARTS:
        out.append(f"{len(per_chart)} cartas no build, esperado {CHARTS}")
    if empty:
        out.append(f"cartas sem tile: {', '.join(empty)}")
    if new["meta"].get("format") != "webp":
        out.append(f"format {new['meta'].get('format')}")
    if new["bad"]:
        out.append(f"{new['bad']} de {SAMPLE} tiles da amostra fora de 512 px WebP")
    nt, pt = sum(new["zooms"].values()), sum(prev["zooms"].values())
    if nt < pt * TOTAL_MIN:
        out.append(f"total {nt} < {TOTAL_MIN:.0%} do publicado ({pt})")
    for z, n in prev["zooms"].items():
        if n > 100 and new["zooms"].get(z, 0) < n * ZOOM_MIN:
            out.append(f"z{z}: {new['zooms'].get(z, 0)} < {ZOOM_MIN:.0%} de {n}")
    lo, hi = SIZE_RANGE
    if not (prev["size"] * lo <= new["size"] <= prev["size"] * hi):
        out.append(f"tamanho {new['size']} fora de {lo}x..{hi}x de {prev['size']}")
    return out


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(8 << 20), b""):
            h.update(b)
    return h.hexdigest()


def main():
    new_path, prev_path, summary_path, state_dir = sys.argv[1:5]
    new, prev = summarize(new_path), summarize(prev_path)
    per_chart = parts(open(summary_path, encoding="utf-8").read())
    found = problems(new, prev, per_chart)
    report = {
        "file": os.path.abspath(new_path),
        "sha256": sha256(new_path),
        "ok": not found,
        "problems": found,
        "new": {"zooms": new["zooms"], "size": new["size"]},
        "published": {"zooms": prev["zooms"], "size": prev["size"]},
        "per_chart": per_chart,
    }
    os.makedirs(state_dir, exist_ok=True)
    with open(os.path.join(state_dir, "conferido.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    print(json.dumps({k: report[k] for k in ("ok", "problems", "new", "published")}, ensure_ascii=False, indent=1))
    sys.exit(0 if not found else 1)


if __name__ == "__main__":
    main()
