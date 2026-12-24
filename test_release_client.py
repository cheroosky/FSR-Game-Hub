import unittest

from release_client import _safe_member, choose_asset


class ReleaseClientTests(unittest.TestCase):
    def test_accepts_official_stable_archive_with_digest(self):
        digest = "a" * 64
        release = {
            "tag_name": "v0.9.4", "draft": False, "prerelease": False,
            "assets": [{
                "name": "Optiscaler_0.9.4-final.7z", "size": 123,
                "digest": f"sha256:{digest}",
                "browser_download_url": "https://github.com/optiscaler/OptiScaler/releases/download/v0.9.4/Optiscaler_0.9.4-final.7z",
            }],
        }
        self.assertEqual(choose_asset(release).sha256, digest)
        release["assets"][0]["browser_download_url"] = "https://example.org/Optiscaler.7z"
        with self.assertRaises(ValueError):
            choose_asset(release)

    def test_rejects_traversal_and_windows_paths(self):
        for name in ("../outside", "/absolute", "C:/drive", "foo\\bar", "nested/../escape"):
            self.assertFalse(_safe_member(name), name)
        self.assertTrue(_safe_member("OptiScaler.ini"))
        self.assertTrue(_safe_member("plugins/example.dll"))


if __name__ == "__main__":
    unittest.main()
