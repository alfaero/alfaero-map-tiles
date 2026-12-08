"""Spec 012: rotina REA (python -m unittest test_rea_airac, nesta pasta)."""
import datetime as dt
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rea_airac as ra  # noqa: E402
import rea_check as rc  # noqa: E402

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "aisweb_visuais_20261208.html")


def rows():
    with open(FIXTURE, encoding="utf-8") as f:
        return ra.parse_rea(f.read())


class ListaOficial(unittest.TestCase):
    def test_ac6_le_as_26_cartas_rea_e_ignora_outros_tipos(self):
        r = rows()
        self.assertEqual(len(r), 26)
        m = {x["key"]: x for x in r}["MACEIO"]
        self.assertEqual((m["aic"], m["amdt"], m["published"], m["effective"]),
                         ("AIC N28/26", "2612A1", "2026-10-22", "2026-11-26"))
        self.assertEqual(m["pdf"], "/cartas/visuais/rea/ccv-rea-xm-maceio_rea_20261126.pdf")

    def test_chave_da_cidade_casa_aisweb_e_wfs(self):
        casos = {
            "CCV REA XM-MACEIÓ": "MACEIO", "TMA Londrina": "LONDRINA", "CTR RIBEIRÃO PRETO": "RIBEIRAO PRETO",
            "CCV Rea WS São Luis": "SAO LUIS", "CCV REA WJ1-RIO DE JANEIRO": "RIO DE JANEIRO",
            # nomes do WFS (carta_nome)
            "XP1-SÃO PAULO": "SAO PAULO", "WN-MANAUS": "MANAUS", "XQ-Ribeirão Preto": "RIBEIRAO PRETO",
            "WS-SÃO LUÍS": "SAO LUIS", "PI-Parintins": "PARINTINS",
        }
        for name, key in casos.items():
            self.assertEqual(ra.city_key(name), key, name)

    def test_seed_cobre_todas_as_cartas_da_lista(self):
        st = ra.seed_state(rows(), "x.mbtiles", "abc")
        self.assertEqual(len(st["charts"]), 26)
        self.assertIsNone(st["charts"]["MACEIO"]["tif"])
        self.assertEqual(st["charts"]["SAO PAULO"]["part"], "CCV_REA_XP1_SAO_PAULO")

    def test_parte_de_carta_nova_tem_codigo_e_cidade(self):
        r = {"name": "CCV REA XM-MACEIÓ", "key": "MACEIO"}
        self.assertEqual(ra.new_part_name(r), "CCV_REA_XM_MACEIO")


class Decisao(unittest.TestCase):
    def setUp(self):
        self.rows = rows()
        self.state = ra.seed_state(self.rows, "x.mbtiles", "abc")

    def test_ac6_sem_mudanca_nada_a_gerar(self):
        jobs, gone = ra.pending(self.rows, self.state)
        self.assertEqual((jobs, gone), ([], []))

    def test_ac6_emenda_nova_vira_trabalho(self):
        r = [dict(x) for x in self.rows]
        sp = next(x for x in r if x["key"] == "SAO PAULO")
        sp["amdt"], sp["effective"] = "2701A1", "2027-01-22"
        jobs, _ = ra.pending(r, self.state)
        self.assertEqual([j["key"] for j in jobs], ["SAO PAULO"])

    def test_ac6_carta_nova_vira_trabalho_e_carta_que_sumiu_e_avisada(self):
        r = [x for x in self.rows if x["key"] != "NATAL"]
        r.append({"key": "ARACAJU", "amdt": "2701A1", "effective": "2027-01-22", "name": "CCV REA XA-ARACAJU"})
        jobs, gone = ra.pending(r, self.state)
        self.assertEqual(([j["key"] for j in jobs], gone), (["ARACAJU"], ["NATAL"]))

    def test_grupo_e_a_efetivacao_mais_proxima(self):
        jobs = [{"key": "A", "effective": "2027-02-19"}, {"key": "B", "effective": "2027-01-22"},
                {"key": "C", "effective": "2027-01-22"}]
        self.assertEqual(sorted(j["key"] for j in ra.next_group(jobs)), ["B", "C"])


class Fonte(unittest.TestCase):
    row = {"published": "2026-10-22", "pdf": "/cartas/visuais/rea/x.pdf"}

    def head(self, status, lm=None):
        return mock.patch.object(ra, "http", return_value=(status, {"Last-Modified": lm} if lm else {}, b""))

    def test_ac7_geotiff_desta_emenda_e_preferido(self):
        with self.head(200, "Wed, 25 Nov 2026 13:31:43 GMT"):
            self.assertEqual(ra.choose_source(self.row, {"tif": "T"})[0], "tif")

    def test_ac7_geotiff_mais_velho_que_a_publicacao_vai_para_o_geopdf(self):
        with self.head(200, "Thu, 26 Mar 2026 12:42:48 GMT"):
            self.assertEqual(ra.choose_source(self.row, {"tif": "T"}), ("pdf", ra.AISWEB + "/cartas/visuais/rea/x.pdf"))

    def test_ac7_sem_geotiff_vai_para_o_geopdf(self):
        with self.head(404):
            self.assertEqual(ra.choose_source(self.row, {"tif": "T"})[0], "pdf")
        self.assertEqual(ra.choose_source(self.row, {"tif": None})[0], "pdf")


