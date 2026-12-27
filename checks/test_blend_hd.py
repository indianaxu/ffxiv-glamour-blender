"""Synthetic UVs and option checks for HD Blender exports. No character or game data."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/demo"))
import blend_export

try:
    import numpy as np
except ImportError:
    np = None
else:
    from blend_atlas import _arrange, _components, directional_uv, surface_uv


class Options(unittest.TestCase):
    def test_default_and_legacy_calls(self):
        with patch.object(blend_export, "_executable", return_value="blender.exe"):
            self.assertEqual(blend_export._options({})[1:], (2048, 8))
            for size in (512, 1024, 2048):
                for angles in (0, 4, 8):
                    options = dict(resolution=size, angles=angles)
                    self.assertEqual(blend_export._options(options)[1:], (2048, angles))
                    self.assertEqual(options["resolution"], size)

    def test_batch_normalized_before_dispatch(self):
        from types import SimpleNamespace
        engine = SimpleNamespace(status="ready", last_scene={}, character=object())
        batch = SimpleNamespace(batch=lambda e, p, opts: opts)
        with patch.dict(sys.modules, r5_export=batch), patch.object(blend_export, "_executable"):
            normalized = blend_export.export_current(engine, "example.blend", dict(batch=True, resolution=512))
        self.assertEqual((normalized["resolution"], normalized["angles"]), (2048, 8))

    def test_invalid_options_still_rejected(self):
        for size in (True, "512", 1024.0, 768, 4096, None):
            with self.assertRaises(ValueError):
                blend_export.texture_options(size)
        for angles in (False, 1, "8", 4.0, None):
            with self.assertRaises(ValueError):
                blend_export.texture_options(2048, angles)


@unittest.skipIf(np is None, "Install NumPy to run the UV chart tests")
class TextureCharts(unittest.TestCase):
    @staticmethod
    def mesh(uv, tri):
        v = np.zeros(len(uv), dtype=[("uv", "<f4", (2,))])
        v["uv"] = uv
        return dict(vertices=v, indices=np.asarray(tri, dtype="<u4").ravel(),
                    posed_positions=np.column_stack((v["uv"], np.zeros(len(v)))))

    def test_texel_centres_survive_even_and_odd_magnification(self):
        # Include wrapped coordinates and an unreferenced far-away vertex.
        uv = (np.array([[-9, 16], [11, 16], [-9, 36], [9000, -9000]]) + 0.5) / 32
        m = self.mesh(uv, [[0, 1, 2]])
        for size, factor in ((56, 2), (80, 3)):
            surface = surface_uv(m, size, (32, 32))[:3] * size
            _, lit = directional_uv(m, size, (32, 32))
            for pixels in (surface, lit * size):
                np.testing.assert_allclose(pixels % 1, .5, atol=1.e-5)
                np.testing.assert_allclose(np.ptp(pixels, axis=0), 20 * factor, atol=1.e-5)
                self.assertGreater(pixels.min(), 0)
                self.assertLess(pixels.max(), size)

    def test_mirrors_keep_distinct_lighting_and_original_vertex_inputs(self):
        m = self.mesh([[0, 0], [.5, 0], [0, 1], [0, 1]], [[0, 1, 2], [1, 0, 3]])
        original = m["vertices"].copy()
        src = m["indices"]
        expanded, uv = directional_uv(m, 256, (64, 128))
        np.testing.assert_array_equal(m["vertices"], original)
        np.testing.assert_array_equal(expanded["vertices"], original[src])
        np.testing.assert_array_equal(expanded["indices"], np.arange(6))
        a, b = uv[:3], uv[3:]
        self.assertTrue(np.any((a.max(0) < b.min(0)) | (b.max(0) < a.min(0))))
        self.assertEqual(len(_components(src.reshape(-1, 3), original["uv"], per_vertex=True)), 1)

    def test_decal_gains_area_without_shrinking_other_chart(self):
        m = self.mesh([[0, 0], [.5, 0], [0, .5], [.6, .6], [.65, .6], [.6, .65]],
                      [[0, 1, 2], [3, 4, 5]])
        decal = np.array([[0, 0]] * 3 + [[0, 0], [36, 0], [0, 36]])
        plain = directional_uv(m, 256, (256, 256))[1]
        lit = directional_uv(m, 256, (256, 256), decal)[1]
        uv = surface_uv(m, 256, (256, 256), decal)
        for coords in (uv, lit):
            self.assertGreater(np.ptp(coords[3:], axis=0).min(), np.ptp(plain[3:], axis=0).max() * 2)
            self.assertGreaterEqual(np.ptp(coords[:3], axis=0).min(), np.ptp(plain[:3], axis=0).min())
            self.assertTrue(np.all((coords > 0) & (coords < 1)))
        self.assertGreater(uv[4, 0], uv[3, 0])
        self.assertGreater(uv[5, 1], uv[3, 1])

    def test_unknown_or_oversized_sources_keep_full_chart_fallback(self):
        m = self.mesh([[0, 0], [2, 0], [0, 3]], [[0, 1, 2]])
        self.assertIsNone(surface_uv(m, 2048, None))
        self.assertIsNone(surface_uv(m, 2048, (4096, 4096)))
        base = directional_uv(m, 2048)[1]
        np.testing.assert_array_equal(directional_uv(m, 2048, (4096, 4096))[1], base)
        self.assertTrue(np.all((base > 0) & (base < 1)))
        self.assertIsNone(_arrange([(201, 8)], 210, 5, integral=True))
        self.assertEqual(_arrange([(200, 8)], 210, 5, integral=True)[1], 1)

    def test_nonfinite_uv_cannot_be_packed(self):
        m = self.mesh([[0, 0], [1, 0], [0, float("nan")]], [[0, 1, 2]])
        for fn in (surface_uv, directional_uv):
            with self.assertRaises(ValueError):
                fn(m, 2048, (256, 256))


if __name__ == "__main__":
    unittest.main()
