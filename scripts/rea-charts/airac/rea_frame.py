#!/usr/bin/env python3
"""Moldura do mapa numa carta REA renderizada do GeoPDF (spec 012).

A georreferencia do GeoPDF do DECEA cobre a pagina inteira (titulo, legenda e rodape incluidos). O mapa
fica dentro de um quadro: a primeira e a ultima linha horizontal escura que cruzam mais de 60% da pagina
sao o topo e a base desse quadro, e onde elas comecam e terminam sao as laterais.

Roda no container do GDAL (osgeo + numpy). Uso:
  python3 rea_frame.py <pagina.tif>        -> imprime JSON {"x","y","w","h","page_w","page_h"}
"""
import json
import sys

import numpy as np
from osgeo import gdal

gdal.UseExceptions()

DARK = 400          # soma RGB abaixo disto = traco escuro
MIN_SPAN = 0.6      # a linha do quadro cruza mais de 60% da largura da pagina
MIN_SIDE = 0.5      # o quadro ocupa mais de metade da pagina em cada direcao
INSET = 6           # pixels para dentro da linha do quadro (resolucao cheia)
STRIP = 512         # linhas lidas por vez


class FrameError(RuntimeError):
    pass


def _rgb_sum(ds, x, y, w, h, bw=None, bh=None):
    bands = [ds.GetRasterBand(b).ReadAsArray(x, y, w, h, buf_xsize=bw, buf_ysize=bh).astype(np.int32)
             for b in (1, 2, 3)]
    return bands[0] + bands[1] + bands[2]


def longest_run(mask_row):
    """(tamanho, inicio, fim) da maior sequencia de True numa linha."""
    best = (0, 0, 0)
    padded = np.concatenate(([False], mask_row, [False]))
    edges = np.flatnonzero(padded[1:] != padded[:-1])
    for start, end in zip(edges[::2], edges[1::2]):
        if end - start > best[0]:
            best = (end - start, start, end - 1)
    return best


def find_horizontal_lines(dark):
    """Linhas (indice, inicio, fim) cuja maior sequencia escura passa de MIN_SPAN da largura."""
    width = dark.shape[1]
    out = []
    for i in range(dark.shape[0]):
        n, s, e = longest_run(dark[i])
        if n > MIN_SPAN * width:
            out.append((i, s, e))
    return out


def detect(ds):
    # Resolucao cheia, em faixas: o traco do quadro tem 1 a 3 px e some numa reducao por amostragem.
    W, H = ds.RasterXSize, ds.RasterYSize
    lines = []
    for y0 in range(0, H, STRIP):
        h = min(STRIP, H - y0)
        dark = _rgb_sum(ds, 0, y0, W, h) < DARK
        for run in find_horizontal_lines(dark):
            lines.append((y0 + run[0], run[1], run[2]))
    if len(lines) < 2:
        raise FrameError(f"quadro nao encontrado: {len(lines)} linha(s) longa(s)")
    top, bottom = lines[0], lines[-1]
    if (bottom[0] - top[0]) < MIN_SIDE * H:
        raise FrameError("linhas longas proximas demais: nao parece o quadro do mapa")
    x_left = min(top[1], bottom[1])
    x_right = max(top[2], bottom[2])
    # o traco tem espessura: a borda interna e a ultima linha longa colada no topo e a primeira na base
    y_top = top[0]
    for row in lines[1:]:
        if row[0] - y_top > 1:
            break
        y_top = row[0]
    y_bot = bottom[0]
    for row in reversed(lines[:-1]):
        if y_bot - row[0] > 1:
            break
        y_bot = row[0]

    x, y = x_left + INSET, y_top + INSET
    w, h = (x_right - INSET) - x, (y_bot - INSET) - y
    if w < MIN_SIDE * W or h < MIN_SIDE * H:
        raise FrameError(f"quadro pequeno demais: {w}x{h} numa pagina {W}x{H}")
    return {k: int(v) for k, v in {"x": x, "y": y, "w": w, "h": h, "page_w": W, "page_h": H}.items()}


if __name__ == "__main__":
    print(json.dumps(detect(gdal.Open(sys.argv[1]))))
