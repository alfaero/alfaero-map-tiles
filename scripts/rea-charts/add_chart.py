#!/usr/bin/env python3
"""Sobrepoe os tiles de UMA carta (saida do gdal2tiles) a uma copia do mbtiles REA publicado (spec 012).

As outras cartas ficam byte a byte como estavam: tile que so existe na carta nova entra com os bytes do
gdal2tiles; tile que ja existe vira alpha_composite (publicado embaixo, carta nova por cima) e e
recodificado em WebP q90, como no merge_g2t.py. O y do gdal2tiles (TMS) e gravado direto em tile_row,
igual ao merge_g2t.py.

Uso: python3 add_chart.py <publicado.mbtiles> <pasta_gdal2tiles> <saida.mbtiles>
Imprime um JSON com tiles novos, compostos e o resumo por zoom.
"""
import io
import json
import os
import re
import shutil
import sqlite3
import sys

from PIL import Image


def chart_tiles(parts):
    out = {}
    for zdir in os.listdir(parts):
        zp = os.path.join(parts, zdir)
        if not (zdir.isdigit() and os.path.isdir(zp)):
            continue
        for xdir in os.listdir(zp):
            xp = os.path.join(zp, xdir)
            if not (xdir.isdigit() and os.path.isdir(xp)):
                continue
            for yf in os.listdir(xp):
                m = re.match(r"^(\d+)\.webp$", yf)
                if m:
                    out[(int(zdir), int(xdir), int(m.group(1)))] = os.path.join(xp, yf)
    return out


def encode(im):
    b = io.BytesIO()
    im.save(b, format="WEBP", quality=90)
    return b.getvalue()


def main(base, parts, out):
    if os.path.abspath(base) == os.path.abspath(out):
        raise SystemExit("saida tem de ser outro arquivo: o publicado nao e alterado")
    tiles = chart_tiles(parts)
    if not tiles:
        raise SystemExit(f"nenhum tile em {parts}")
    shutil.copyfile(base, out + ".tmp")
    con = sqlite3.connect(out + ".tmp", isolation_level=None)
    con.execute("BEGIN")
    added = composed = 0
    for (z, x, y), path in sorted(tiles.items()):
        row = con.execute("SELECT tile_data FROM tiles WHERE zoom_level=? AND tile_column=? AND tile_row=?",
                          (z, x, y)).fetchone()
        if row is None:
            with open(path, "rb") as f:
                data = f.read()
            con.execute("INSERT INTO tiles VALUES(?,?,?,?)", (z, x, y, data))
            added += 1
        else:
            under = Image.open(io.BytesIO(row[0])).convert("RGBA")
            over = Image.open(path).convert("RGBA")
            if under.size != over.size:
                raise SystemExit(f"tamanho diferente em {z}/{x}/{y}: {under.size} x {over.size}")
            con.execute("UPDATE tiles SET tile_data=? WHERE zoom_level=? AND tile_column=? AND tile_row=?",
                        (encode(Image.alpha_composite(under, over)), z, x, y))
            composed += 1
    minz, maxz = con.execute("SELECT MIN(zoom_level), MAX(zoom_level) FROM tiles").fetchone()
    con.execute("INSERT OR REPLACE INTO metadata VALUES('minzoom', ?)", (str(minz),))
    con.execute("INSERT OR REPLACE INTO metadata VALUES('maxzoom', ?)", (str(maxz),))
    con.execute("COMMIT")
    con.execute("VACUUM")
    zooms = {z: n for z, n in con.execute("SELECT zoom_level, COUNT(*) FROM tiles GROUP BY zoom_level")}
    con.close()
    os.replace(out + ".tmp", out)
    print(json.dumps({"chart_tiles": len(tiles), "added": added, "composed": composed, "zooms": zooms}))


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    main(*sys.argv[1:])
