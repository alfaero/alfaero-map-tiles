"""Formato ABD1: prédios de um tile z14 (spec 011). O decoder do app espelha este arquivo.

Cabeçalho de 32 bytes, little-endian: "ABD1", versão u16, reservado u16, versão da base u32
(AAAAMMDD), z u8, 3 livres, x u32, y u32, quantidade u32, reservado u32. Por prédio: altura u16
(decímetros), base u16 (decímetros), marcas u8 (bit 0 = altura estimada), vértices u16, e os
vértices como pares int16 em unidades do tile (extensão 4096, origem no canto noroeste).
"""
from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field

MAGIC = b"ABD1"
VERSION = 1
EXTENT = 4096
FLAG_ESTIMATED = 1
MAX_DM = 0xFFFF

_HEADER = struct.Struct("<4sHHIB3xIIII")  # 32 bytes
_BUILDING = struct.Struct("<HHBH")  # 7 bytes


@dataclass
class Building:
    height_dm: int
    base_dm: int
    estimated: bool
    ring: list[tuple[int, int]]  # anel aberto, unidades do tile


@dataclass
class Tile:
    z: int
    x: int
    y: int
    base_version: int
    buildings: list[Building] = field(default_factory=list)


def lonlat_to_world(lon: float, lat: float) -> tuple[float, float]:
    """Web Mercator normalizado (0..1)."""
    s = math.sin(math.radians(max(-85.05112878, min(85.05112878, lat))))
    return (lon + 180) / 360, 0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)


def tile_of(lon: float, lat: float, z: int) -> tuple[int, int]:
    wx, wy = lonlat_to_world(lon, lat)
    n = 1 << z
    return min(n - 1, max(0, int(wx * n))), min(n - 1, max(0, int(wy * n)))


def to_tile_units(lon: float, lat: float, z: int, x: int, y: int) -> tuple[int, int]:
    wx, wy = lonlat_to_world(lon, lat)
    n = 1 << z
    return round((wx * n - x) * EXTENT), round((wy * n - y) * EXTENT)


def quantize_ring(coords, z: int, x: int, y: int) -> list[tuple[int, int]]:
    """Anel lon/lat em unidades do tile, sem fechar e sem vértice repetido em sequência."""
    out: list[tuple[int, int]] = []
    for lon, lat in coords:
        p = to_tile_units(lon, lat, z, x, y)
        if not (-32768 <= p[0] <= 32767 and -32768 <= p[1] <= 32767):
            return []
        if not out or out[-1] != p:
            out.append(p)
    while len(out) > 1 and out[0] == out[-1]:
        out.pop()
    return out if len(out) >= 3 else []


def to_dm(meters: float) -> int:
    return max(0, min(MAX_DM, round(meters * 10)))


def encode(t: Tile) -> bytes:
    out = bytearray(_HEADER.pack(MAGIC, VERSION, 0, t.base_version, t.z, t.x, t.y, len(t.buildings), 0))
    for b in t.buildings:
        out += _BUILDING.pack(b.height_dm, b.base_dm, FLAG_ESTIMATED if b.estimated else 0, len(b.ring))
        out += struct.pack(f"<{len(b.ring) * 2}h", *(v for p in b.ring for v in p))
    return bytes(out)


def decode(data: bytes) -> Tile:
    if len(data) < _HEADER.size:
        raise ValueError("tile curto")
    magic, version, _, base, z, x, y, count, _ = _HEADER.unpack_from(data, 0)
    if magic != MAGIC or version != VERSION:
        raise ValueError("magic ou versão inválidos")
    t = Tile(z, x, y, base)
    off = _HEADER.size
    for _ in range(count):
        h, b, flags, n = _BUILDING.unpack_from(data, off)
        off += _BUILDING.size
        vals = struct.unpack_from(f"<{n * 2}h", data, off)
        off += n * 4
        t.buildings.append(Building(h, b, bool(flags & FLAG_ESTIMATED),
                                    [(vals[i], vals[i + 1]) for i in range(0, len(vals), 2)]))
    if off != len(data):
        raise ValueError("bytes sobrando no tile")
    return t
