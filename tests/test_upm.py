"""Static and Python-backend checks for the Git package layout."""
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "Assets" / "ShaderReforge"


class UpmPackageTests(unittest.TestCase):
    def test_manifest(self):
        manifest = json.loads((PACKAGE / "package.json").read_text())
        self.assertEqual(manifest["name"], "com.akronman1.shaderreforge")
        self.assertEqual(manifest["unity"], "2022.3")
        self.assertEqual(manifest["license"], "OSL-3.0")
        release = json.loads((ROOT / "PACKAGE_MANIFEST.json").read_text())["release"]
        self.assertEqual(manifest["version"], release)
        self.assertTrue((PACKAGE / "package.json.meta").is_file())
        self.assertTrue((PACKAGE / "OSL-3.0.txt").is_file())

    def test_package_cache_backend(self):
        with tempfile.TemporaryDirectory() as temp:
            path = pathlib.Path(temp) / "Library" / "PackageCache" / "com.akronman1.shaderreforge@abc123"
            shutil.copytree(PACKAGE, path, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            core = path / "Core"
            before = {p.relative_to(path) for p in path.rglob("*")}
            result = subprocess.run([sys.executable, "-B", "-u", "-X", "utf8", str(core / "shaderreforge.py"), "--version"],
                                    cwd=core, capture_output=True, text=True, check=True)
            self.assertIn(json.loads((PACKAGE / "package.json").read_text())["version"], result.stdout)
            self.assertEqual(before, {p.relative_to(path) for p in path.rglob("*")})
            editor = (path / "Editor" / "ShaderDecompilerWindow.cs").read_text()
            self.assertIn("PackageInfo.FindForAssetPath(editor)", editor)
            self.assertIn("package.resolvedPath", editor)
            self.assertIn('editor.StartsWith("Assets/"', editor)


if __name__ == "__main__":
    unittest.main()
