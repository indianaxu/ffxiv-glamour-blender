"""Geometry-only regression tests. No user mesh, Blender or game assets needed."""
from math import hypot
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src/demo'))
from blend_hair import paired_directions


class HairCards(unittest.TestCase):
    def setUp(self):
        self.face = [(0., 0., 0.), (.01, 0., 0.), (0., .01, 0.)]
        self.sides = [(0, 1, 2), (4, 3, 5)]

    def test_separate_indices_and_opposite_winding_without_shading_normals(self):
        points = self.face * 2 + [(0., 0., .005)]
        before = list(points)
        pairs, directions = paired_directions(points, self.sides)
        self.assertEqual(pairs, 1)
        self.assertEqual(directions[:3], [(0., 0., 1.)] * 3)
        self.assertEqual(directions[3:6], [(0., 0., -1.)] * 3)
        self.assertEqual(directions[6], (0., 0., 0.))
        self.assertEqual(points, before)
        self.assertEqual(paired_directions(points, self.sides[::-1]), (pairs, directions))

    def test_posed_points_across_grid_boundary(self):
        top = [(x, y, .9999999) for x, y, z in self.face]
        back = [(x, y, 1.0000001) for x, y, z in self.face]
        self.assertEqual(paired_directions(top + back, self.sides)[0], 1)

    def test_close_layers_and_partial_matches_are_not_pairs(self):
        for z in ((.00001,) * 3, (0., 0., .00001)):
            with self.subTest(z=z):
                back = [(x, y, d) for (x, y, _), d in zip(self.face, z)]
                self.assertEqual(paired_directions(self.face + back, self.sides), (0, None))

    def test_repeated_winding_shared_points_and_ambiguous_layers(self):
        for triangles in ([(0, 1, 2)], [(0, 1, 2), (5, 3, 4)],
                          [(0, 1, 2), (0, 2, 1)], [(0, 1, 2), (0, 5, 4)],
                          self.sides + [(6, 8, 7)]):
            with self.subTest(triangles=triangles):
                self.assertEqual(paired_directions(self.face * 3, triangles), (0, None))

    def test_degenerate_faces(self):
        for p in [(0., 0., 0.), (.02, 0., 0.)]:
            self.assertEqual(paired_directions((self.face[:2] + [p]) * 2, self.sides), (0, None))

    def test_folded_strip_balances_each_vertex_once(self):
        points = self.face + [(.01, .01, .003)]
        triangles = [(0, 1, 2), (2, 1, 3), (4, 6, 5), (6, 7, 5)]
        pairs, offsets = paired_directions(points * 2, triangles)
        self.assertEqual(pairs, 2)
        for front, back in zip(offsets[:4], offsets[4:]):
            self.assertAlmostEqual(hypot(*front), 1.)
            self.assertGreater(front[2], .9)
            for x, y in zip(front, back):
                self.assertAlmostEqual(x, -y)
        self.assertLess(offsets[1][0], 0.)
        self.assertGreater(offsets[1][0], offsets[3][0])


if __name__ == '__main__':
    unittest.main()
