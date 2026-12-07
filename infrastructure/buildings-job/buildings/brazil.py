"""Prédios do Brasil inteiro em blocos (spec 011), retomável.

  python -m buildings.brazil --stamp 20261207 --work work/br.mbtiles --pmtiles out/buildings-br-z14-20261207.pmtiles

1. Conta os prédios por bloco z8 numa consulta só (blocos vazios não são lidos de novo).
2. Por bloco, o DuckDB devolve os prédios já ordenados pelo tile z14 de destino (calculado no SQL a
   partir do centro da caixa); o tile é montado e gravado no MBTiles de trabalho assim que a ordem
   passa dele. Um prédio inteiro (todas as partes) vai para um tile só.
3. Bloco pronto fica registrado: rodar de novo continua de onde parou.
4. Exporta o PMTiles na ordem de tileid, sem compressão interna (cada tile já vai em gzip, como o
   AOB1 dos obstáculos; o app reconhece o gzip pelo cabeçalho).
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import os
import sqlite3
import sys
import time

from . import abd
from .build import ATTRIBUTION, RELEASE, ZOOM, exterior_rings, height_of

BLOCK_ZOOM = 8
# Uma consulta ao Overture custa cerca de 55 s fixos (varre os metadados do arquivo todo): os blocos
# pendentes são lidos em grupos de zoom 6 (até 16 blocos por consulta).
GROUP_ZOOM = 6
SHIFT = ZOOM - BLOCK_ZOOM  # 64 tiles z14 por lado de bloco
BRAZIL = (-33.8, -74.0, 5.3, -34.7)  # sul, oeste, norte, leste (caixa; pega pedaço dos vizinhos)

_X14 = f"floor(((bbox.xmin + bbox.xmax) / 2 + 180) / 360 * {1 << ZOOM})::INTEGER"
_LAT = "radians((bbox.ymin + bbox.ymax) / 2)"
_Y14 = f"floor((0.5 - ln((1 + sin({_LAT})) / (1 - sin({_LAT}))) / (4 * pi())) * {1 << ZOOM})::INTEGER"


def tile_bounds(z: int, x: int, y: int) -> tuple[float, float, float, float]:
    """(sul, oeste, norte, leste) do tile."""
    n = 1 << z

    def lat(yy):
        return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * yy / n))))

    return lat(y + 1), x / n * 360 - 180, lat(y), (x + 1) / n * 360 - 180


def _connect_overture():
    import duckdb

    con = duckdb.connect()
    con.execute("INSTALL httpfs; LOAD httpfs; INSTALL spatial; LOAD spatial; SET s3_region='us-west-2';")
    # Rede instável no meio de uma consulta longa: espera e tenta mais antes de desistir.
    con.execute("SET http_timeout=120000; SET http_retries=10; SET http_retry_wait_ms=2000; SET http_retry_backoff=2;")
    return con


def _src(release: str) -> str:
    return f"read_parquet('s3://overturemaps-us-west-2/release/{release}/theme=buildings/type=building/*', hive_partitioning=1)"


def open_work(path: str) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    db = sqlite3.connect(path)
    db.executescript("""
      CREATE TABLE IF NOT EXISTS tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB);
      CREATE UNIQUE INDEX IF NOT EXISTS tile_index ON tiles (zoom_level, tile_column, tile_row);
      CREATE TABLE IF NOT EXISTS blocks (bx INTEGER, by INTEGER, n INTEGER, done INTEGER DEFAULT 0,
                                         buildings INTEGER, PRIMARY KEY (bx, by));
      CREATE TABLE IF NOT EXISTS stats (name TEXT PRIMARY KEY, value INTEGER);
    """)
    return db


def plan_blocks(db, con, release: str, box=BRAZIL) -> int:
    if db.execute("SELECT count(*) FROM blocks").fetchone()[0]:
        return 0
    s, w, n, e = box
    q = f"""
      SELECT {_X14} // {1 << SHIFT} AS bx, {_Y14} // {1 << SHIFT} AS by, count(*) AS n
      FROM {_src(release)}
      WHERE bbox.xmin > {w} AND bbox.xmax < {e} AND bbox.ymin > {s} AND bbox.ymax < {n}
      GROUP BY 1, 2
    """
    rows = con.execute(q).fetchall()
    db.executemany("INSERT INTO blocks (bx, by, n) VALUES (?, ?, ?)", rows)
    db.commit()
    return len(rows)


def _put_tile(db, t: abd.Tile) -> int:
    data = gzip.compress(abd.encode(t), 9)
    db.execute("INSERT OR REPLACE INTO tiles VALUES (?, ?, ?, ?)", (t.z, t.x, (1 << t.z) - 1 - t.y, data))
    return len(data)


def build_block(db, con, release: str, stamp: int, bx: int, by: int, stats: dict,
                blocks: list[tuple[int, int]] | None = None) -> int:
    """Monta um bloco z8, ou o grupo z6 que contém [bx, by] restrito a [blocks] (pendentes)."""
    if blocks:
        gs = BLOCK_ZOOM - GROUP_ZOOM
        s, w, n, e = tile_bounds(GROUP_ZOOM, bx >> gs, by >> gs)
        keys = ", ".join(str(x * 100000 + y) for x, y in blocks)
        where = f"(x14 // {1 << SHIFT}) * 100000 + (y14 // {1 << SHIFT}) IN ({keys})"
    else:
        s, w, n, e = tile_bounds(BLOCK_ZOOM, bx, by)
        where = f"x14 // {1 << SHIFT} = {bx} AND y14 // {1 << SHIFT} = {by}"
    q = f"""
      SELECT ST_AsGeoJSON(geometry), height, num_floors, min_height, x14, y14 FROM (
        SELECT geometry, height, num_floors, min_height, {_X14} AS x14, {_Y14} AS y14
        FROM {_src(release)}
        WHERE bbox.xmax >= {w} AND bbox.xmin <= {e} AND bbox.ymax >= {s} AND bbox.ymin <= {n}
      ) WHERE {where}
      ORDER BY x14, y14
    """
    cur = con.execute(q)
    tile = None
    count = 0
    while True:
        batch = cur.fetchmany(20_000)
        if not batch:
            break
        for geo, h, fl, mh, x14, y14 in batch:
            if tile is None or (tile.x, tile.y) != (x14, y14):
                if tile is not None and tile.buildings:
                    stats["bytes"] += _put_tile(db, tile)
                    stats["tiles"] += 1
                tile = abd.Tile(ZOOM, x14, y14, stamp)
            height_m, estimated = height_of(h, fl)
            stats["measured" if not estimated else ("floors" if fl else "default")] += 1
            base_m = float(mh) if mh and mh > 0 else 0.0
            for ring in exterior_rings(json.loads(geo)):
                q_ring = abd.quantize_ring(ring, ZOOM, x14, y14)
                if not q_ring:
                    stats["degenerate"] += 1
                    continue
                tile.buildings.append(abd.Building(abd.to_dm(height_m), abd.to_dm(base_m), estimated, q_ring))
                count += 1
    if tile is not None and tile.buildings:
        stats["bytes"] += _put_tile(db, tile)
        stats["tiles"] += 1
    return count


def export_pmtiles(db, path: str, stamp: int) -> tuple[int, int]:
    from pmtiles.tile import Compression, TileType, zxy_to_tileid
    from pmtiles.writer import Writer

    rows = db.execute("SELECT zoom_level, tile_column, tile_row FROM tiles").fetchall()
    keyed = sorted((zxy_to_tileid(z, x, (1 << z) - 1 - r), z, x, r) for z, x, r in rows)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    minx = miny = 1 << ZOOM
    maxx = maxy = 0
    with open(path, "wb") as f:
        w = Writer(f)
        for tid, z, x, r in keyed:
            data = db.execute("SELECT tile_data FROM tiles WHERE zoom_level=? AND tile_column=? AND tile_row=?",
                              (z, x, r)).fetchone()[0]
            w.write_tile(tid, data)
            y = (1 << z) - 1 - r
            minx, maxx, miny, maxy = min(minx, x), max(maxx, x), min(miny, y), max(maxy, y)
        s, west, _, _ = tile_bounds(ZOOM, minx, maxy)
        _, _, north, east = tile_bounds(ZOOM, maxx, miny)
        w.finalize(
            {
                "tile_type": TileType.UNKNOWN,
                "tile_compression": Compression.NONE,
                "min_zoom": ZOOM,
                "max_zoom": ZOOM,
                "min_lon_e7": int(west * 1e7),
                "min_lat_e7": int(s * 1e7),
                "max_lon_e7": int(east * 1e7),
                "max_lat_e7": int(north * 1e7),
                "center_zoom": ZOOM,
                "center_lon_e7": int(-46.656 * 1e7),
                "center_lat_e7": int(-23.5615 * 1e7),
            },
            {"name": f"buildings-br-{stamp}", "format": "abd1", "version": str(stamp), "attribution": ATTRIBUTION},
        )
    return len(keyed), os.path.getsize(path)


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--stamp", type=int, required=True)
    p.add_argument("--work", required=True, help="MBTiles de trabalho (retomável)")
    p.add_argument("--pmtiles", help="arquivo final; exporta quando todos os blocos estiverem prontos")
    p.add_argument("--release", default=RELEASE)
    p.add_argument("--box", help="sul,oeste,norte,leste (padrão: caixa do Brasil)")
    a = p.parse_args(argv)
    box = tuple(float(v) for v in a.box.split(",")) if a.box else BRAZIL
    db = open_work(a.work)
    con = _connect_overture()
    t0 = time.time()
    planned = plan_blocks(db, con, a.release, box)
    if planned:
        print(f"blocos z{BLOCK_ZOOM} com predios: {planned} ({time.time() - t0:.0f} s)", flush=True)
    pending = db.execute("SELECT bx, by, n FROM blocks WHERE done = 0 ORDER BY n DESC").fetchall()
    total = db.execute("SELECT count(*), sum(n) FROM blocks").fetchone()
    print(f"blocos pendentes: {len(pending)} de {total[0]} ({total[1]} predios na contagem)", flush=True)
    # Grupos z6 dos pendentes, maiores primeiro.
    gs = BLOCK_ZOOM - GROUP_ZOOM
    groups: dict[tuple[int, int], list[tuple[int, int, int]]] = {}
    for bx, by, n in pending:
        groups.setdefault((bx >> gs, by >> gs), []).append((bx, by, n))
    ordered = sorted(groups.values(), key=lambda g: -sum(b[2] for b in g))
    print(f"grupos z{GROUP_ZOOM}: {len(ordered)}", flush=True)
    for i, group in enumerate(ordered, 1):
        tb = time.time()
        stats = {"measured": 0, "floors": 0, "default": 0, "degenerate": 0, "tiles": 0, "bytes": 0}
        bx, by, _ = group[0]
        kept = None
        for attempt in range(3):
            try:
                kept = build_block(db, con, a.release, a.stamp, bx, by, stats,
                                   blocks=[(b[0], b[1]) for b in group])
                break
            except Exception as e:  # rede: tenta de novo o grupo inteiro (tiles são regravados)
                if 'IO Error' not in str(e) and 'HTTP' not in str(e):
                    raise
                print(f"grupo {bx >> gs}/{by >> gs}: falha de rede ({e.__class__.__name__}), tentativa {attempt + 1}",
                      flush=True)
                time.sleep(30 * (attempt + 1))
                con = _connect_overture()
                stats = {k: 0 for k in stats}
        if kept is None:
            raise RuntimeError(f"grupo {bx >> gs}/{by >> gs} falhou 3 vezes por rede")
        db.executemany("UPDATE blocks SET done = 1 WHERE bx = ? AND by = ?", [(b[0], b[1]) for b in group])
        bx = f"{len(group)} blocos em {bx >> gs}"
        by = by >> gs
        for k, v in stats.items():
            db.execute("INSERT INTO stats VALUES (?, ?) ON CONFLICT(name) DO UPDATE SET value = value + ?",
                       (k, v, v))
        db.commit()
        print(f"[{i}/{len(ordered)}] grupo {bx}/{by}: {kept} predios em {stats['tiles']} tiles, "
              f"{stats['bytes'] / 1e6:.1f} MB, {time.time() - tb:.0f} s", flush=True)
    st = dict(db.execute("SELECT name, value FROM stats").fetchall())
    print(f"total: {st} ({(time.time() - t0) / 60:.0f} min)", flush=True)
    if a.pmtiles:
        if db.execute("SELECT count(*) FROM blocks WHERE done = 0").fetchone()[0]:
            print("ainda ha blocos pendentes; nao exporta")
            return 1
        n_tiles, size = export_pmtiles(db, a.pmtiles, a.stamp)
        print(f"pmtiles: {a.pmtiles}, {n_tiles} tiles, {size / 1e9:.2f} GB", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
