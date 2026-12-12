import hashlib
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from types import SimpleNamespace

from deploy.build_test_package import TARGET_FILES, build_packages


class TestPackageBuilderTests(unittest.TestCase):
    def test_builds_all_targets_and_repeats_byte_for_byte(self):
        commit = "0123456789abcdef0123456789abcdef01234567"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            dist = root / "dist"
            web = root / "web"
            output = root / "out"
            dist.mkdir()
            web.mkdir()
            for filename in [*TARGET_FILES.values(), "fleet-hub-linux-amd64"]:
                (dist / filename).write_bytes(f"test-{filename}\n".encode())
            (web / "index.html").write_text("<html>test</html>\n", encoding="utf-8")
            args = SimpleNamespace(
                dist_dir=dist,
                web_dist_dir=web,
                output_dir=output,
                version="ci-test",
                commit=commit,
                build_date="2026-12-12T00:00:00Z",
                workflow="Test Package",
                run_id="123",
            )

            first = build_packages(args)
            first_bytes = {path.name: path.read_bytes() for path in output.glob("*.tar.gz")}
            self.assertEqual(len(first), 6)
            self.assertEqual(len(first_bytes), 5)
            self.assertTrue(any(path.name.endswith("windows-amd64.zip") for path in output.iterdir()))

            node_archive = output / "agent-fleet-test-ci-test-0123456789ab-linux-amd64.tar.gz"
            with tarfile.open(node_archive, "r:gz") as archive:
                names = archive.getnames()
                self.assertIn("bin/agf", names)
                self.assertIn("manifest.json", names)
                self.assertIn("SHA256SUMS", names)
                self.assertTrue(all(not name.startswith("/") and ".." not in Path(name).parts for name in names))

            manifest = json.loads((output / "test-packages.json").read_text(encoding="utf-8")) if (output / "test-packages.json").exists() else None
            self.assertIsNone(manifest)
            # Rebuilding the same inputs must not depend on the temporary staging path.
            second = build_packages(args)
            second_bytes = {path.name: path.read_bytes() for path in output.glob("*.tar.gz")}
            self.assertEqual(first_bytes, second_bytes)
            self.assertEqual(
                hashlib.sha256(node_archive.read_bytes()).hexdigest(),
                next(item["sha256"] for item in second if item["name"] == node_archive.name),
            )

    def test_rejects_path_traversal_version(self):
        with self.assertRaises(SystemExit):
            from deploy.build_test_package import validate_metadata

            validate_metadata("../unsafe", "0123456789abcdef0123456789abcdef01234567", "2026-12-12T00:00:00Z")


if __name__ == "__main__":
    unittest.main()
