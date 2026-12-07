"""Tiles de prédios (spec 011).

Rodar (dentro de infrastructure/buildings-job): python -m unittest discover -s tests
"""
import unittest

from buildings import abd, build

SP = (-46.6560, -23.5615)


def square(cx, cy, d=0.0002):
    return [[cx - d, cy - d], [cx + d, cy - d], [cx + d, cy + d], [cx - d, cy + d], [cx - d, cy - d]]


class AbdTest(unittest.TestCase):
    def test_c1_ida_e_volta(self):
        t = abd.Tile(14, 6074, 9293, 20261207, [
            abd.Building(1615, 0, False, [(0, 0), (4096, 0), (4096, 4096)]),
            abd.Building(80, 30, True, [(-50, 10), (20, -7), (5000, 4200), (12, 33)]),
        ])
        back = abd.decode(abd.encode(t))
        self.assertEqual((back.z, back.x, back.y, back.base_version), (14, 6074, 9293, 20261207))
        self.assertEqual(back.buildings, t.buildings)

    def test_c1_tile_corrompido(self):
        data = abd.encode(abd.Tile(14, 1, 2, 3, [abd.Building(10, 0, False, [(0, 0), (1, 0), (1, 1)])]))
        with self.assertRaises(ValueError):
            abd.decode(b"XXXX" + data[4:])
        with self.assertRaises(ValueError):
            abd.decode(data + b"\x00")
        with self.assertRaises(ValueError):
            abd.decode(data[:10])

    def test_quantizacao_tira_repetido_e_fechamento(self):
        x, y = abd.tile_of(*SP, 14)
        ring = square(*SP) + [square(*SP)[0]]
        q = abd.quantize_ring(ring, 14, x, y)
        self.assertEqual(len(q), 4)
        self.assertNotEqual(q[0], q[-1])
        # anel que vira ponto some
        self.assertEqual(abd.quantize_ring([[SP[0], SP[1]]] * 4, 14, x, y), [])


class BuildTest(unittest.TestCase):
    def test_c3_altura(self):
        self.assertEqual(build.height_of(42.5, None), (42.5, False))
        self.assertEqual(build.height_of(None, 10), (10 * 3.2 + 2, True))
        self.assertEqual(build.height_of(None, None), (8.0, True))
        self.assertEqual(build.height_of(0, 0), (8.0, True))
        self.assertEqual(abd.to_dm(10_000), 0xFFFF)
        self.assertEqual(abd.to_dm(-3), 0)

    def test_c2_cada_predio_no_tile_do_proprio_centro(self):
        # dois prédios em tiles vizinhos e um multipolígono com duas partes
        x, y = abd.tile_of(*SP, 14)
        tile_w = 360 / (1 << 14)
        other = (SP[0] + tile_w, SP[1])
        rows = [
            ({"type": "Polygon", "coordinates": [square(*SP)]}, 50, None, None),
            ({"type": "Polygon", "coordinates": [square(*other)]}, None, 5, 3.0),
            ({"type": "MultiPolygon", "coordinates": [[square(*SP)], [square(SP[0] + 0.001, SP[1])]]}, None, None, None),
            ({"type": "Point", "coordinates": [0, 0]}, None, None, None),
        ]
        tiles, stats = build.build_tiles(rows, 20261207)
        self.assertEqual(stats["kept"], 4)
        self.assertEqual(stats["rows"], 4)
        self.assertEqual(stats["measured"], 1)
        self.assertEqual(stats["floors"], 1)
        self.assertEqual(stats["default"], 2)
        self.assertEqual(len(tiles), 2)
        for (tx, ty), t in tiles.items():
            for b in abd.decode(abd.encode(t)).buildings:
                xs = [p[0] for p in b.ring]
                ys = [p[1] for p in b.ring]
                cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
                self.assertTrue(0 <= cx < abd.EXTENT and 0 <= cy < abd.EXTENT, (tx, ty, cx, cy))
        home = tiles[(x, y)].buildings
        self.assertEqual(home[0].height_dm, 500)
        self.assertFalse(home[0].estimated)
        neighbor = [t for k, t in tiles.items() if k != (x, y)][0].buildings[0]
        self.assertEqual(neighbor.height_dm, round((5 * 3.2 + 2) * 10))
        self.assertEqual(neighbor.base_dm, 30)
        self.assertTrue(neighbor.estimated)


if __name__ == "__main__":
    unittest.main()
