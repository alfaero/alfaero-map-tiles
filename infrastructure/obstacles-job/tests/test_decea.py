"""Obstáculos oficiais do Brasil (DECEA/ICA, camada WFS ICA:opea), spec 010.

Rodar (dentro de infrastructure/obstacles-job): python -m unittest discover -s tests
"""
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

from obstacles import aob, check, decea, tiling
from obstacles.model import (ANEEL_ID_BASE, DECEA_ID_BASE, DFS_ID_BASE, Base, Obstacle,
                             merge_nats)


def feat(oid, code, lat=-23.5, lon=-46.6, altura=37, topo=797, base=760, uom="M"):
    return {"type": "Feature", "id": f"opea.{oid}", "geometry": None, "properties": {
        "objectid": oid, "aixm_code": code, "latitude": lat, "longitude": lon,
        "altura": altura, "altitude_topo": topo, "altitude_base": base, "uom": uom,
        "data_atualizacao": "2026-12-03Z"}}


# Formato real da camada (07/12/2026): ponto com tipo AIXM, altura em metros, às vezes nula.
FEATURES = [
    feat("BRAGA0079872", "BUILDING"),
    feat("T1", "TOWER", altura=60),
    feat("A1", "ANTENNA", altura=None, topo=900, base=820),  # altura por topo - base
    feat("W1", "WINDMILL", lat=-5.3, lon=-35.9, altura=120),
    feat("WF1", "WINDMILL_FARMS", lat=-5.31, lon=-35.91, altura=120),
    feat("L1", "TRANSMISSION_LINE", altura=45),
    feat("P1", "POLE", altura=20),
    feat("S1", "STACK", altura=80),
    feat("C1", "CRANE", altura=50),
    feat("F1", "TOWER", altura=200, uom="FT"),
    feat("N1", "NATURAL_HIGHPOINT", altura=30),
    feat("TR1", "TREE", altura=25),
    feat("V1", "VEGETATION", altura=18),
    feat("X1", "TOWER", altura=None, topo=None, base=760),  # sem altura nenhuma
    feat("X2", "TOWER", altura=None, topo=700, base=760),  # topo abaixo da base
    feat("X3", "TOWER", lat=None, lon=None),  # sem posição
    feat("T1", "TOWER", altura=60),  # objectid repetido
]


class DeceaParseTest(unittest.TestCase):
    def setUp(self):
        self.items, self.stats = decea.parse_features(FEATURES)
        self.by_oid = {i["name"].split()[-1]: i for i in self.items}

    def test_c2_tipos(self):
        self.assertEqual(self.by_oid["BRAGA0079872"]["type"], aob.GENERIC)
        self.assertEqual(self.by_oid["T1"]["type"], aob.TELECOM_TOWER)
        self.assertEqual(self.by_oid["A1"]["type"], aob.TELECOM_TOWER)
        self.assertEqual(self.by_oid["W1"]["type"], aob.WIND_TURBINE)
        self.assertEqual(self.by_oid["WF1"]["type"], aob.WIND_TURBINE)
        self.assertEqual(self.by_oid["L1"]["type"], aob.TRANSMISSION_TOWER)
        self.assertEqual(self.by_oid["P1"]["type"], aob.MAST)
        self.assertEqual(self.by_oid["S1"]["type"], aob.CHIMNEY)
        self.assertEqual(self.by_oid["C1"]["type"], aob.GENERIC)

    def test_c2_relevo_e_vegetacao_ficam_fora(self):
        for oid in ("N1", "TR1", "V1"):
            self.assertNotIn(oid, self.by_oid)
        self.assertEqual(self.stats["skipped_type"], 3)

    def test_c3_altura(self):
        self.assertEqual(self.by_oid["BRAGA0079872"]["height_m"], 37)
        self.assertEqual(self.by_oid["A1"]["height_m"], 80)  # 900 - 820
        self.assertAlmostEqual(self.by_oid["F1"]["height_m"], 200 * 0.3048, places=3)
        self.assertNotIn("X1", self.by_oid)
        self.assertNotIn("X2", self.by_oid)
        self.assertEqual(self.stats["no_height"], 2)

    def test_sem_posicao_e_repetido_ficam_fora(self):
        self.assertNotIn("X3", self.by_oid)
        self.assertEqual(self.stats["no_position"], 1)
        self.assertEqual(self.stats["duplicate"], 1)
        self.assertEqual(self.stats["read"], len(FEATURES))
        self.assertEqual(len(self.items), 10)

    def test_c4_id_estavel_e_na_faixa_do_decea(self):
        again, _ = decea.parse_features(FEATURES)
        self.assertEqual([i["id"] for i in self.items], [i["id"] for i in again])
        for i in self.items:
            self.assertGreaterEqual(i["id"], DECEA_ID_BASE)
            self.assertLess(i["id"], DECEA_ID_BASE + (1 << 48))
        # a faixa da DFS (48 bits a partir de DFS_ID_BASE) não encosta na do DECEA
        self.assertGreater(DECEA_ID_BASE, DFS_ID_BASE + (1 << 48))
        self.assertLess(DECEA_ID_BASE + (1 << 48), 1 << 64)


