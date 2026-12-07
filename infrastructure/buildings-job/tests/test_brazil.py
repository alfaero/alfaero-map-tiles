"""Build em blocos (spec 011): o tile calculado no SQL bate com o do Python.

Rodar (dentro de infrastructure/buildings-job, com duckdb instalado):
  python -m unittest discover -s tests
"""
import unittest

from buildings import abd, brazil

POINTS = [
    (-46.6560, -23.5615),  # Paulista
    (-43.1729, -22.9068),  # Rio
    (-47.8825, -15.7942),  # Brasília
    (-60.0217, -3.1190),  # Manaus
    (-34.8770, -7.1195),  # João Pessoa, ponta leste
    (-73.98, 4.9),  # canto noroeste da caixa
    (-53.5, -33.7),  # Chuí
]


class SqlTileTest(unittest.TestCase):
    def test_x14_y14_do_sql_igual_ao_python(self):
        try:
            import duckdb
        except ImportError:
            self.skipTest("duckdb ausente")
        con = duckdb.connect()
        rows = ", ".join(
            f"({{'xmin': {lon - 1e-5}, 'xmax': {lon + 1e-5}, 'ymin': {lat - 1e-5}, 'ymax': {lat + 1e-5}}})"
            for lon, lat in POINTS
        )
        got = con.execute(f"SELECT {brazil._X14}, {brazil._Y14} FROM (VALUES {rows}) t(bbox)").fetchall()
        for (lon, lat), (x, y) in zip(POINTS, got):
            self.assertEqual((x, y), abd.tile_of(lon, lat, 14), (lon, lat))

    def test_bloco_contem_os_tiles_dele(self):
        for lon, lat in POINTS:
            x, y = abd.tile_of(lon, lat, 14)
            bx, by = x >> brazil.SHIFT, y >> brazil.SHIFT
            s, w, n, e = brazil.tile_bounds(brazil.BLOCK_ZOOM, bx, by)
            self.assertTrue(s <= lat <= n and w <= lon <= e, (lon, lat, (s, w, n, e)))
            self.assertEqual(abd.tile_of(lon, lat, brazil.BLOCK_ZOOM), (bx, by))


if __name__ == "__main__":
    unittest.main()
