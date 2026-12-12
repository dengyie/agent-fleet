import unittest

from deploy.release_stage import manifest_signature_fields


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


if __name__ == "__main__":
    unittest.main()
