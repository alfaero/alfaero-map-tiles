"""Spec 009: guardas do publicador (python -I -m unittest test_publish_rea, nesta pasta)."""
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import publish_rea  # noqa: E402


class Guards(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def run_main(self, now):
        with mock.patch.object(sys, "argv", ["x", self.dir, "--now", now]), \
             mock.patch.object(publish_rea, "publish") as pub, \
             mock.patch.object(publish_rea, "notify"):
            rc = publish_rea.main()
        return rc, pub

    def test_ac4_antes_da_vigencia_nao_publica(self):
        rc, pub = self.run_main("2026-11-25T23:59:59+00:00")
        self.assertEqual(rc, 0)
        pub.assert_not_called()

    def test_ac4_na_vigencia_publica_uma_vez(self):
        rc, pub = self.run_main("2026-11-26T00:00:00+00:00")
        self.assertEqual((rc, pub.call_count), (0, 1))
        self.assertTrue(os.path.exists(os.path.join(self.dir, "publicado_20261126")))
        rc, pub = self.run_main("2026-11-26T03:00:00+00:00")
        pub.assert_not_called()

    def test_ac5_falha_nao_marca_publicado_e_libera_trava(self):
        with mock.patch.object(sys, "argv", ["x", self.dir, "--now", "2026-11-26T01:00:00+00:00"]), \
             mock.patch.object(publish_rea, "publish", side_effect=publish_rea.PublishError("x")), \
             mock.patch.object(publish_rea, "notify") as notify:
            rc = publish_rea.main()
        self.assertEqual(rc, 1)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "publicado_20261126")))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "publicando.lock")))
        self.assertIn("falhou", notify.call_args[0][0])

    def test_ac5_conferencia_reprovada_nao_publica(self):
        import json
        open(os.path.join(self.dir, "conferido.json"), "w").write(json.dumps({"ok": False, "problems": ["z9"], "file": "x", "sha256": "0"}))
        with self.assertRaises(publish_rea.PublishError):
            publish_rea.publish(self.dir, print)

    def test_probe_tile_converte_xyz_para_tms(self):
        p = os.path.join(self.dir, "t.mbtiles")
        con = sqlite3.connect(p)
        con.execute("CREATE TABLE tiles (zoom_level, tile_column, tile_row, tile_data)")
        con.execute("INSERT INTO tiles VALUES (9, 189, 221, x'00')")  # TMS 221 = XYZ 290
        con.commit(); con.close()
        self.assertEqual(publish_rea.probe_tile(p), (9, 189, 290))

    def test_ssh_envia_script_em_bytes_so_com_lf(self):
        # falha real de 26/11/2026: o pipe em modo texto do Windows mandou CRLF ao bash
        with mock.patch.object(publish_rea.subprocess, "run") as r:
            r.return_value = mock.Mock(returncode=0, stdout=b"OK\n", stderr=b"")
            out = publish_rea.ssh("x", "set -u\ncd /tmp\necho OK\n")
        sent = r.call_args.kwargs["input"]
        self.assertIsInstance(sent, bytes)
        self.assertNotIn(b"\r", sent)
        self.assertNotIn("text", r.call_args.kwargs)
        self.assertEqual(out, "OK\n")


if __name__ == "__main__":
    unittest.main()
