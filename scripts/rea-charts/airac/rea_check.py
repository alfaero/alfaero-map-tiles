#!/usr/bin/env python3
"""Conferencia do mbtiles REA novo contra o publicado, quando UMA carta muda (spec 012, plano passo 7).

Area da carta = tiles da parte antiga uniao tiles da parte nova (z/x/y do gdal2tiles). Regras:
- todo tile do publicado FORA da area existe no novo com os mesmos bytes (as outras cartas nao mudam);
- nenhum tile novo aparece fora da area;
- a parte nova tem tiles, todos 512 px WebP;
- com parte antiga: contagem da nova entre 60% e 170% da antiga e centro a menos de 30 km.
Lista de problemas vazia = pode publicar.

Uso (container python:3.12-slim com pillow):
  python3 rea_check.py <novo.mbtiles> <publicado.mbtiles> <parte_nova>:<parte_antiga> [...]
Imprime JSON {"ok", "problems", "zooms", "chart_tiles", ...}.
"""
import io
import json
import math
import os
import re
import sqlite3
import sys

from PIL import Image

TILE = re.compile(r"^(\d+)\.webp$")
COUNT_RANGE = (0.60, 1.70)
MAX_SHIFT_KM = 30.0


def part_tiles(part):
    out = {}
    if not part or not os.path.isdir(part):
        return out
    for zdir in os.listdir(part):
        zp = os.path.join(part, zdir)
        if not (zdir.isdigit() and os.path.isdir(zp)):
            continue
        for xdir in os.listdir(zp):
            xp = os.path.join(zp, xdir)
            if not (xdir.isdigit() and os.path.isdir(xp)):
                continue
            for yf in os.listdir(xp):
                m = TILE.match(yf)
                if m:
                    out[(int(zdir), int(xdir), int(m.group(1)))] = os.path.join(xp, yf)
    return out


def tiles(path):
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return {(z, x, y): d for z, x, y, d in con.execute("SELECT * FROM tiles")}
    finally:
        con.close()


def center_km(keys):
    """Centro (lat, lon) dos tiles do maior zoom da parte, em graus."""
    if not keys:
        return None
    zmax = max(k[0] for k in keys)
    top = [k for k in keys if k[0] == zmax]
    n = 2 ** zmax
    lons, lats = [], []
    for _, x, y_tms in top:
        y = n - 1 - y_tms
        lons.append((x + 0.5) / n * 360 - 180)
        lats.append(math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y + 0.5) / n)))))
    return sum(lats) / len(lats), sum(lons) / len(lons)


def km(a, b):
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dp, dl = p2 - p1, math.radians(b[1] - a[1])
    return 2 * 6371 * math.asin(math.sqrt(math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2))


def check(new_tiles, old_tiles, new_part, old_part, decode=True):
    problems = []
    area = set(new_part) | set(old_part)
    changed = [k for k, d in old_tiles.items() if k not in area and new_tiles.get(k) != d]
    if changed:
        problems.append(f"{len(changed)} tile(s) de outras cartas mudaram ou sumiram, ex. {changed[:3]}")
    extra = [k for k in new_tiles if k not in area and k not in old_tiles]
    if extra:
        problems.append(f"{len(extra)} tile(s) novos fora da area da carta, ex. {extra[:3]}")
    if not new_part:
        problems.append("parte nova sem tiles")
    if decode:
        bad = 0
        for path in new_part.values():
            try:
                im = Image.open(path)
                im.load()
                bad += im.size != (512, 512) or im.format != "WEBP"
            except Exception:
                bad += 1
        if bad:
            problems.append(f"{bad} tile(s) da parte nova fora de 512 px WebP")
    if old_part and new_part:
        ratio = len(new_part) / len(old_part)
        if not COUNT_RANGE[0] <= ratio <= COUNT_RANGE[1]:
            problems.append(f"parte nova com {len(new_part)} tiles, antiga com {len(old_part)} ({ratio:.2f}x)")
        shift = km(center_km(list(new_part)), center_km(list(old_part)))
        if shift > MAX_SHIFT_KM:
            problems.append(f"centro da carta deslocado {shift:.0f} km")
    return problems


def main(new_path, old_path, *pairs):
    """pairs = "parte_nova:parte_antiga" por carta trocada (a antiga pode nao existir: carta nova)."""
    new_tiles, old_tiles = tiles(new_path), tiles(old_path)
    new_part, old_part = {}, {}
    for pair in pairs:
        new_dir, _, old_dir = pair.partition(":")
        new_part.update(part_tiles(new_dir))
        old_part.update(part_tiles(old_dir))
    problems = check(new_tiles, old_tiles, new_part, old_part)
    zooms = {}
    for z, _, _ in new_tiles:
        zooms[z] = zooms.get(z, 0) + 1
    print(json.dumps({"ok": not problems, "problems": problems, "zooms": zooms, "total": len(new_tiles),
                      "published_total": len(old_tiles), "chart_tiles": len(new_part),
                      "old_chart_tiles": len(old_part)}))


if __name__ == "__main__":
    if len(sys.argv) < 4:
        raise SystemExit(__doc__)
    main(*sys.argv[1:])