class DeceaMergeTest(unittest.TestCase):
    def setUp(self):
        self.items, _ = decea.parse_features(FEATURES)
        self.by_oid = {i["name"].split()[-1]: i for i in self.items}

    def keep_aneel(self, o):
        return ANEEL_ID_BASE <= o.id < ANEEL_ID_BASE * 2

    def test_c5_par_do_osm_sai_e_fica_o_oficial(self):
        osm_mast = Obstacle(7, -23.5001, -46.6001, aob.MAST, None)
        base = Base(obstacles={7: osm_mast}, lines=[])
        stats = merge_nats(base, [self.by_oid["T1"]], keep=self.keep_aneel)
        self.assertEqual(stats["replaced"], 1)
        self.assertNotIn(7, base.obstacles)
        self.assertIn(self.by_oid["T1"]["id"], base.obstacles)

    def test_c5_aerogerador_da_aneel_fica(self):
        aneel_id = ANEEL_ID_BASE + 42
        base = Base(obstacles={aneel_id: Obstacle(aneel_id, -5.3001, -35.9001, aob.WIND_TURBINE, 120, 45.0)},
                    lines=[])
        stats = merge_nats(base, [self.by_oid["W1"]], keep=self.keep_aneel)
        self.assertEqual(stats["kept_existing"], 1)
        self.assertIn(aneel_id, base.obstacles)
        self.assertEqual(base.obstacles[aneel_id].heading_deg, 45.0)
        self.assertNotIn(self.by_oid["W1"]["id"], base.obstacles)

    def test_c5_contraprova_aerogerador_do_osm_e_trocado(self):
        base = Base(obstacles={9: Obstacle(9, -5.3001, -35.9001, aob.WIND_TURBINE, None)}, lines=[])
        stats = merge_nats(base, [self.by_oid["W1"]], keep=self.keep_aneel)
        self.assertEqual(stats["replaced"], 1)
        self.assertIn(self.by_oid["W1"]["id"], base.obstacles)


class FakeResponse:
    def __init__(self, status, payload=None):
        self.status_code = status
        self._payload = payload

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, params=None, timeout=None, headers=None):
        self.calls.append(dict(params))
        return self.responses.pop(0)


def page(n, matched):
    return {"numberMatched": matched, "features": [feat(f"O{i}", "TOWER") for i in range(n)]}


@mock.patch("obstacles.decea.time.sleep", lambda s: None)
class DeceaDownloadTest(unittest.TestCase):
    def test_c1_pagina_ate_acabar_e_confere_a_soma(self):
        s = FakeSession([FakeResponse(200, page(3, 5)), FakeResponse(200, page(2, 5))])
        got = decea.fetch_features(s, page_size=3)
        self.assertEqual(len(got), 5)
        self.assertEqual([c["startIndex"] for c in s.calls], [0, 3])
        self.assertTrue(all(c["count"] == 3 and c["sortBy"] == "objectid" for c in s.calls))

    def test_c1_soma_diferente_do_servidor_falha(self):
        s = FakeSession([FakeResponse(200, page(3, 9)), FakeResponse(200, page(1, 9))])
        with self.assertRaises(decea.DeceaError):
            decea.fetch_features(s, page_size=3)

    def test_c1_repete_em_erro_transitorio(self):
        s = FakeSession([FakeResponse(503), FakeResponse(429), FakeResponse(200, page(2, 2))])
        self.assertEqual(len(decea.fetch_features(s, page_size=3)), 2)
        self.assertEqual(len(s.calls), 3)

    def test_c1_nao_repete_erro_do_cliente(self):
        s = FakeSession([FakeResponse(400), FakeResponse(200, page(2, 2))])
        with self.assertRaises(decea.DeceaError):
            decea.fetch_features(s, page_size=3)
        self.assertEqual(len(s.calls), 1)

    def test_c1_teto_de_paginas(self):
        # Servidor sem numberMatched: só o teto impede o laço de seguir.
        s = FakeSession([FakeResponse(200, {"features": page(3, 0)["features"]}) for _ in range(3)])
        with self.assertRaises(decea.DeceaError):
            decea.fetch_features(s, page_size=3, max_pages=2)

    def test_c1_maior_pagina_aceita(self):
        self.assertEqual(decea.PAGE_SIZE, 100_000)


class DeceaCheckTest(unittest.TestCase):
    def test_c6_piso_do_decea(self):
        items, _ = decea.parse_features(FEATURES)
        base = Base(obstacles={}, lines=[])
        merge_nats(base, items)
        tiles = tiling.build_tiles(base, 20261207)
        # O check não fecha o SQLite; no Windows a pasta temporária não apagaria.
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            path = os.path.join(d, "out.mbtiles")
            tiling.write_mbtiles(tiles, path, 20261207, "teste")
            db = sqlite3.connect(path)
            n = db.execute("SELECT count(*) FROM tiles").fetchone()[0]
            db.close()
            self.assertGreater(n, 0)
            self.assertEqual(check.main([path, "--min-decea", "10"]), 0)
            self.assertEqual(check.main([path, "--min-decea", "11"]), 1)
            # o DECEA não conta como DFS
            self.assertEqual(check.main([path, "--min-dfs", "1"]), 1)


if __name__ == "__main__":
    unittest.main()
