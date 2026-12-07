"""Obstáculos oficiais do Brasil: camada WFS `ICA:opea` do GeoAISWEB (DECEA/ICA).

Spec 010 do alfaero-map-tiles. "Objeto projetado no Espaço Aéreo": pontos com tipo AIXM, altura
medida sobre o solo e a altitude do topo e da base. Coleta paginada pelo GeoServer público, sem
chave. Relevo e vegetação (NATURAL_HIGHPOINT, TREE, VEGETATION) ficam fora: não são estrutura e o
terreno já vem do modelo de elevação.

Baixar e conferir (no launcher, antes do job):
  python -m obstacles.decea --download decea-obstacles.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time

from . import aob
from .model import DECEA_ID_BASE

WFS_URL = "https://geoaisweb.decea.mil.br/geoserver/wfs"
LAYER = "ICA:opea"
FIELDS = "objectid,aixm_code,latitude,longitude,altura,altitude_topo,altitude_base,uom,data_atualizacao"
PAGE_SIZE = 100_000  # o servidor aceita página de 100.000 (07/12/2026)
MAX_PAGES = 20  # teto: 2 milhões de objetos, quase 10 vezes a camada de hoje
FT_TO_M = 0.3048
UA = {"User-Agent": "alfaero-obstacles-job/1 (tiles.alfaero.com)"}

_TYPES = {
    "WINDMILL": aob.WIND_TURBINE,
    "WINDMILL_FARMS": aob.WIND_TURBINE,
    "TRANSMISSION_LINE": aob.TRANSMISSION_TOWER,
    "TOWER": aob.TELECOM_TOWER,
    "ANTENNA": aob.TELECOM_TOWER,
    "NAVAID": aob.TELECOM_TOWER,
    "POLE": aob.MAST,
    "STACK": aob.CHIMNEY,
    "COOLING_TOWER": aob.CHIMNEY,
}
_SKIP = {"NATURAL_HIGHPOINT", "TREE", "VEGETATION"}


class DeceaError(RuntimeError):
    pass


def decea_type(raw: str | None) -> int | None:
    t = (raw or "").strip().upper()
    if t in _SKIP:
        return None
    return _TYPES.get(t, aob.GENERIC)


def _num(v) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def height_m(props: dict) -> float | None:
    """`altura`; sem ela, topo menos base quando dá positivo. Unidade fora de metro é pé."""
    h = _num(props.get("altura"))
    if h is None:
        top, base = _num(props.get("altitude_topo")), _num(props.get("altitude_base"))
        if top is not None and base is not None and top > base:
            h = top - base
    if h is None or h <= 0:
        return None
    uom = (props.get("uom") or "M").strip().upper()
    return h * FT_TO_M if uom in ("FT", "[FT_I]") else h


def stable_id(objectid: str) -> int:
    return DECEA_ID_BASE + int.from_bytes(hashlib.sha1(objectid.encode()).digest()[:6], "big")


def parse_features(features: list[dict]) -> tuple[list[dict], dict]:
    """Itens no formato da base: id, name, lat, lon, type, height_m. Retorna (itens, contagens)."""
    items: list[dict] = []
    stats = {"read": 0, "skipped_type": 0, "no_height": 0, "no_position": 0, "duplicate": 0}
    seen: set[str] = set()
    for f in features:
        stats["read"] += 1
        p = f.get("properties") or {}
        typ = decea_type(p.get("aixm_code"))
        if typ is None:
            stats["skipped_type"] += 1
            continue
        lat, lon = _num(p.get("latitude")), _num(p.get("longitude"))
        if lat is None or lon is None:
            coords = ((f.get("geometry") or {}).get("coordinates") or [])
            if len(coords) >= 2:
                lon, lat = _num(coords[0]), _num(coords[1])
        if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            stats["no_position"] += 1
            continue
        h = height_m(p)
        if h is None:
            stats["no_height"] += 1
            continue
        oid = str(p.get("objectid") or f.get("id") or "").strip()
        if not oid or oid in seen:
            stats["duplicate"] += 1
            continue
        seen.add(oid)
        items.append({
            "id": stable_id(oid),
            "name": f"{(p.get('aixm_code') or '').strip()} {oid}".strip(),
            "lat": lat,
            "lon": lon,
            "type": typ,
            "height_m": h,
        })
    return items, stats


def _get_json(session, params: dict) -> dict:
    """GET com espera crescente só em erro transitório (conexão, 429, 5xx)."""
    import requests

    last = None
    for attempt in range(5):
        try:
            r = session.get(WFS_URL, params=params, timeout=300, headers=UA)
            if r.status_code == 200:
                return r.json()
            last = f"HTTP {r.status_code}"
            if r.status_code < 500 and r.status_code != 429:
                break
        except (requests.RequestException, ValueError) as e:
            last = str(e)
        print(f"decea: tentativa {attempt + 1}: {last}")
        time.sleep(10 * (attempt + 1))
    raise DeceaError(f"{WFS_URL} falhou: {last}")


def fetch_features(session, page_size: int = PAGE_SIZE, max_pages: int = MAX_PAGES) -> list[dict]:
    """Camada inteira, paginada e ordenada por `objectid`; confere a soma com `numberMatched`."""
    features: list[dict] = []
    matched = None
    for page in range(max_pages):
        data = _get_json(session, {
            "service": "WFS", "version": "2.0.0", "request": "GetFeature", "typeNames": LAYER,
            "outputFormat": "application/json", "count": page_size, "startIndex": page * page_size,
            "sortBy": "objectid", "propertyName": FIELDS,
        })
        batch = data.get("features") or []
        matched = data.get("numberMatched", matched)
        features.extend(batch)
        print(f"decea: pagina {page + 1}: {len(batch)} (total {len(features)} de {matched})")
        if len(batch) < page_size:
            break
    else:
        raise DeceaError(f"teto de {max_pages} paginas atingido com {len(features)} objetos")
    if isinstance(matched, int) and len(features) != matched:
        raise DeceaError(f"vieram {len(features)} objetos, o servidor diz {matched}")
    return features


def main(argv=None) -> int:
    import requests

    p = argparse.ArgumentParser()
    p.add_argument("--download", required=True, help="caminho do JSON com as features conferidas")
    p.add_argument("--min", type=int, default=150_000, help="mínimo de objetos (coleta pela metade)")
    a = p.parse_args(argv)
    try:
        features = fetch_features(requests.Session())
    except DeceaError as e:
        print(f"decea: {e}")
        return 2
    if len(features) < a.min:
        print(f"decea: {len(features)} objetos abaixo do minimo {a.min}")
        return 3
    with open(a.download, "w", encoding="utf-8") as f:
        json.dump(features, f)
    items, stats = parse_features(features)
    print(f"decea: {len(features)} objetos em {a.download}; base {len(items)} ({stats})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
