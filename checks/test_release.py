"""Data-free checks for the public overlay and virtual file classification."""
from pathlib import Path
import json
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src/demo"), str(ROOT / "tools")]
import build
import r5_categories as categories
import r5_layers as layers


def routed(*targets):
    row = {"name": "fixture", "format": "PMP", "base": {
        "files": {path: "file" + str(i) for i, path in enumerate(targets)}}}
    categories.classify(row)
    return layers.tabs(row), row


class Classification(unittest.TestCase):
    def test_empty_slot_stays_with_clothing(self):
        tabs, row = routed("chara/equipment/e0000/model/c0201e0000_dwn.mdl")
        self.assertEqual(tabs, ["gear"])
        self.assertIn("base", row["facets"])

    def test_clothing_and_body_differ(self):
        tabs, _ = routed("chara/equipment/e0000/model/c0201e0000_dwn.mdl",
                         "chara/human/c0201/obj/body/b0001/material/v0001/example.mtrl")
        self.assertEqual(tabs, ["body"])

    def test_extension_path_not_package_name(self):
        target = "chara/better_pubes/aura_r_betterpubes_n.tex"
        tabs, row = routed(target)
        self.assertEqual(tabs, ["addon"])
        self.assertTrue(layers.bpf_style(row))
        self.assertEqual(layers.extension_resources(row, {target:"x", "ui/abc.tex":"y"}), {target:"x"})
        self.assertEqual(routed("chara/unrelated/texture.tex")[0], [])

    def test_motion_is_not_a_body(self):
        tabs, _ = routed("chara/human/c0101/animation/a0001/bt_common/emote/dance.pap",
                         "chara/equipment/e0279/model/c0101e0279_top.mdl")
        self.assertIn("motion", tabs)
        self.assertNotIn("body", tabs)

    def test_skin_without_mesh(self):
        self.assertEqual(routed("chara/human/c0201/obj/body/b0001/material/v0001/a.mtrl")[0], ["addon"])


class Release(unittest.TestCase):
    def test_installer_revision(self):
        version = build.REVISION.removeprefix("r") + ".0.0"
        program = build.read("installer/Program.cs").decode("utf-8")
        manifest = build.read("installer/setup.manifest").decode("utf-8")
        self.assertIn(f'AssemblyVersion("{version}")', program)
        self.assertIn(f'assemblyIdentity version="{version}"', manifest)

    def test_inventory(self):
        files, inventory, settings = build.overlay()
        meta = json.loads(files[build.MANIFEST])
        runtime = json.loads(files[build.RUNTIME])
        self.assertEqual(meta["author"], "天河沙夜@伊修加德")
        self.assertEqual(len(runtime["modules"]), meta["code_modules"])
        self.assertEqual(len(meta["files"]) + 1 + len(build.NOTICES), len(inventory))
        for module, digest in runtime["modules"].items():
            self.assertEqual(inventory["程序/" + module], digest)
        for name, contents in files.items():
            self.assertEqual(inventory[name], build.sha(contents))
            self.assertIn(Path(name).suffix, {"", ".md", ".py", ".txt", ".json"})
        self.assertEqual(len(settings["template"]["base_archive_sha256"]), 64)
        self.assertEqual(settings["archive_size"], 89565378)

    def test_package_paths(self):
        for name in ("..", "dir/../asset", r"dir\file", "c:/data", "/input", "a//b", "a./b"):
            self.assertFalse(build.safe(name))


if __name__ == "__main__":
    unittest.main()
