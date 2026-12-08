#!/usr/bin/env python3
"""Junta as partes do gdal2tiles (uma pasta por carta) num mbtiles REA (spec 012).

Mesmo algoritmo do `/opt/rea-build/merge_g2t.py` que gerou a carta de 26/11/2026 (comprovado em 08/12: o merge
das partes reproduz o publicado tile a tile), com as pastas por argumento em vez de fixas, para a rotina
trocar a parte de UMA carta sem mexer em `tmp/g2t_parts`:
- tile de uma carta so: bytes do gdal2tiles, sem recodificar;
- tile de varias: alpha_composite na ordem do nome da carta, WebP q90;
- y do gdal2tiles (TMS) gravado direto em tile_row.

Uso (container python:3.12-slim com pillow):
  python3 rea_merge.py <saida.mbtiles> <pasta_carta> [<pasta_carta> ...]
"""
import io
import os
import re
import sqlite3
import sys
from collections import defaultdict

from PIL import Image

TILE = re.compile(r"^(\d+)\.webp$")


def index_parts(part_dirs):
    index = defaultdict(list)
    for cdir in sorted(part_dirs, key=lambda p: os.path.basename(os.path.normpath(p))):
        for zdir in os.listdir(cdir):
            zp = os.path.join(cdir, zdir)
            if not (zdir.isdigit() and os.path.isdir(zp)):
                continue
            for xdir in os.listdir(zp):
                xp = os.path.join(zp, xdir)
                if not (xdir.isdigit() and os.path.isdir(xp)):
                    continue
                for yf in os.listdir(xp):
                    m = TILE.match(yf)
                    if m:
                        index[(int(zdir), int(xdir), int(m.group(1)))].append(os.path.join(xp, yf))
    return index


def encode(im):
    b = io.BytesIO()
    im.save(b, format="WEBP", quality=90)
    return b.getvalue()


def merge(out, part_dirs):
    index = index_parts(part_dirs)
    tmp = out + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    con = sqlite3.connect(tmp, isolation_level=None)
    con.executescript("""
CREATE TABLE metadata (name text, value text);
CREATE UNIQUE INDEX name ON metadata (name);
CREATE TABLE tiles (zoom_level integer, tile_column integer, tile_row integer, tile_data blob);
CREATE UNIQUE INDEX tile_index ON tiles (zoom_level, tile_column, tile_row);
""")
    con.execute("BEGIN")
    minz, maxz = 99, 0
    for (z, x, y), files in index.items():
        if len(files) == 1:
            with open(files[0], "rb") as f:
                data = f.read()
        else:
            base = None
            for fp in files:  # ja na ordem do nome da carta (index_parts)
                im = Image.open(fp).convert("RGBA")
                base = im if base is None else Image.alpha_composite(base, im)
            data = encode(base)
        con.execute("INSERT INTO tiles VALUES(?,?,?,?)", (z, x, y, data))
        minz, maxz = min(minz, z), max(maxz, z)
    con.execute("COMMIT")
    con.executemany("INSERT INTO metadata VALUES(?,?)", [
        ("name", "rea"), ("type", "overlay"), ("version", "5.0-g2t"), ("format", "webp"),
        ("bounds", "-74.0,-34.0,-32.0,6.0"), ("minzoom", str(minz)), ("maxzoom", str(maxz)),
    ])
    con.execute("VACUUM")
    con.execute("ANALYZE")
    con.close()
    os.replace(tmp, out)
    return len(index)


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    print(merge(sys.argv[1], sys.argv[2:]))
