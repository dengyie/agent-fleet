import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from deploy.release_stage import TARGET_FILES, main, manifest_signature_fields, stage_dist


class ManifestSignatureFieldTests(unittest.TestCase):
    def test_v2_only_manifest_does_not_require_legacy_signature(self):
        self.assertEqual(
            manifest_signature_fields({"signature_v2": "v2"}, "linux-amd64"),
            ("", "v2"),
        )

    def test_non_string_v2_is_rejected_instead_of_falling_back(self):
        with self.assertRaises(SystemExit):
            manifest_signature_fields({"signature": "legacy", "signature_v2": []}, "linux-amd64")

    def test_non_string_legacy_is_rejected_even_when_v2_is_present(self):
        with self.assertRaises(SystemExit):
            manifest_signature_fields({"signature": [], "signature_v2": "v2"}, "linux-amd64")

    def test_null_optional_signatures_match_go_string_decoding(self):
        self.assertEqual(
            manifest_signature_fields({"signature": None, "signature_v2": None}, "linux-amd64"),
            ("", ""),
        )


class StageDistTests(unittest.TestCase):
    def _create_fake_dist(self, dist_dir: Path, version: str) -> dict[str, tuple[bytes, str]]:
        dist_dir.mkdir(parents=True, exist_ok=True)
        expected: dict[str, tuple[bytes, str]] = {}
        for target, filename in TARGET_FILES.items():
            payload = (
                f"fake-agf-binary\0target={target}\0version={version}\0"
                + (target * 32)
            ).encode("utf-8")
            (dist_dir / filename).write_bytes(payload)
            expected[filename] = (payload, hashlib.sha256(payload).hexdigest())
        return expected

    def test_stage_dist_copies_all_targets_atomically_and_matches_sha256(self):
        version = "v6.8.3"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dist_dir = root / "dist"
            staging_parent = root / "releases"
            staging_dir = staging_parent / version
            expected = self._create_fake_dist(dist_dir, version)

            stage_dist(dist_dir, staging_dir, version)

            self.assertTrue(staging_dir.is_dir())
            self.assertEqual(sorted(p.name for p in staging_parent.iterdir()), [version])
            self.assertEqual(sorted(p.name for p in staging_dir.iterdir()), sorted(TARGET_FILES.values()))
            for filename, (want_bytes, want_sha) in expected.items():
                got_bytes = (staging_dir / filename).read_bytes()
                self.assertEqual(got_bytes, want_bytes)
                self.assertEqual(hashlib.sha256(got_bytes).hexdigest(), want_sha)

    def test_stage_dist_refuses_existing_staging_dir_and_leaves_no_temp_dir(self):
        version = "v6.8.3"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dist_dir = root / "dist"
            staging_parent = root / "releases"
            staging_dir = staging_parent / version
            self._create_fake_dist(dist_dir, version)

            staging_dir.mkdir(parents=True)
            sentinel = staging_dir / "existing.txt"
            sentinel.write_text("keep-me", encoding="utf-8")

            with self.assertRaises(SystemExit):
                stage_dist(dist_dir, staging_dir, version)

            self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep-me")
            self.assertEqual(sorted(p.name for p in staging_parent.iterdir()), [version])

    def test_stage_dist_cleans_up_temp_dir_on_replace_failure(self):
        version = "v6.8.3"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dist_dir = root / "dist"
            staging_parent = root / "releases"
            staging_dir = staging_parent / version
            self._create_fake_dist(dist_dir, version)

            with mock.patch("deploy.release_stage.os.replace", side_effect=OSError("simulated replace failure")):
                with self.assertRaises(OSError):
                    stage_dist(dist_dir, staging_dir, version)

            self.assertFalse(staging_dir.exists())
            self.assertEqual(list(staging_parent.iterdir()), [])

    def test_main_local_staging_mode(self):
        version = "v6.8.3"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dist_dir = root / "dist"
            staging_dir = root / "staged" / version
            expected = self._create_fake_dist(dist_dir, version)

            with mock.patch.object(
                sys,
                "argv",
                [
                    "release_stage.py",
                    "--dist-dir",
                    str(dist_dir),
                    "--staging-dir",
                    str(staging_dir),
                    "--version",
                    version,
                ],
            ):
                rc = main()

            self.assertEqual(rc, 0)
            for filename, (want_bytes, want_sha) in expected.items():
                got_bytes = (staging_dir / filename).read_bytes()
                self.assertEqual(got_bytes, want_bytes)
                self.assertEqual(hashlib.sha256(got_bytes).hexdigest(), want_sha)


if __name__ == "__main__":
    unittest.main()
