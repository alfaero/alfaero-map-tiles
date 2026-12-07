"""Monta os tiles de prédios (spec 011) a partir do Overture, para uma caixa.

Amostra (máquina local, DuckDB lendo o bucket público do Overture):
  python -m buildings.build --bbox=-23.575,-46.668,-23.545,-46.628 --stamp 20261207 \
    --tiles-dir amostra/sp --mbtiles amostra/sp.mbtiles

Cada prédio fica no tile z14 do centro da sua caixa. Altura: `height`; sem ela,
`num_floors * 3,2 + 2`; sem nenhum, 8 m (as duas com a marca de estimada).
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import sqlite3
import sys
import time

from . import abd

ZOOM = 14
RELEASE = "2026-11-18.0"
FLOOR_M = 3.2
ROOF_M = 2.0
DEFAULT_M = 8.0
ATTRIBUTION = "Overture Maps Foundation (ODbL, CDLA-Permissive-2.0); (c) OpenStreetMap contributors"


def height_of(height, floors) -> tuple[float, bool]:
    """(altura em metros, estimada?)"""
    if height is not None and height > 0:
        return float(height), False
    if floors is not None and floors > 0:
        return floors * FLOOR_M + ROOF_M, True
    return DEFAULT_M, True


def exterior_rings(geojson: dict) -> list[list]:
    t = geojson.get("type")
    if t == "Polygon":
        return [geojson["coordinates"][0]] if geojson.get("coordinates") else []
    if t == "MultiPolygon":
        return [p[0] for p in geojson.get("coordinates") or [] if p]
    return []


def rows_from_overture(bbox: tuple[float, float, float, float], release: str = RELEASE):
    """(geojson, height, num_floors, min_height) de cada prédio cuja caixa cai inteira na caixa pedida."""
    import duckdb

    s, w, n, e = bbox
    con = duckdb.connect()
    con.execute("INSTALL httpfs; LOAD httpfs; INSTALL spatial; LOAD spatial; SET s3_region='us-west-2';")
    src = f"s3://overturemaps-us-west-2/release/{release}/theme=buildings/type=building/*"
    q = f"""
      SELECT ST_AsGeoJSON(geometry), height, num_floors, min_height
      FROM read_parquet('{src}', hive_partitioning=1)
      WHERE bbox.xmin >= {w} AND bbox.xmax <= {e} AND bbox.ymin >= {s} AND bbox.ymax <= {n}
    """
    cur = con.execute(q)
    while True:
        batch = cur.fetchmany(50_000)
        if not batch:
            break
        for geo, h, fl, mh in batch:
            yield json.loads(geo), h, fl, mh


def build_tiles(rows, stamp: int) -> tuple[dict, dict]:
    tiles: dict[tuple[int, int], abd.Tile] = {}
    stats = {"rows": 0, "parts": 0, "kept": 0, "degenerate": 0, "measured": 0, "floors": 0, "default": 0}
    for geo, h, fl, mh in rows:
        stats["rows"] += 1
        height_m, estimated = height_of(h, fl)
        if not estimated:
            stats["measured"] += 1
        elif fl:
            stats["floors"] += 1
        else:
            stats["default"] += 1
        base_m = float(mh) if mh and mh > 0 else 0.0
        for ring in exterior_rings(geo):
            stats["parts"] += 1
            lons = [p[0] for p in ring]
            lats = [p[1] for p in ring]
            cx, cy = (min(lons) + max(lons)) / 2, (min(lats) + max(lats)) / 2
            x, y = abd.tile_of(cx, cy, ZOOM)
            q = abd.quantize_ring(ring, ZOOM, x, y)
            if not q:
                stats["degenerate"] += 1
                continue
            t = tiles.get((x, y))
            if t is None:
                t = tiles[(x, y)] = abd.Tile(ZOOM, x, y, stamp)
            t.buildings.append(abd.Building(abd.to_dm(height_m), abd.to_dm(base_m), estimated, q))
            stats["kept"] += 1
    return tiles, stats


def write_tiles_dir(tiles: dict, root: str) -> int:
    total = 0
    for t in tiles.values():
        d = os.path.join(root, str(t.z), str(t.x))
        os.makedirs(d, exist_ok=True)
        data = gzip.compress(abd.encode(t), 9)
        total += len(data)
        with open(os.path.join(d, f"{t.y}.bin"), "wb") as f:
            f.write(data)
    return total


def write_mbtiles(tiles: dict, path: str, stamp: int) -> None:
    if os.path.exists(path):
        os.remove(path)
    db = sqlite3.connect(path)
    try:
        db.execute("CREATE TABLE metadata (name TEXT, value TEXT)")
        db.execute("CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB)")
        db.execute("CREATE UNIQUE INDEX tile_index ON tiles (zoom_level, tile_column, tile_row)")
        meta = {"name": f"buildings-{stamp}", "format": "bin", "minzoom": str(ZOOM), "maxzoom": str(ZOOM),
                "version": str(stamp), "attribution": ATTRIBUTION, "compression": "gzip"}
        db.executemany("INSERT INTO metadata VALUES (?, ?)", meta.items())
        for t in tiles.values():
            tms_y = (1 << t.z) - 1 - t.y
            db.execute("INSERT INTO tiles VALUES (?, ?, ?, ?)",
                       (t.z, t.x, tms_y, gzip.compress(abd.encode(t), 9)))
        db.commit()
    finally:
        db.close()


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--bbox", required=True, help="sul,oeste,norte,leste")
    p.add_argument("--stamp", type=int, required=True)
    p.add_argument("--release", default=RELEASE)
    p.add_argument("--tiles-dir")
    p.add_argument("--mbtiles")
    a = p.parse_args(argv)
    t0 = time.time()
    bbox = tuple(float(v) for v in a.bbox.split(","))
    tiles, stats = build_tiles(rows_from_overture(bbox, a.release), a.stamp)
    print(f"predios: {stats}; tiles {len(tiles)}; {time.time() - t0:.0f} s")
    if a.tiles_dir:
        total = write_tiles_dir(tiles, a.tiles_dir)
        kept = max(1, stats["kept"])
        print(f"tiles em {a.tiles_dir}: {total} bytes com gzip, {total / kept:.1f} bytes por predio")
    if a.mbtiles:
        write_mbtiles(tiles, a.mbtiles, a.stamp)
        print(f"mbtiles: {a.mbtiles}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
