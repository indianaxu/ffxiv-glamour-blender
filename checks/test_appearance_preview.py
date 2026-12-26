"""Cache ownership when an appearance preview makes a shallow outfit copy."""
from collections import OrderedDict
import importlib.util
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


MODULE = Path(__file__).resolve().parents[1] / "src/demo/character/appearance_preview.py"


class PreviewCache(unittest.TestCase):
    def setUp(self):
        # Only the game readers are external to this repository. Exercise the
        # actual clone code and its SQLite connections without game resources.
        readers = {
            "preset_character": SimpleNamespace(import_preset=None),
            "preset_customization": SimpleNamespace(parameters=None, sha=None),
            "probe_appearance_presets": SimpleNamespace(BENCHMARK_FACE_FIELDS=(), BENCHMARK_PAINT_EXTRA=()),
            "static_hair_scene": SimpleNamespace(HairGroupPose=lambda data: ("hair", data)),
        }
        mock_readers = patch.dict(sys.modules, readers)
        mock_readers.start()
        self.addCleanup(mock_readers.stop)
        spec = importlib.util.spec_from_file_location("appearance_preview", MODULE)
        self.preview = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.preview)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        catalog = Path(tmp.name).resolve() / "catalog.sqlite"
        db = sqlite3.connect(catalog)
        self.addCleanup(db.close)
        db.execute("CREATE TABLE test (id INTEGER)")
        self.old = SimpleNamespace(base=object(), pack=object(), catalog_path=catalog,
                                   database=db, prepared={"old": True}, head_parts=object(),
                                   hair_pose=object(), attachments=OrderedDict(old=True))
        self.cached = object()
        self.old.r5cache = OrderedDict(unchanged_mod_choice=self.cached)

    def clone(self, geometry, **extra):
        scene = SimpleNamespace(pack=object(), **extra)
        new = self.preview.clone_outfit(SimpleNamespace(outfit=self.old), scene, geometry_changed=geometry)
        self.addCleanup(new.database.close)
        self.assertIs(new.base, scene)
        self.assertIs(new.pack, scene.pack)
        self.assertIsNot(new.database, self.old.database)
        self.assertFalse(getattr(new, "r5cache", None))
        self.assertEqual(new.database.execute("SELECT COUNT(*) FROM test").fetchone()[0], 0)
        return new

    def test_hair_change_detaches_cached_mod_and_preserves_old_preview(self):
        new = self.clone(True, hair_group_pose_data="new")
        self.assertEqual(new.hair_pose, ("hair", "new"))
        self.assertIsNone(new.head_parts)
        self.assertEqual(new.prepared, {})
        self.assertFalse(new.attachments)
        new.r5cache = OrderedDict(unchanged_mod_choice=object())
        self.assertIs(self.old.r5cache["unchanged_mod_choice"], self.cached)
        self.assertEqual(self.old.prepared, {"old": True})
        self.assertTrue(self.old.attachments)

    def test_color_change_keeps_geometry_but_not_old_mod_owner(self):
        new = self.clone(False)
        self.assertIs(new.prepared, self.old.prepared)
        self.assertIs(new.hair_pose, self.old.hair_pose)
        self.assertIs(self.old.r5cache["unchanged_mod_choice"], self.cached)

    def test_stock_outfit_without_cached_mod_or_hair_groups(self):
        del self.old.r5cache
        new = self.clone(True)
        self.assertIsNone(new.hair_pose)
        self.assertFalse(hasattr(self.old, "r5cache"))


if __name__ == "__main__":
    unittest.main()