class DadosAtrasados(unittest.TestCase):
    def test_ac8_wfs_antigo_ou_ausente_entra_e_em_dia_nao(self):
        r = [{"key": "SAO PAULO", "effective": "2026-11-26"}, {"key": "MACEIO", "effective": "2026-11-26"},
             {"key": "FORTALEZA", "effective": "2025-11-27"}, {"key": "FUTURA", "effective": "2027-01-22"}]
        wfs = {"SAO PAULO": "2025-08-07", "FORTALEZA": "2025-11-27"}
        lag = ra.data_lag(r, wfs, dt.date(2026, 12, 8), {})
        self.assertEqual([k for k, _, _ in lag], ["SAO PAULO", "MACEIO"])

    def test_ac5_dado_nosso_da_mesma_emenda_tira_do_alarme(self):
        r = [{"key": "MACEIO", "effective": "2026-11-26"}]
        self.assertEqual(ra.data_lag(r, {}, dt.date(2026, 12, 8), {"MACEIO": "2026-11-26"}), [])


class Conferencia(unittest.TestCase):
    old = {(1, 0, 0): b"a", (9, 1, 1): b"sp", (9, 5, 5): b"mcz"}

    def test_ac7_so_a_area_da_carta_muda(self):
        new = {(1, 0, 0): b"a", (9, 1, 1): b"sp", (9, 5, 5): b"mcz2", (9, 5, 6): b"novo"}
        part = {(9, 5, 5): "p", (9, 5, 6): "p"}
        self.assertEqual(rc.check(new, self.old, part, {(9, 5, 5): "q", (9, 5, 4): "q"}, decode=False), [])

    def test_ac7_tile_de_outra_carta_mudado_reprova(self):
        new = {(1, 0, 0): b"a", (9, 1, 1): b"OUTRO", (9, 5, 5): b"mcz2"}
        p = rc.check(new, self.old, {(9, 5, 5): "p"}, {(9, 5, 5): "q"}, decode=False)
        self.assertTrue(any("outras cartas" in x for x in p))

    def test_ac7_tile_sumido_e_tile_fora_da_area_reprovam(self):
        new = {(1, 0, 0): b"a", (9, 5, 5): b"mcz2", (9, 9, 9): b"x"}
        p = rc.check(new, self.old, {(9, 5, 5): "p"}, {(9, 5, 5): "q"}, decode=False)
        self.assertEqual(len(p), 2)

    def test_ac7_parte_nova_muito_menor_reprova(self):
        old_part = {(9, 5, k): "q" for k in range(10)}
        new = dict(self.old)
        p = rc.check(new, self.old, {(9, 5, 5): "p"}, old_part, decode=False)
        self.assertTrue(any("tiles, antiga" in x for x in p))


class Vigencia(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.patches = [mock.patch.object(ra, n, v) for n, v in (
            ("STATE_DIR", self.dir), ("STATE_FILE", os.path.join(self.dir, "charts.json")),
            ("LOG_DIR", self.dir), ("wfs_dates", lambda: {}))]
        for p in self.patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in self.patches])
        st = ra.seed_state(rows(), "x.mbtiles", "abc")
        st["lag_day"] = "2099-01-01"
        st["ready"] = {"charts": {"MACEIO": "2612A1|2026-11-26"}, "effective": "2026-11-26", "tag": "20261126"}
        ra.save_state(st)

    def run_main(self, now):
        with open(FIXTURE, "rb") as f:
            page = f.read()
        fake_fcntl = mock.MagicMock()
        with mock.patch.object(ra, "http", return_value=(200, {}, page)), \
             mock.patch.object(ra, "publish", return_value={"file": "n.mbtiles", "rc": {"to": 11}}) as pub, \
             mock.patch.object(ra, "promote") as promote, \
             mock.patch.object(ra, "notify"), \
             mock.patch.dict(sys.modules, {"fcntl": fake_fcntl}):
            rc_ = ra.main(["--now", now])
        return rc_, pub, promote

    def test_ac7_antes_da_vigencia_nao_publica(self):
        rc_, pub, _ = self.run_main("2026-11-25T23:59:59+00:00")
        self.assertEqual(rc_, 0)
        pub.assert_not_called()

    def test_ac7_na_vigencia_publica(self):
        rc_, pub, promote = self.run_main("2026-11-26T00:00:00+00:00")
        self.assertEqual((rc_, pub.call_count, promote.call_count), (0, 1, 1))

    def test_ac7_falha_na_publicacao_nao_promove_e_avisa(self):
        with open(FIXTURE, "rb") as f:
            page = f.read()
        with mock.patch.object(ra, "http", return_value=(200, {}, page)), \
             mock.patch.object(ra, "publish", side_effect=ra.StepError("troca", "x")), \
             mock.patch.object(ra, "promote") as promote, \
             mock.patch.object(ra, "notify") as notify, \
             mock.patch.dict(sys.modules, {"fcntl": mock.MagicMock()}):
            rc_ = ra.main(["--now", "2026-11-26T01:00:00+00:00"])
        self.assertEqual(rc_, 1)
        promote.assert_not_called()
        self.assertIn("troca", notify.call_args[0][0])
        self.assertIn("ready", ra.load_state())

    def test_ac6_lista_quebrada_nao_gera_nem_publica(self):
        with mock.patch.object(ra, "http", return_value=(200, {}, b"<html>mudou</html>")), \
             mock.patch.object(ra, "publish") as pub, \
             mock.patch.object(ra, "notify") as notify, \
             mock.patch.dict(sys.modules, {"fcntl": mock.MagicMock()}):
            rc_ = ra.main(["--now", "2026-11-26T01:00:00+00:00"])
        self.assertEqual(rc_, 1)
        pub.assert_not_called()
        self.assertIn("leiaute", notify.call_args[0][0])


if __name__ == "__main__":
    unittest.main()
